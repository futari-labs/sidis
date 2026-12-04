import argparse
import asyncio

from tools.fake_telegram.server import FakeTelegram


async def serve(port: int) -> None:
    server = FakeTelegram()
    await server.start(port)
    print(f"fake Telegram Bot API on {server.base_url}", flush=True)
    await asyncio.Event().wait()


def main() -> None:
    parser = argparse.ArgumentParser(description="Local fake Telegram Bot API for live runs")
    parser.add_argument("--port", type=int, default=8081)
    asyncio.run(serve(parser.parse_args().port))


main()
