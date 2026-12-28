"""The ``quantx`` command.

    quantx demo                 # the dashboard on synthetic data — start here
    quantx init                 # set up a folder to run from
    quantx recommend            # ask Claude for stocks worth picking
    quantx picks add NVDA       # choose what QuantX trades
    quantx web                  # the dashboard on your own state
    quantx cycle --dry-run      # one trading cycle, deciding without sending
    quantx schedule install     # run it every night from now on

    quantx status --venue alpaca
    quantx flatten --dry-run
    quantx <command> --help

One entry point, so that an installed copy needs nothing but itself: no
checkout, no ``python -m``, no path to a script. Every command reads and writes
relative to the directory it is run from — ``.env``, ``data/``, ``state/`` — so
a system lives in one folder and ``cd`` chooses which system you are talking to.

This file knows names, not behaviour. Each command hands its remaining
arguments to the module that implements it, and that module is imported only
when its command is used: ``quantx demo`` should not pay for importing a broker
SDK, and ``quantx flatten`` must still work on the night some unrelated import
is broken.
"""

from __future__ import annotations

import sys
import tempfile
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path

from quantx import __version__

__all__ = ["COMMANDS", "main"]


@dataclass(frozen=True, slots=True)
class Command:
    module: str
    summary: str
    takes_argv: bool = False
    """Whether ``main`` accepts the argument list. The tools that began as
    scripts read ``sys.argv`` themselves; rather than edit seven argument
    parsers in code that closes positions, the dispatcher hands them a
    ``sys.argv`` that looks the way they expect."""


COMMANDS: dict[str, Command] = {
    "demo": Command(
        "quantx.web.__main__", "the dashboard on synthetic data; no account needed", True
    ),
    "init": Command(
        "quantx.tools.init", "set up a folder to run from, and say what is missing", True
    ),
    "recommend": Command(
        "quantx.tools.recommend", "ask Claude for stocks worth picking, with its reasons", True
    ),
    "picks": Command(
        "quantx.tools.picks", "the stocks you chose to trade: list, add, remove", True
    ),
    "web": Command("quantx.web.__main__", "the read-only dashboard, on localhost", True),
    "cycle": Command("quantx.run_cycle", "run one trading cycle and exit", True),
    "schedule": Command(
        "quantx.tools.schedule", "run the nightly work on this computer's own scheduler", True
    ),
    "bars": Command("quantx.tools.bars", "refresh the bar store with the latest sessions"),
    "universe": Command(
        "quantx.tools.universe", "build the symbol universe and download its history"
    ),
    "status": Command(
        "quantx.tools.status", "what the journal believes against what the venue says"
    ),
    "flatten": Command("quantx.tools.flatten", "close every position at the venue"),
    "rearm": Command("quantx.tools.rearm", "show, or clear, a halt left by the kill switch"),
    "postmortem": Command("quantx.tools.postmortem", "the weekly read: what needs attention"),
    "telegram": Command("quantx.tools.telegram", "find the chat id and test the digest"),
}

#: Shown in this order, grouped by what the reader is trying to do.
_GROUPS = (
    ("Start here", ("demo", "init")),
    ("Choose what to trade", ("recommend", "picks")),
    ("Run", ("web", "cycle", "schedule", "bars", "universe")),
    ("Operate", ("status", "flatten", "rearm", "postmortem", "telegram")),
)


def _usage() -> str:
    lines = [f"quantx {__version__} — AI-assisted automated trading for US-listed stocks", ""]
    lines.append("usage: quantx <command> [options]      quantx <command> --help")
    for title, names in _GROUPS:
        lines.append("")
        lines.append(f"{title}:")
        lines.extend(f"  {name:<11} {COMMANDS[name].summary}" for name in names)
    lines.append("")
    lines.append("Every command works in the current directory: .env, data/ and state/ live here.")
    return "\n".join(lines)


def demo_dir() -> Path:
    """Where ``quantx demo`` builds, unless told otherwise.

    The system temp directory rather than the working directory: someone trying
    the demo from their home folder should not find a new folder in it.
    """
    return Path(tempfile.gettempdir()) / "quantx-demo"


def _plain_output() -> None:
    """Never let a character the terminal cannot show end a command.

    The digest and a few log lines carry an arrow or a warning sign. Python
    writes to a real Windows console in Unicode, but output that is piped or
    redirected there is encoded in a legacy code page, and one character
    outside it raises in the middle of whatever was being reported. A
    substituted character is a cosmetic fault; an exception out of ``flatten``
    is not.
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


def main(argv: list[str] | None = None) -> int:
    _plain_output()
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] in {"-h", "--help", "help"}:
        print(_usage())
        return 0
    if args[0] in {"-V", "--version"}:
        print(__version__)
        return 0

    name, rest = args[0], args[1:]
    command = COMMANDS.get(name)
    if command is None:
        print(f"quantx: no such command '{name}'\n\n{_usage()}", file=sys.stderr)
        return 2
    if name == "demo":
        rest = ["--demo", *rest]

    run = import_module(command.module).main
    if command.takes_argv:
        return int(run(rest) or 0)

    # argparse takes its program name from argv[0], so the tool's own --help
    # and error messages say "quantx status", not the path of a module.
    saved = sys.argv
    sys.argv = [f"quantx {name}", *rest]
    try:
        return int(run() or 0)
    finally:
        sys.argv = saved


if __name__ == "__main__":
    sys.exit(main())
