"""The `wemo-matter-bridge` command."""

import argparse
import logging
import os
from collections.abc import Sequence
from ipaddress import ip_address

import uvicorn

from .app import create_app

log = logging.getLogger(__name__)


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="wemo-matter-bridge", description="Local HTTP control of Belkin Wemo plugs."
    )
    parser.add_argument("--host", default="127.0.0.1", help="address to listen on (default: %(default)s)")
    parser.add_argument("--port", type=int, default=8080, help="port to listen on (default: %(default)s)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(name)s: %(message)s")
    if not _is_loopback(args.host) and not os.environ.get("WEMO_BRIDGE_TOKEN"):
        log.warning(
            "Listening on %s without WEMO_BRIDGE_TOKEN: any device on the network can switch the plugs",
            args.host,
        )
    uvicorn.run(create_app(), host=args.host, port=args.port)


def _is_loopback(host: str) -> bool:
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"
