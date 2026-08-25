# MyVocal Multi-Context WSS SDK for Python

Official async Python SDK for the MyVocal enterprise Multi-Context WebSocket
TTS API.

## Requirements

- Python 3.9+
- `websockets` 13-15

## Local ZIP installation

After downloading the official Release ZIP:

```bash
pip install dist/myvocal_multi_context_wss-1.0.0-py3-none-any.whl
```

This package is not published to PyPI.

## Minimal flow

```python
import asyncio
import os

from myvocal_multi_wss import ConnectionOptions, MultiContextClient


async def main():
    client = MultiContextClient(
        ConnectionOptions(
            api_key=os.environ["MYVOCAL_TTS_API_KEY"],
            voice_id=os.environ["MYVOCAL_VOICE_ID"],
            language_code="en",
            idle_timeout=120,
        )
    )
    await client.connect()
    context = await client.create_context("turn_1")
    await context.send_text("Hello from MyVocal.")
    await context.finish()
    await client.close_socket()


asyncio.run(main())
```

Normal completion is `flush -> close_context -> is_final`. `close_context`
alone is cancellation and is not an implicit flush.

The SDK does not automatically replay text after a transport failure.
