"""Run the dashboard.

    quantx web
    quantx web --port 8080
    quantx demo                 # synthetic data, no account needed

``--host`` exists but defaults to 127.0.0.1 and should stay there. The app has
no authentication because it does not need any while it is unreachable; binding
it to 0.0.0.0 removes that assumption and puts an unauthenticated page showing
positions and equity on the network.

``quantx demo`` (``--demo`` here) builds an invented market and a simulated
account in a directory of its own — the system temp directory unless
``--demo-dir`` says otherwise — and serves the dashboard from that instead of
from ``state/`` and ``data/``. It reads and writes nothing else: see
:mod:`quantx.demo`.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import uvicorn
from loguru import logger

from quantx.cli import demo_dir
from quantx.web.app import create_app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="quantx web", description=(__doc__ or "").split("\n\n")[0]
    )
    parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="leave this alone unless you have read the module docstring",
    )
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--demo",
        action="store_true",
        help="serve a synthetic dataset instead of the real state — no account or data needed",
    )
    parser.add_argument(
        "--demo-dir",
        type=Path,
        default=None,
        help="where --demo builds its dataset (default: a folder in the system temp directory)",
    )
    args = parser.parse_args(argv)

    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        logger.warning(
            "binding to {} — this page has no authentication and shows your "
            "positions and equity. For remote access use Tailscale, not this.",
            args.host,
        )

    if args.demo:
        # Imported here, not at the top: the demo pulls in the research and
        # execution packages, and an ordinary dashboard start should not pay
        # for a feature it is not using.
        from quantx.demo import build_demo  # noqa: PLC0415

        try:
            paths = build_demo(args.demo_dir or demo_dir())
        except ValueError as exc:
            logger.error("{}", exc)
            return 2
        logger.warning(
            "DEMO — serving synthetic data from {}. Invented tickers, simulated prices, "
            "no account. Nothing in state/ or data/ is read or written.",
            paths.root,
        )
        app = create_app(
            journal_path=paths.journal,
            runs_root=paths.runs,
            metrics_path=paths.metrics,
            parquet_dir=paths.parquet,
        )
    else:
        app = create_app()

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
