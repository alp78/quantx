"""What the system thinks is true, and what the venue says.

    .quant/bin/python scripts/status.py --venue alpaca
    .quant/bin/python scripts/status.py --venue paper

The first thing to run when something looks wrong, and the body of the daily
digest. It prints both views side by side: anything the journal and the venue
disagree about is the story.

**This is not read-only, and ``--venue`` must name the venue the journal was
written against.** Reconciliation writes — that is its job — and its method is
to ask the broker "do you have this order?" and treat "no" as proof the order
never landed. Asked of the wrong broker every answer is no. This script used to
hardcode the paper broker while opening the shared journal, and pointing it at a
journal of live Alpaca orders rewrote all ten from SUBMITTED to INTENT as
"confirmed absent at the venue". Thirty-six hours later they would have gone
stale and been placed again, on top of positions the venue already held.

The journal now records which venue each order went to and refuses the mismatch
outright, so the failure is a loud error instead of silent corruption. The
default is still ``paper``, so pass ``--venue`` deliberately.

Exit code is non-zero when reconciliation is not clean, so a timer can page on
it without parsing the output.
"""

from __future__ import annotations

import argparse
import sys
from decimal import Decimal
from pathlib import Path

from loguru import logger

from quant.config import settings
from quant.execution.journal import OrderJournal
from quant.execution.reconcile import VenueMismatchError, reconcile
from quant.execution.state import OrderState
from quant.risk.kill_switch import KillSwitch
from quant.run_cycle import build_broker


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--venue",
        choices=("paper", "alpaca"),
        default="paper",
        help="must match the venue the journal was written against. "
        "Reconciliation writes, and it cannot tell 'this broker does not have "
        "the order' from 'this is the wrong broker' without being told.",
    )
    parser.add_argument(
        "--accept-drift",
        action="store_true",
        help="record the venue's current positions as the baseline this process "
        "is not responsible for. Explicit and deliberate: it turns 'something "
        "moved the account' into 'this is expected', so only run it once you "
        "know what moved it.",
    )
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=settings.state_dir,
        help="where the journal and broker state live. Point it somewhere "
        "scratch to rehearse without touching live state.",
    )
    args = parser.parse_args()

    broker = build_broker(args.venue, args.state_dir)
    journal = OrderJournal(args.state_dir / "orders.sqlite")

    # Reconcile *before* printing. Printing first showed the pre-reconciliation
    # journal — ten orders listed as "intent" that reconciliation adopted back
    # to "submitted" two lines further down. The one tool you reach for when
    # something is wrong must not show you a state that is already stale.
    try:
        report = reconcile(journal, broker)
    except VenueMismatchError as exc:
        # An operator pointing the tool at the wrong venue, which is a typo and
        # not a crash. The traceback here would bury the one line that matters.
        print(f"\n  REFUSED — {exc}\n")
        return 1

    equity, cash = broker.get_equity(), broker.get_cash()
    positions = broker.get_positions()
    switch = KillSwitch.from_max_drawdown(settings.kill_switch_max_drawdown_pct / 100.0)

    print(f"\n{'=' * 60}")
    print(f"  {broker.name.upper()}   equity {equity:,.2f}   cash {cash:,.2f}")
    print(f"{'=' * 60}")

    print(f"\n  positions ({len(positions)})")
    if positions:
        print(f"    {'symbol':<16}{'quantity':>14}{'avg price':>14}")
        for symbol, position in sorted(positions.items(), key=lambda kv: str(kv[0])):
            print(f"    {symbol!s:<16}{position.quantity:>14}{position.avg_price:>14}")
    else:
        print("    flat")

    unresolved = journal.unresolved()
    print(f"\n  orders awaiting resolution ({len(unresolved)})")
    for record in unresolved:
        print(
            f"    {record.client_order_id:<26}{record.state.value:<11}"
            f"{record.side.value:<5}{record.quantity:>10} {record.symbol}"
        )

    unfinished = journal.unfinished_cycles()
    if unfinished:
        print(f"\n  cycles that never finished: {', '.join(unfinished)}")

    print("\n  reconciliation")
    print(f"    {report}")
    for symbol, (expected, actual) in report.drift.items():
        print(f"    DRIFT {symbol}: journal {expected}, venue {actual}")
    for key in report.stale:
        print(f"    STALE {key} — never reached the venue, needs a decision")

    # Against the *recorded* peak, which is the whole point of persisting it:
    # taking current equity as the peak makes the drawdown identically zero and
    # this line decorative. Observed once as a 72% drawdown reporting NORMAL.
    peak = journal.peak_equity(at_least=equity) or max(equity, Decimal(1))
    state = switch.evaluate(float(equity), float(peak))
    print(f"\n  kill switch: {state.state.name} ({state.reason})")

    halt = journal.active_halt()
    if halt is not None:
        print(
            f"    HALTED since {halt.halted_at:%Y-%m-%d %H:%M} UTC — {halt.reason}\n"
            "    Nothing will trade until scripts/rearm.py clears it."
        )
    print(f"{'=' * 60}\n")

    terminal = sum(1 for r in journal.filled() if r.state is OrderState.FILLED)
    logger.info("{} filled order(s) on record", terminal)

    if args.accept_drift:
        # Baseline the *residual*, not the whole position: whatever the journal
        # already explains stays explained, so accepting drift once does not
        # double-count the orders this process placed itself.
        journalled = journal.net_quantity()
        residual = {
            symbol: position.quantity - journalled.get(symbol, Decimal(0))
            for symbol, position in positions.items()
        }
        residual = {s: q for s, q in residual.items() if q != 0}
        journal.set_baseline(residual)
        logger.warning(
            "accepted {} position(s) as baseline: {}",
            len(residual),
            ", ".join(f"{s}={q}" for s, q in residual.items()) or "none",
        )
        return 0

    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
