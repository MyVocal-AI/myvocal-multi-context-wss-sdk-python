import asyncio
import json

import pytest

from myvocal_multi_wss import ConnectionOptions, MultiContextClient, StateError, VoiceSettings


class FakeTransport:
    def __init__(self) -> None:
        self.sent: list[object] = []
        self.closed = False

    async def send(self, value: object) -> None:
        self.sent.append(value)

    async def close(self, code: int = 1000) -> None:
        self.closed = True


@pytest.fixture
def options() -> ConnectionOptions:
    return ConnectionOptions(api_key="test-key", voice_id="voice")


@pytest.mark.asyncio
async def test_first_message_contains_voice_settings_once(options: ConnectionOptions) -> None:
    transport = FakeTransport()
    client = MultiContextClient(options)
    await client.attach_transport(transport)

    context = await client.create_context(
        "ctx_1",
        voice_settings=VoiceSettings(stability=0.5, use_speaker_boost=False),
        previous_text="Before",
        next_text="After",
    )
    await context.send_text("Hello ")

    first = json.loads(transport.sent[0])
    second = json.loads(transport.sent[1])
    assert first["text"] == " "
    assert first["voice_settings"]["use_speaker_boost"] is False
    assert first["previous_text"] == "Before"
    assert first["next_text"] == "After"
    assert "voice_settings" not in second


@pytest.mark.asyncio
async def test_finish_flushes_then_closes_then_waits_for_empty_final(
    options: ConnectionOptions,
) -> None:
    transport = FakeTransport()
    client = MultiContextClient(options)
    await client.attach_transport(transport)
    context = await client.create_context("ctx_1")

    finish_task = asyncio.create_task(context.finish(timeout=1))
    await asyncio.sleep(0)

    messages = [json.loads(item) for item in transport.sent]
    assert messages[-2] == {"context_id": "ctx_1", "text": "", "flush": True}
    assert messages[-1] == {"context_id": "ctx_1", "close_context": True}

    await client.handle_message(
        json.dumps({"contextId": "ctx_1", "audio": "", "isFinal": True})
    )
    await finish_task
    assert context.is_final
    assert client.active_context_count == 0


@pytest.mark.asyncio
async def test_final_without_audio_completes_exactly_once(
    options: ConnectionOptions,
) -> None:
    transport = FakeTransport()
    client = MultiContextClient(options)
    await client.attach_transport(transport)
    completed = 0

    def on_complete() -> None:
        nonlocal completed
        completed += 1

    context = await client.create_context("ctx_1", on_complete=on_complete)
    frame = json.dumps({"context_id": "ctx_1", "is_final": True})
    await client.handle_message(frame)
    await client.handle_message(frame)
    await context.wait_final(timeout=0.1)

    assert context.is_final
    assert completed == 1


@pytest.mark.asyncio
async def test_close_context_for_barge_in_releases_slot_immediately(
    options: ConnectionOptions,
) -> None:
    transport = FakeTransport()
    client = MultiContextClient(options)
    await client.attach_transport(transport)
    contexts = [await client.create_context(f"ctx_{index}") for index in range(5)]

    await contexts[0].cancel()
    replacement = await client.create_context("ctx_new")

    assert replacement.context_id == "ctx_new"
    assert client.active_context_count == 5


@pytest.mark.asyncio
async def test_sixth_active_context_is_rejected(options: ConnectionOptions) -> None:
    client = MultiContextClient(options)
    await client.attach_transport(FakeTransport())
    for index in range(5):
        await client.create_context(f"ctx_{index}")

    with pytest.raises(StateError, match="maximum"):
        await client.create_context("ctx_5")
