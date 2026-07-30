"""What the system thinks is true, and what the venue says.

    .quant/bin/python scripts/status.py

The first thing to run when something looks wrong, and the body of the daily
digest. It reconciles read-only and prints both views side by side: anything the
journal and the venue disagree about is the story.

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
from quant.execution.paper import PaperBroker
from quant.execution.reconcile import reconcile
from quant.execution.state import OrderState
from quant.risk.kill_switch import KillSwitch


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venue", default="paper")
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=settings.state_dir,
        help="where the journal and broker state live. Point it somewhere "
        "scratch to rehearse without touching live state.",
    )
    args = parser.parse_args()

    if args.venue != "paper":
        raise SystemExit(f"venue {args.venue!r} is not wired up")

    broker = PaperBroker(state_path=args.state_dir / "paper" / "broker.json")
    journal = OrderJournal(args.state_dir / "orders.sqlite")

    equity, cash = broker.get_equity(), broker.get_cash()
    positions = broker.get_positions()
    switch = KillSwitch(flatten_at=settings.kill_switch_max_drawdown_pct / 100.0)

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
    report = reconcile(journal, broker)
    print(f"    {report}")
    for symbol, (expected, actual) in report.drift.items():
        print(f"    DRIFT {symbol}: journal {expected}, venue {actual}")
    for key in report.stale:
        print(f"    STALE {key} — never reached the venue, needs a decision")

    # Peak equity is not tracked across restarts yet; this reports the switch's
    # verdict against *current* equity as peak, which is the optimistic reading.
    # It is here to show the configured thresholds, not to substitute for them.
    state = switch.evaluate(float(equity), float(max(equity, Decimal(1))))
    print(f"\n  kill switch: {state.state.name} ({state.reason})")
    print(f"{'=' * 60}\n")

    terminal = sum(1 for r in journal.filled() if r.state is OrderState.FILLED)
    logger.info("{} filled order(s) on record", terminal)
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
