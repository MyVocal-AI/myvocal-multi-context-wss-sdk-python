from __future__ import annotations

import asyncio
import base64
import inspect
import json
from typing import Any, Awaitable, Callable, Protocol

from .errors import ProtocolError, StateError, TransportError, ValidationError
from .models import ConnectionOptions, VoiceSettings


class Transport(Protocol):
    async def send(self, value: str | bytes) -> None: ...

    async def close(self, code: int = 1000) -> None: ...


ErrorCallback = Callable[[Exception], Any]
AudioCallback = Callable[[bytes], Any]
CompleteCallback = Callable[[], Any]
StructuredCallback = Callable[[Any], Any]


class MultiContextClient:
    def __init__(
        self,
        options: ConnectionOptions,
        *,
        on_error: ErrorCallback | None = None,
        on_binary_audio: AudioCallback | None = None,
    ) -> None:
        self.options = options
        self.on_error = on_error
        self.on_binary_audio = on_binary_audio
        self._transport: Transport | None = None
        self._contexts: dict[str, TTSContext] = {}
        self._write_lock = asyncio.Lock()
        self._reader_task: asyncio.Task[None] | None = None
        self._closed = False
        self._connection_error: Exception | None = None
        self._control_tasks: set[asyncio.Task[None]] = set()

    @property
    def active_context_count(self) -> int:
        return len(self._contexts)

    @property
    def pending_control_callbacks(self) -> int:
        return len(self._control_tasks)

    async def connect(self) -> None:
        if self._transport is not None and not self._closed:
            raise StateError("client is already connected")
        try:
            from websockets.asyncio.client import connect

            transport = await connect(
                self.options.build_url(),
                additional_headers=self.options.headers(),
                open_timeout=self.options.open_timeout,
                max_size=None,
            )
        except Exception as exc:
            raise TransportError(f"WebSocket connection failed: {exc}") from exc
        await self.attach_transport(transport)
        self._reader_task = asyncio.create_task(self._read_loop())

    async def attach_transport(self, transport: Transport) -> None:
        self._transport = transport
        self._closed = False
        self._connection_error = None

    async def create_context(
        self,
        context_id: str,
        *,
        voice_settings: VoiceSettings | None = None,
        previous_text: str | None = None,
        next_text: str | None = None,
        generation_config: dict[str, Any] | None = None,
        on_audio: AudioCallback | None = None,
        on_complete: CompleteCallback | None = None,
        on_error: ErrorCallback | None = None,
        on_timestamps: StructuredCallback | None = None,
    ) -> "TTSContext":
        self._require_connected()
        if not context_id or not context_id.strip():
            raise ValidationError("context_id is required")
        if context_id in self._contexts:
            raise StateError(f"context already exists: {context_id}")
        if len(self._contexts) >= 5:
            raise StateError("maximum active contexts is 5")

        context = TTSContext(
            self,
            context_id,
            on_audio=on_audio,
            on_complete=on_complete,
            on_error=on_error,
            on_timestamps=on_timestamps,
        )
        self._contexts[context_id] = context
        message: dict[str, Any] = {"context_id": context_id, "text": " "}
        if voice_settings is not None:
            message["voice_settings"] = voice_settings.to_wire()
        if previous_text is not None:
            message["previous_text"] = previous_text
        if next_text is not None:
            message["next_text"] = next_text
        if generation_config is not None:
            message["generation_config"] = generation_config
        try:
            await self._send_json(message)
        except Exception:
            self._contexts.pop(context_id, None)
            raise
        return context

    async def close_socket(self) -> None:
        if self._closed:
            return
        if self._transport is not None:
            try:
                await self._send_json({"close_socket": True})
            except Exception as exc:
                self._report_error(exc)
            await self._transport.close(code=1000)
        self._closed = True
        self._transport = None
        for context in list(self._contexts.values()):
            context._fail(StateError("client closed"))
        self._contexts.clear()
        if self._reader_task and self._reader_task is not asyncio.current_task():
            self._reader_task.cancel()

    async def handle_message(self, message: str | bytes) -> None:
        if isinstance(message, bytes):
            if message.lstrip().startswith((b"{", b"[")):
                try:
                    message = message.decode("utf-8")
                except UnicodeDecodeError as exc:
                    self._report_error(ProtocolError("INVALID_BINARY_JSON", str(exc)))
                    return
            else:
                self._dispatch(self.on_binary_audio, message)
                return
        try:
            payload = json.loads(message)
        except (TypeError, json.JSONDecodeError) as exc:
            self._report_error(ProtocolError("INVALID_JSON", str(exc)))
            return
        if not isinstance(payload, dict):
            self._report_error(ProtocolError("INVALID_JSON", "object expected"))
            return

        context_id = payload.get("context_id") or payload.get("contextId")
        error_value = payload.get("error")
        nested_error = error_value if isinstance(error_value, dict) else None
        code_value = (
            payload.get("code")
            or payload.get("error_code")
            or (nested_error or {}).get("code")
        )
        string_error = error_value if isinstance(error_value, str) else None
        if string_error or code_value:
            code = str(string_error or code_value)
            error = ProtocolError(
                code,
                str(
                    payload.get("message")
                    or payload.get("error_message")
                    or (nested_error or {}).get("message")
                    or ""
                ),
                context_id=str(context_id) if context_id else None,
            )
            if context_id and str(context_id) in self._contexts:
                context = self._contexts.pop(str(context_id))
                context._fail(error)
            else:
                self._fail_connection(error)
            return

        if not context_id:
            return
        context = self._contexts.get(str(context_id))
        if context is None:
            return

        audio = payload.get("audio")
        if isinstance(audio, str) and audio:
            try:
                decoded = base64.b64decode(audio, validate=True)
            except ValueError as exc:
                error = ProtocolError(
                    "INVALID_AUDIO",
                    str(exc),
                    context_id=context.context_id,
                )
                self._contexts.pop(context.context_id, None)
                context._fail(error)
                return
            context._emit_audio(decoded)

        structured = payload.get("timestamps")
        if structured is None:
            structured = payload.get("alignment")
        if structured is not None:
            context._emit_timestamps(structured)

        is_final = payload.get("is_final")
        if is_final is None:
            is_final = payload.get("isFinal")
        if is_final is True:
            self._contexts.pop(context.context_id, None)
            context._complete()

    async def _send_json(self, payload: dict[str, Any]) -> None:
        self._require_connected()
        encoded = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        async with self._write_lock:
            assert self._transport is not None
            try:
                await self._transport.send(encoded)
            except Exception as exc:
                error = TransportError(f"WebSocket send failed: {exc}")
                self._fail_connection(error)
                raise error from exc

    async def _read_loop(self) -> None:
        transport = self._transport
        if transport is None or not hasattr(transport, "__aiter__"):
            return
        try:
            async for message in transport:  # type: ignore[attr-defined]
                await self.handle_message(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self._fail_connection(
                TransportError(f"WebSocket receive failed: {exc}")
            )

    def _require_connected(self) -> None:
        if self._closed or self._transport is None:
            raise StateError("client is not connected")
        if self._connection_error is not None:
            raise self._connection_error

    def _remove_context(self, context_id: str) -> None:
        self._contexts.pop(context_id, None)

    def _fail_connection(self, error: Exception) -> None:
        if self._connection_error is None:
            self._connection_error = error
        for context in list(self._contexts.values()):
            context._fail(self._connection_error)
        self._contexts.clear()
        self._report_error(self._connection_error)

    def _report_error(self, error: Exception) -> None:
        self._dispatch(self.on_error, error)

    def _dispatch(
        self,
        callback: Callable[..., Any] | None,
        *args: Any,
        control: bool = True,
    ) -> asyncio.Task[None] | None:
        if callback is None:
            return None
        if control and len(self._control_tasks) >= 16:
            return None

        async def invoke() -> None:
            try:
                if inspect.iscoroutinefunction(callback):
                    await callback(*args)
                else:
                    await asyncio.to_thread(callback, *args)
            except Exception as exc:
                if callback is not self.on_error and self.on_error is not None:
                    try:
                        if inspect.iscoroutinefunction(self.on_error):
                            await self.on_error(exc)
                        else:
                            await asyncio.to_thread(self.on_error, exc)
                    except Exception:
                        pass

        task = asyncio.create_task(invoke())
        if control:
            self._control_tasks.add(task)
            task.add_done_callback(self._control_tasks.discard)
        return task


class TTSContext:
    def __init__(
        self,
        client: MultiContextClient,
        context_id: str,
        *,
        on_audio: AudioCallback | None,
        on_complete: CompleteCallback | None,
        on_error: ErrorCallback | None,
        on_timestamps: StructuredCallback | None,
    ) -> None:
        self.client = client
        self.context_id = context_id
        self.on_audio = on_audio
        self.on_complete = on_complete
        self.on_error = on_error
        self.on_timestamps = on_timestamps
        self.is_final = False
        self._terminal_error: Exception | None = None
        self._done = asyncio.Event()
        self._pending_callbacks: list[asyncio.Task[None]] = []

    @property
    def pending_data_callbacks(self) -> int:
        self._pending_callbacks = [
            task for task in self._pending_callbacks if not task.done()
        ]
        return len(self._pending_callbacks)

    async def send_text(self, text: str, *, flush: bool = False) -> None:
        self._require_active()
        message: dict[str, Any] = {
            "context_id": self.context_id,
            "text": text,
        }
        if flush:
            message["flush"] = True
        await self.client._send_json(message)

    async def flush(self) -> None:
        self._require_active()
        await self.client._send_json(
            {"context_id": self.context_id, "text": "", "flush": True}
        )

    async def close_context(self) -> None:
        self._require_active()
        await self.client._send_json(
            {"context_id": self.context_id, "close_context": True}
        )

    async def finish(self, *, timeout: float = 60.0) -> None:
        await self.flush()
        await self.close_context()
        await self.wait_final(timeout=timeout)

    async def cancel(self) -> None:
        if self.is_final or self._terminal_error is not None:
            return
        await self.client._send_json(
            {"context_id": self.context_id, "close_context": True}
        )
        self.client._remove_context(self.context_id)
        self._terminal_error = StateError("context cancelled")
        self._done.set()

    async def wait_final(self, *, timeout: float = 60.0) -> None:
        try:
            await asyncio.wait_for(self._done.wait(), timeout)
        except asyncio.TimeoutError as exc:
            raise StateError("context final timeout") from exc
        if self._terminal_error is not None:
            raise self._terminal_error

    def _require_active(self) -> None:
        if self.is_final or self._terminal_error is not None:
            raise StateError("context is terminal")

    def _emit_audio(self, audio: bytes) -> None:
        if self.is_final or self._terminal_error is not None:
            return
        if self.pending_data_callbacks >= 64:
            self.client._remove_context(self.context_id)
            self._fail(
                ProtocolError(
                    "CALLBACK_QUEUE_FULL",
                    "context callback queue is full",
                    context_id=self.context_id,
                )
            )
            return
        task = self.client._dispatch(self.on_audio, audio, control=False)
        if task is not None:
            self._pending_callbacks.append(task)

    def _emit_timestamps(self, value: Any) -> None:
        if self.is_final or self._terminal_error is not None:
            return
        if self.pending_data_callbacks >= 64:
            self.client._remove_context(self.context_id)
            self._fail(
                ProtocolError(
                    "CALLBACK_QUEUE_FULL",
                    "context callback queue is full",
                    context_id=self.context_id,
                )
            )
            return
        task = self.client._dispatch(self.on_timestamps, value, control=False)
        if task is not None:
            self._pending_callbacks.append(task)

    def _complete(self) -> None:
        if self.is_final or self._terminal_error is not None:
            return
        self.is_final = True

        async def finalize_callbacks() -> None:
            if self._pending_callbacks:
                await asyncio.gather(
                    *self._pending_callbacks,
                    return_exceptions=True,
                )
            completion = self.client._dispatch(self.on_complete)
            if completion is not None:
                await completion
            self._done.set()

        asyncio.create_task(finalize_callbacks())

    def _fail(self, error: Exception) -> None:
        if self.is_final or self._terminal_error is not None:
            return
        self._terminal_error = error
        self.client._dispatch(self.on_error, error)
        self._done.set()
