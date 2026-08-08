"""What happened this week, and what looks wrong.

    .quant/bin/python scripts/postmortem.py
    .quant/bin/python scripts/postmortem.py --days 30
    .quant/bin/python scripts/postmortem.py --narrate

The metrics database fills up whether or not anyone reads it, and the failures
it is built to expose are all gradual — a shortfall drifting past the cost the
backtest assumed, a funnel starving on lot size, a stop creeping to within a
percent of the mark. Every one of those looks like an ordinary row on the day it
starts. This reads the window and states what it found.

The findings are computed in Python against fixed thresholds; see
:mod:`quant.ops.postmortem` for each one and why it is set where it is.

``--narrate`` adds prose from Claude over the same findings. It is optional in
every sense: the package is not in ``requirements.lock``, the model never sees
the database, and the printed brief above it is the authoritative report. If
narration fails for any reason the brief has already been printed.

**Read-only.** Opens ``state/metrics.sqlite`` with ``mode=ro`` and touches
nothing else, so this is safe to run while a cycle is in flight.
"""

from __future__ import annotations

import argparse
import sys

from quant.config import settings
from quant.ops.postmortem import build, narrate


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7, help="window to review")
    parser.add_argument(
        "--narrate",
        action="store_true",
        help="add a written review from Claude over the computed findings",
    )
    parser.add_argument(
        "--model", default="claude-opus-5", help="model to narrate with, if narrating"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    path = settings.state_dir / "metrics.sqlite"
    if not path.is_file():
        print(f"\n  No metrics database at {path}.")
        print("  It is created by the first cycle that runs.\n")
        return 0

    brief = build(path, days=args.days)
    print()
    print(brief.as_text())

    if args.narrate:
        try:
            print("  ---\n")
            for line in narrate(brief, model=args.model).splitlines():
                print(f"  {line}")
            print()
        except (RuntimeError, OSError) as exc:
            # The brief is already on screen and is the report. Narration
            # failing is a missing paragraph, not a failed post-mortem.
            print(f"  (no narration: {exc})\n")

    # Non-zero when something needs attention, so this can be run from a timer
    # and noticed without anyone reading the output.
    return 1 if brief.problems else 0


if __name__ == "__main__":
    sys.exit(main())
