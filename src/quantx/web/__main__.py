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
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

import uvicorn
from loguru import logger

from quantx.cli import demo_dir
from quantx.web.app import SPA_BUILD, SPA_PACKAGED, create_app


def _port_is_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        probe.settimeout(1)
        return probe.connect_ex((host, port)) != 0


def _at_a_desk() -> bool:
    """Whether a browser opened now would open in front of the person who asked.

    Not over SSH, not in a container or a pipeline, and not on a Linux machine
    with no display, where the "browser" Python finds is a text one that takes
    over the terminal the server is logging to.
    """
    if not (sys.stdout and sys.stdout.isatty()) or os.environ.get("SSH_CONNECTION"):
        return False
    if sys.platform in {"darwin", "win32"}:
        return True
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _open_when_up(url: str, health: str) -> None:
    """Open the dashboard once the server answers, from a thread of its own."""

    def wait() -> None:
        for _ in range(120):
            try:
                with urllib.request.urlopen(health, timeout=1):
                    webbrowser.open(url)
                    return
            except OSError:
                time.sleep(0.5)

    threading.Thread(target=wait, daemon=True).start()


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
    parser.add_argument(
        "--open",
        dest="open_browser",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="open the dashboard in the browser once it is up. The demo does so "
        "by itself when it is started from a terminal on a desktop",
    )
    args = parser.parse_args(argv)

    if not _port_is_free(args.host, args.port):
        logger.error(
            "port {} is already in use — probably a dashboard that is still running. "
            "Stop that one, or start this one on another port: --port {}",
            args.port,
            args.port + 1,
        )
        return 1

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

    packaged = (SPA_PACKAGED / "index.html").is_file() or (SPA_BUILD / "index.html").is_file()
    shown = f"[{args.host}]" if ":" in args.host else args.host
    url = f"http://{shown}:{args.port}{'/app' if packaged else '/'}"
    logger.info("dashboard at {} — Ctrl+C stops it", url)
    wanted = args.open_browser
    if wanted or (wanted is None and args.demo and _at_a_desk()):
        _open_when_up(url, f"http://{shown}:{args.port}/health")

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
