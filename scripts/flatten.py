"""Close every position, now.

    .quant/bin/python scripts/flatten.py --dry-run     # always do this first
    .quant/bin/python scripts/flatten.py --confirm

This is the manual half of the kill switch: the thing you run at 3am when
something is wrong and you do not yet know what. It deliberately does **not**
consult the strategy, the journal's opinion of what should be held, or any
signal. It asks the venue what is open and closes it.

Design rules, each of which is there because the alternative fails exactly when
this script is needed:

* **The venue is the source of truth.** A position the journal does not know
  about is still your money, and is closed.
* **``--confirm`` is required.** No default that trades.
* **Orders are journalled first**, like any other, so flattening is itself
  crash-safe and a second run does not double-sell.
* **Every failure is reported and the script keeps going.** One symbol that
  will not close must not prevent the other nine from closing.
* **Exit code is non-zero if anything is still open**, so a wrapper or a human
  can tell at a glance whether it finished the job.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from loguru import logger

from quant.config import settings
from quant.execution.broker import Broker
from quant.execution.cycle import TradingCycle
from quant.execution.journal import OrderJournal
from quant.execution.paper import PaperBroker
from quant.risk.kill_switch import KillSwitch
from quant.types import Symbol


def build_broker(venue: str, state_dir: Path) -> Broker:
    """Only paper is wired up. Live venues land here when they exist."""
    if venue == "paper":
        return PaperBroker(state_path=state_dir / "paper" / "broker.json")
    raise SystemExit(
        f"venue {venue!r} is not wired up. Flattening a venue this script cannot "
        f"reach is worse than not running it: add the broker first."
    )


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
    parser.add_argument("--confirm", action="store_true", help="actually place the orders")
    parser.add_argument("--dry-run", action="store_true", help="show what would be closed")
    args = parser.parse_args()

    if args.confirm == args.dry_run:
        parser.error("pass exactly one of --confirm or --dry-run")

    broker = build_broker(args.venue, args.state_dir)
    positions = broker.get_positions()

    if not positions:
        logger.info("nothing open at {} — nothing to do", broker.name)
        return 0

    print(f"\n  {'symbol':<16}{'quantity':>16}{'avg price':>14}")
    print(f"  {'-' * 46}")
    for symbol, position in sorted(positions.items(), key=lambda kv: str(kv[0])):
        print(f"  {symbol!s:<16}{position.quantity:>16}{position.avg_price:>14}")
    print()

    if args.dry_run:
        logger.info("dry run: {} position(s) would be closed", len(positions))
        return 0

    journal = OrderJournal(args.state_dir / "orders.sqlite")
    cycle = TradingCycle(
        journal=journal,
        broker=broker,
        # Thresholds are irrelevant here — the cycle is being told to go flat
        # explicitly. It still runs reconciliation first, which is the point of
        # going through it rather than submitting by hand.
        kill_switch=KillSwitch(),
        system="flatten",
    )

    cycle_id = f"flatten-{datetime.now(UTC):%Y%m%dT%H%M%S}"
    targets: dict[Symbol, Decimal] = dict.fromkeys(positions, Decimal(0))
    report = cycle.run(cycle_id, targets)
    cycle.collect_fills()

    for key, error in report.failed.items():
        logger.error("FAILED to close via {}: {}", key, error)

    remaining = broker.get_positions()
    if remaining:
        logger.error(
            "{} position(s) STILL OPEN: {}. Close them at the venue by hand.",
            len(remaining),
            ", ".join(str(s) for s in remaining),
        )
        return 1

    logger.info("flat at {}", broker.name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
