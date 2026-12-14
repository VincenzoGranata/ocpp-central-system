"""Entry point: ``python -m ocpp_csms``."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import signal

from aiohttp import web

from .api import create_app
from .central_system import CentralSystem
from .repository import InMemoryRepository

logger = logging.getLogger("ocpp_csms")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    env = os.environ.get
    parser = argparse.ArgumentParser(description="OCPP 1.6-J Central System")
    parser.add_argument("--host", default=env("CSMS_HOST", "0.0.0.0"))
    parser.add_argument("--ocpp-port", type=int, default=int(env("CSMS_OCPP_PORT", "9000")))
    parser.add_argument("--api-port", type=int, default=int(env("CSMS_API_PORT", "8080")))
    parser.add_argument(
        "--id-tags",
        default=env("CSMS_ID_TAGS", ""),
        help="Comma-separated allowlist of accepted idTags",
    )
    parser.add_argument("--call-timeout", type=float, default=float(env("CSMS_CALL_TIMEOUT", "30")))
    parser.add_argument("--log-level", default=env("CSMS_LOG_LEVEL", "INFO"))
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> None:
    id_tags = [tag.strip() for tag in args.id_tags.split(",") if tag.strip()]
    central = CentralSystem(InMemoryRepository(id_tags), call_timeout=args.call_timeout)

    runner = web.AppRunner(create_app(central))
    await runner.setup()
    await web.TCPSite(runner, args.host, args.api_port).start()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):  # not available on Windows
            loop.add_signal_handler(sig, stop.set)

    async with central.serve(args.host, args.ocpp_port):
        logger.info("OCPP endpoint  ws://%s:%d/ocpp/{id}", args.host, args.ocpp_port)
        logger.info("Admin API      http://%s:%d/api", args.host, args.api_port)
        try:
            await stop.wait()
        finally:
            await runner.cleanup()


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    logging.basicConfig(
        level=args.log_level.upper(),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(run(args))


if __name__ == "__main__":
    main()
