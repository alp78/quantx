"""Entry point the systemd timer invokes.

    python -m quant.run_cycle                       # today's cycle
    python -m quant.run_cycle --targets t.json      # explicit targets
    python -m quant.run_cycle --dry-run             # decide, do not send

One cycle, then exit. See :mod:`quant.execution.cycle` for why the ordering
inside a cycle is what it is, and ``docs/RUNBOOK.md`` for what to do when this
reports a problem.

**Targets come from a file, not from a strategy — deliberately, for now.** The
bridge from a strategy to a set of target quantities needs per-position state
that survives restarts: System 4's stop is a 20% trailing stop measured from
each position's high-water mark since entry, and that mark is not derivable from
the bars alone. Until that state is persisted and proven to replay identically
to a backtest, having this file compute targets would be inventing them. A file
is honest about where the numbers came from, and makes the whole execution path
testable today.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from loguru import logger

from quant.config import settings
from quant.execution.broker import Broker
from quant.execution.cycle import TradingCycle, target_to_orders
from quant.execution.journal import OrderJournal
from quant.execution.paper import PaperBroker
from quant.execution.reconcile import reconcile
from quant.notify.telegram import TelegramNotifier, format_digest
from quant.risk.kill_switch import KillSwitch
from quant.types import Symbol

__all__ = ["load_targets", "main"]


def load_targets(path: Path | None) -> dict[Symbol, Decimal]:
    """``{"AAPL.US": "12"}`` -> target quantities.

    Quantities are parsed from strings so a target can never pick up a float's
    rounding on the way in.
    """
    if path is None:
        return {}
    payload = json.loads(path.read_text())
    return {Symbol(k): Decimal(str(v)) for k, v in payload.items()}


def build_broker(venue: str, state_dir: Path) -> Broker:
    if venue == "paper":
        return PaperBroker(state_path=state_dir / "paper" / "broker.json")
    # Live venues are not wired up. See the note in the module docstring of
    # scripts/flatten.py: a venue this process cannot reach is worse than none.
    raise SystemExit(f"venue {venue!r} is not wired up")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venue", default="paper")
    parser.add_argument("--state-dir", type=Path, default=settings.state_dir)
    parser.add_argument("--targets", type=Path, default=None)
    parser.add_argument("--system", default="system4")
    parser.add_argument(
        "--cycle-id",
        default=None,
        help="defaults to today's date. Re-running the same id is safe and "
        "sends nothing twice — that is the recovery path, not a workaround.",
    )
    parser.add_argument(
        "--peak-equity",
        type=Decimal,
        default=None,
        help="seed the drawdown peak. Only needed on a fresh journal: the peak "
        "normally comes from recorded equity history and survives restarts. "
        "Starting a rebuilt journal mid-drawdown without this leaves the kill "
        "switch blind until a new peak is set.",
    )
    parser.add_argument("--dry-run", action="store_true", help="decide but do not send")
    args = parser.parse_args(argv)

    cycle_id = args.cycle_id or f"{datetime.now(UTC):%Y%m%d}"
    targets = load_targets(args.targets)

    broker = build_broker(args.venue, args.state_dir)
    journal = OrderJournal(args.state_dir / "orders.sqlite")
    switch = KillSwitch.from_max_drawdown(settings.kill_switch_max_drawdown_pct / 100.0)

    cycle = TradingCycle(journal=journal, broker=broker, kill_switch=switch, system=args.system)

    if args.dry_run:
        # Reconcile and decide, then stop before anything is journalled. Useful
        # for "what would it do tonight", and safe because nothing is written.
        report = reconcile(journal, broker)
        held = {s: p.quantity for s, p in broker.get_positions().items()}
        planned = target_to_orders(targets, held)
        for symbol, side, quantity in planned:
            logger.info("would {} {} {}", side.value, quantity, symbol)
        logger.info("dry run: {} order(s), reconciliation {}", len(planned), report)
        return 0 if report.ok else 1

    report = cycle.run(cycle_id, targets, peak_equity=args.peak_equity)
    cycle.collect_fills()

    token = settings.telegram_bot_token
    if token is not None and settings.telegram_chat_id:
        notifier = TelegramNotifier(token.get_secret_value(), settings.telegram_chat_id)
        notifier.send(format_digest(report, equity=f"{broker.get_equity():,.2f}"))

    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
