import asyncio
import os

from myvocal_multi_wss import ConnectionOptions, MultiContextClient


async def main() -> None:
    client = MultiContextClient(
        ConnectionOptions(
            api_key=os.environ["MYVOCAL_TTS_API_KEY"],
            voice_id=os.environ["MYVOCAL_VOICE_ID"],
            language_code="en",
            idle_timeout=120,
        )
    )
    await client.connect()
    context = await client.create_context("example")
    await context.send_text("Hello from MyVocal.")
    await context.finish()
    await client.close_socket()


if __name__ == "__main__":
    asyncio.run(main())
