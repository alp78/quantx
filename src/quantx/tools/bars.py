"""Bring the bar store up to today. The timer runs this before every cycle.

    quantx bars
    quantx bars --dry-run

Without this, nothing refreshes the prices the strategy decides on. That
failure is quiet in the worst way: the cycle's ``check_freshness`` refuses to
trade on bars more than four days old, so the system does not trade badly — it
simply stops, correctly, and says so in a log nobody is reading. Four days
later the account has done nothing and everything looks fine.

Costs three API calls per session plus one per symbol that had a split or a
dividend — a few hundred a day against a 100,000/day budget, against 21,570 if
each symbol were fetched on its own.

Exit code is non-zero when any symbol failed or the store is still stale
afterwards, so the timer can page on it without parsing the output.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime

from loguru import logger

from quantx.config import settings
from quantx.data.bulk import load_universe
from quantx.data.eodhd_provider import EODHDProvider
from quantx.data.refresh import MAX_CATCHUP_DAYS, refresh, sessions_to_fetch
from quantx.data.store import BarStore
from quantx.picks import PickBook
from quantx.research.config import BENCHMARK, UNIVERSE_PATH
from quantx.run_cycle import MAX_BAR_AGE, notify
from quantx.types import Timeframe


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="report which sessions are missing and stop, without fetching",
    )
    parser.add_argument(
        "--max-days",
        type=int,
        default=MAX_CATCHUP_DAYS,
        help="how far back to walk in one run. A store further behind than this "
        "wants quantx universe, which fetches full history far more "
        "efficiently than this can day by day.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    now = datetime.now(UTC)

    # Everything the cycle may be asked to decide on: the stored universe, if
    # one was built, and the stocks a person picked. A pick whose prices went
    # stale would be a position whose stop is checked against last week.
    picks = [p.symbol for p in PickBook(settings.state_dir / "picks.json")]
    if not UNIVERSE_PATH.exists() and not picks:
        raise SystemExit(
            "nothing to refresh — pick stocks with quantx picks add, "
            "or build the full universe with quantx universe"
        )

    store = BarStore(settings.parquet_dir)
    universe = [*(load_universe(UNIVERSE_PATH) if UNIVERSE_PATH.exists() else []), *picks]

    if args.dry_run:
        pending = sessions_to_fetch(store, "eodhd", BENCHMARK, now=now, max_days=args.max_days)
        print(
            f"\n  {len(pending)} session(s) to fetch: "
            f"{', '.join(d.isoformat() for d in pending) or 'none — up to date'}\n"
        )
        return 0

    with EODHDProvider(settings.eodhd_token) as provider:
        result = refresh(
            provider,
            store,
            universe,
            benchmark=BENCHMARK,
            now=now,
            max_days=args.max_days,
        )

    # The point of the whole exercise, checked rather than assumed. A run that
    # fetched sessions and left the store stale anyway is the failure this
    # script exists to prevent, and it must not exit 0.
    latest = store.read("eodhd", BENCHMARK, Timeframe.D1)
    if latest.empty:
        raise SystemExit(f"{BENCHMARK} vanished from the store during the refresh")
    age = now - latest.index[-1].to_pydatetime()

    print(f"\n{'=' * 66}")
    print("  BAR REFRESH")
    print(f"{'=' * 66}")
    print(f"  sessions      {len(result.sessions)}")
    print(f"  updated       {len(result.updated):,} symbols")
    print(f"  readjusted    {len(result.readjusted):,} after corporate actions")
    print(f"  failed        {len(result.failed):,}")
    print(f"  API calls     {result.calls}")
    print(f"  last bar      {latest.index[-1]:%Y-%m-%d} ({age.days} day(s) old)")
    print(f"{'=' * 66}\n")

    for symbol, why in list(result.failed.items())[:20]:
        logger.error("{}: {}", symbol, why)

    if age > MAX_BAR_AGE:
        logger.error(
            "store is still {} days stale after refreshing — the cycle will refuse "
            "to trade (limit {} days). Treat as an outage, RUNBOOK section 5.",
            age.days,
            MAX_BAR_AGE.days,
        )
        notify(
            f"⚠️ bars are {age.days} days stale after a refresh (limit "
            f"{MAX_BAR_AGE.days}). Tonight's cycle will refuse to trade."
        )
        return 1

    if not result.ok:
        # Only on failure. A refresh that worked is not news, and a channel that
        # sends a message every night is a channel that gets muted — taking the
        # nights that mattered with it.
        notify(
            f"⚠️ bar refresh: {len(result.failed)} symbol(s) failed\n\n"
            + "\n".join(f"{s}: {why}" for s, why in list(result.failed.items())[:10])
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
