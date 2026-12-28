"""Set up a folder to run QuantX from, and say what is still missing.

    quantx init                 # here
    quantx init ~/trading       # somewhere else
    quantx init --check         # only report; write nothing

QuantX keeps everything for one system in one folder: ``.env`` for keys,
``data/`` for bars, ``state/`` for the order journal. This creates that folder's
skeleton and then reads it back, stage by stage, so the answer to "what do I
need before I can paper trade" is a list rather than a stack trace three
commands later.

**It never overwrites.** An existing ``.env`` is left exactly as it is — that
file is where the keys are, and a setup command that replaced it would be the
most expensive convenience in the project.

**It checks that a key is present, not that it works.** Verifying a key means
calling the venue with it, and a command whose job is to be run first should
not be the one that sends your credentials anywhere. ``quantx status`` is the
command that talks to the venue.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

__all__ = ["main", "template"]

#: What each stage needs, in the order a new system reaches them: the keys,
#: the command that uses them, and where a person gets them.
_STAGES = (
    (
        "Daily bars",
        ("EODHD_API_KEY",),
        "quantx universe, then quantx bars",
        "https://eodhd.com, a paid end-of-day plan; the token is on the account page",
    ),
    (
        "Paper trading",
        ("ALPACA_API_KEY", "ALPACA_SECRET_KEY"),
        "quantx cycle --venue alpaca",
        "https://app.alpaca.markets, free; generate keys for the Paper account",
    ),
    (
        "Suggestions",
        ("ANTHROPIC_API_KEY",),
        "quantx recommend",
        "optional; a key from https://platform.claude.com, or sign in with `ant auth login`",
    ),
    (
        "Digest",
        ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"),
        "quantx telegram --test",
        "optional; the steps are written in .env itself",
    ),
)

#: Stages a system trades perfectly well without.
_OPTIONAL = {"Suggestions", "Digest"}


def template() -> Path | None:
    """The annotated ``.env`` template, wherever this copy of QuantX keeps it.

    Inside the package in an installed wheel; at the repository root in a
    checkout, where it is ``.env.example`` and the wheel build copies it in.
    """
    here = Path(__file__).resolve()
    for candidate in (here.parents[1] / "env.example", here.parents[3] / ".env.example"):
        if candidate.is_file():
            return candidate
    return None


def _values(env: Path) -> dict[str, str]:
    """``KEY=value`` pairs that are actually set. A blank value is not set."""
    found: dict[str, str] = {}
    if not env.is_file():
        return found
    for raw in env.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.split(" #", 1)[0].strip().strip("'\"")
        if value:
            found[key.strip()] = value
    return found


def _report(root: Path) -> bool:
    """Print what is ready. True when paper trading has everything it needs."""
    values = _values(root / ".env")
    ready = True
    for stage, keys, then, where in _STAGES:
        missing = [k for k in keys if k not in values]
        if missing:
            print(f"  [ ] {stage:<14} missing {', '.join(missing)}")
            print(f"      {'':<14} {where}")
            ready = ready and stage in _OPTIONAL
        else:
            print(f"  [x] {stage:<14} ready — {then}")
    live = values.get("ALPACA_PAPER", "true").lower() == "false"
    print(f"  {'[!]' if live else '[x]'} Orders         {'LIVE — real money' if live else 'paper'}")
    return ready


def _editor(env: Path) -> str:
    """The command that opens ``.env`` in the editor every system already has."""
    if sys.platform == "win32":
        return f'notepad "{env}"'
    if sys.platform == "darwin":
        return f'open -e "{env}"'
    return f'nano "{env}"'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="quantx init", description=(__doc__ or "").split("\n\n")[0]
    )
    parser.add_argument("directory", nargs="?", type=Path, default=Path(), help="default: here")
    parser.add_argument("--check", action="store_true", help="report only; create nothing")
    args = parser.parse_args(argv)
    root: Path = args.directory.expanduser()

    if not args.check:
        for folder in (root, root / "data", root / "state"):
            folder.mkdir(parents=True, exist_ok=True)
        env = root / ".env"
        if env.exists():
            print(f"kept     {env}  (already there; never overwritten)")
        else:
            source = template()
            if source is None:
                print(
                    "quantx init: the .env template is missing from this install", file=sys.stderr
                )
                return 1
            env.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
            # Keys go in here; no reason for anyone else to read it. On Windows
            # this call changes nothing, and nothing needs changing: a folder
            # under the user's profile is already closed to other accounts.
            env.chmod(0o600)
            print(f"created  {env}  (readable by you only)")
        print(f"ready    {root.resolve()}  with data/ and state/\n")
    elif not (root / ".env").is_file():
        print(f"quantx init: no .env in {root.resolve()} — run `quantx init` there first")
        return 1

    ready = _report(root)
    print()
    if ready:
        print("Next, from this folder:")
        print("  quantx recommend                    ask Claude for stocks worth picking")
        print("  quantx picks add SYMBOL ...         choose the ones you want traded")
        print("  quantx cycle --venue alpaca --strategy picks --dry-run")
        print("                                      decide, send nothing")
        print("  quantx schedule install --venue alpaca --strategy picks")
        print("                                      then run it every night")
        print()
        print("Or let the rule-based trend system choose instead of you:")
        print("  quantx universe                     once: the whole market's price history")
        print("  quantx cycle --venue alpaca --strategy 4 --dry-run")
    else:
        print("Next: paste the missing keys into .env, then check again:")
        print(f"  {_editor((root / '.env').resolve())}")
        print("  quantx init --check")
        print("No key is needed for `quantx demo`.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
