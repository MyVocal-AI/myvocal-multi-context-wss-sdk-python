import json
import asyncio

import pytest

from myvocal_multi_wss import ConnectionOptions, MultiContextClient, ProtocolError


class FakeTransport:
    def __init__(self) -> None:
        self.sent: list[object] = []

    async def send(self, value: object) -> None:
        self.sent.append(value)

    async def close(self, code: int = 1000) -> None:
        return None


@pytest.mark.asyncio
async def test_context_error_is_isolated_and_sticky() -> None:
    client = MultiContextClient(ConnectionOptions(api_key="x", voice_id="voice"))
    await client.attach_transport(FakeTransport())
    failed = await client.create_context("failed")
    healthy = await client.create_context("healthy")

    await client.handle_message(
        json.dumps(
            {
                "context_id": "failed",
                "error": "INVALID_REQUEST",
                "message": "bad context",
            }
        )
    )
    await client.handle_message(
        json.dumps({"context_id": "failed", "is_final": True})
    )
    await client.handle_message(
        json.dumps({"context_id": "healthy", "is_final": True})
    )

    with pytest.raises(ProtocolError, match="INVALID_REQUEST"):
        await failed.wait_final(timeout=0.1)
    await healthy.wait_final(timeout=0.1)


@pytest.mark.asyncio
async def test_callback_exception_does_not_change_success() -> None:
    errors: list[Exception] = []

    def broken_callback() -> None:
        raise RuntimeError("callback failed")

    client = MultiContextClient(
        ConnectionOptions(api_key="x", voice_id="voice"),
        on_error=errors.append,
    )
    await client.attach_transport(FakeTransport())
    context = await client.create_context("ctx", on_complete=broken_callback)

    await client.handle_message(
        json.dumps({"context_id": "ctx", "is_final": True})
    )
    await context.wait_final(timeout=0.1)

    assert context.is_final
    assert len(errors) == 1
    assert "callback failed" in str(errors[0])


@pytest.mark.asyncio
async def test_binary_json_frame_is_parsed() -> None:
    chunks: list[bytes] = []
    client = MultiContextClient(ConnectionOptions(api_key="x", voice_id="voice"))
    await client.attach_transport(FakeTransport())
    context = await client.create_context("ctx", on_audio=chunks.append)

    await client.handle_message(
        b'{"context_id":"ctx","audio":"AQID","is_final":true}'
    )
    await context.wait_final(timeout=0.1)

    assert chunks == [b"\x01\x02\x03"]


@pytest.mark.asyncio
async def test_send_after_final_is_rejected() -> None:
    client = MultiContextClient(ConnectionOptions(api_key="x", voice_id="voice"))
    await client.attach_transport(FakeTransport())
    context = await client.create_context("ctx")
    await client.handle_message(
        json.dumps({"context_id": "ctx", "is_final": True})
    )

    with pytest.raises(Exception, match="terminal"):
        await context.send_text("late")


@pytest.mark.asyncio
async def test_control_callback_storm_is_bounded() -> None:
    release = asyncio.Event()

    async def slow_error(_: Exception) -> None:
        await release.wait()

    client = MultiContextClient(
        ConnectionOptions(api_key="x", voice_id="voice"),
        on_error=slow_error,
    )
    await client.attach_transport(FakeTransport())

    for index in range(100):
        client._report_error(RuntimeError(f"error-{index}"))
    await asyncio.sleep(0)

    assert client.pending_control_callbacks <= 16
    release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error_payload",
    [
        {"error": "STRING_ERROR"},
        {"code": "CODE_ERROR"},
        {"error_code": "ERROR_CODE"},
        {"error": {"code": "NESTED_ERROR", "message": "nested"}},
    ],
)
async def test_all_documented_error_shapes_are_terminal(
    error_payload: dict[str, object],
) -> None:
    client = MultiContextClient(ConnectionOptions(api_key="x", voice_id="voice"))
    await client.attach_transport(FakeTransport())
    context = await client.create_context("ctx")

    await client.handle_message(
        json.dumps({"context_id": "ctx", **error_payload})
    )

    expected_code = next(
        value
        for value in (
            error_payload.get("error")
            if isinstance(error_payload.get("error"), str)
            else None,
            error_payload.get("code"),
            error_payload.get("error_code"),
            (
                error_payload["error"].get("code")
                if isinstance(error_payload.get("error"), dict)
                else None
            ),
        )
        if value
    )
    with pytest.raises(ProtocolError) as caught:
        await context.wait_final(timeout=0.1)
    assert caught.value.code == expected_code


@pytest.mark.asyncio
async def test_data_callback_storm_is_bounded_and_fails_context() -> None:
    release = asyncio.Event()

    async def slow_audio(_: bytes) -> None:
        await release.wait()

    client = MultiContextClient(ConnectionOptions(api_key="x", voice_id="voice"))
    await client.attach_transport(FakeTransport())
    context = await client.create_context("ctx", on_audio=slow_audio)

    for _ in range(100):
        await client.handle_message(
            json.dumps({"context_id": "ctx", "audio": "AQI="})
        )
    await asyncio.sleep(0)

    assert context.pending_data_callbacks <= 64
    with pytest.raises(ProtocolError, match="callback queue"):
        await context.wait_final(timeout=0.1)
    release.set()
