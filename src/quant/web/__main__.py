"""Run the dashboard.

    .quant/bin/python -m quant.web
    .quant/bin/python -m quant.web --port 8080

``--host`` exists but defaults to 127.0.0.1 and should stay there. The app has
no authentication because it does not need any while it is unreachable; binding
it to 0.0.0.0 removes that assumption and puts an unauthenticated page showing
positions and equity on the network.
"""

from __future__ import annotations

import argparse
import sys

import uvicorn
from loguru import logger

from quant.web.app import create_app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="leave this alone unless you have read the module docstring",
    )
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args(argv)

    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        logger.warning(
            "binding to {} — this page has no authentication and shows your "
            "positions and equity. For remote access use Tailscale, not this.",
            args.host,
        )

    uvicorn.run(create_app(), host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
