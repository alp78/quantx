"""Start trading again after the kill switch flattened the book.

    .quant/bin/python scripts/rearm.py                       # show the halt
    .quant/bin/python scripts/rearm.py --clear "reason"      # release it

A flatten is a latch, not a mood. Once it fires, every later cycle reports
HALTED and trades nothing until this script clears it — because the alternative
is worse in both directions:

* **Without the latch**, the switch re-evaluates each cycle and finds the same
  breach forever. Flattening turns the book into cash at roughly ``1 -
  flatten_at`` of peak; cash does not recover and the peak does not fall, so the
  drawdown is frozen above the threshold. The system flattens an empty book
  every night, places nothing, and exits 0 — stopped, permanently, and
  reporting success.

* **Clearing it automatically** would mean the thing that breached the limit
  decides when the limit no longer applies.

**Clearing a halt resets the drawdown peak to current equity.** That is the
substantive part and the reason this is not just a flag: leaving the old peak in
place re-trips the switch on the next cycle, so "clear the halt" and "accept
this equity as the new baseline" are one decision. Pre-committed rule 4 says the
threshold is chosen in advance; it does not say the account may never trade
again, only that restarting is a human's call, taken deliberately and written
down.

The note is required and stored. A year from now the only question worth asking
about a halt is what was known at the time it was released.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from loguru import logger

from quant.config import settings
from quant.execution.journal import OrderJournal
from quant.risk.kill_switch import KillSwitch


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--clear",
        metavar="NOTE",
        default=None,
        help="release the halt and reset the peak to current equity. The note "
        "is stored with the halt and is not optional.",
    )
    parser.add_argument("--state-dir", type=Path, default=settings.state_dir)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    journal = OrderJournal(args.state_dir / "orders.sqlite")
    halt = journal.active_halt()

    if halt is None:
        print("\n  No active halt. The system is free to trade.\n")
        return 0

    equity = journal.equity_history()
    latest = equity[-1][1] if equity else None
    peak = journal.peak_equity()
    switch = KillSwitch.from_max_drawdown(settings.kill_switch_max_drawdown_pct / 100.0)

    print(f"\n{'=' * 66}")
    print("  HALTED")
    print(f"{'=' * 66}")
    print(f"  since        {halt.halted_at:%Y-%m-%d %H:%M} UTC (cycle {halt.cycle_id})")
    print(f"  reason       {halt.reason}")
    print(f"  peak equity  {peak if peak is not None else 'unknown'}")
    print(f"  last equity  {latest if latest is not None else 'unknown'}")
    print(
        f"  thresholds   reduce {switch.reduce_at:.1%}, halt {switch.halt_entries_at:.1%}, "
        f"flatten {switch.flatten_at:.1%}"
    )
    print(f"{'=' * 66}")

    if args.clear is None:
        print(
            "\n  Nothing has been changed. Before clearing, answer why the"
            "\n  drawdown happened — a normal losing streak is a different"
            "\n  decision from a broken data feed or a sizing bug."
            "\n"
            '\n  To release:  scripts/rearm.py --clear "what you concluded"\n'
        )
        return 1

    if not args.clear.strip():
        raise SystemExit("--clear needs a note explaining the decision")

    if latest is None:
        raise SystemExit(
            "no equity on record, so there is no peak to reset to. Run a cycle "
            "first, or seed one with --peak-equity."
        )

    # Order matters: reset the peak before releasing the latch. Interrupted
    # between the two, the halt is still in force — which is the safe way for
    # this to fail.
    journal.reset_peak(latest)
    journal.clear_halt(args.clear)
    logger.warning("halt cleared, peak reset to {}: {}", latest, args.clear)
    print(f"\n  Cleared. Peak reset to {latest}. The next cycle will trade.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
