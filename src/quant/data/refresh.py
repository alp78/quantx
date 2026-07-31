"""Keep the bar store current, one session at a time.

``bulk.py`` fills an empty store; this keeps a full one from going stale. The
two have opposite shapes. Backfill is a long job over many symbols and few
days-per-symbol matters not at all; a refresh is a short job over many symbols
and exactly the last few days, run unattended every night.

**Staleness is the failure mode this exists to prevent, and it is silent.** A
trend system handed a week-old bar does not error — it computes a well-formed
signal from last week's prices and trades on the answer. ``check_freshness``
in the cycle refuses to trade on bars older than four days, so the visible
symptom of no refresh is a system that stops. That is the safe direction, and
it is still an outage.

Two things have to happen every night, and only one of them is obvious:

1. **Append the new session.** One call for the whole exchange.
2. **Refetch anything that had a corporate action.** ``adjusted_close`` is
   computed backwards from the latest price, so a split rewrites every
   historical bar at the vendor while the copy on disk keeps the old basis.
   Append the post-split bar to pre-split history and a 2:1 split enters the
   series as a 50% overnight fall. Nothing about the file looks wrong; the
   strategy simply sees a crash that did not happen, stops out, and moves on.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta

from loguru import logger

from quant.data.eodhd_provider import EODHDProvider
from quant.data.store import BarStore
from quant.types import Symbol, Timeframe

__all__ = ["MAX_CATCHUP_DAYS", "RefreshResult", "refresh", "sessions_to_fetch"]

#: Never walk back further than this in one run.
#:
#: A store that is months behind is not a refresh problem, it is a restore
#: problem: ``scripts/build_universe.py`` fetches full history far more
#: efficiently than this can day by day. Bounding the loop also means a broken
#: watermark cannot turn one scheduled run into thousands of calls.
MAX_CATCHUP_DAYS = 10


@dataclass(slots=True)
class RefreshResult:
    sessions: list[date] = field(default_factory=list)
    updated: set[Symbol] = field(default_factory=set)
    """Symbols that gained at least one bar."""

    readjusted: set[Symbol] = field(default_factory=set)
    """Symbols whose whole history was refetched after a corporate action."""

    failed: dict[Symbol, str] = field(default_factory=dict)
    calls: int = 0

    @property
    def ok(self) -> bool:
        return not self.failed

    def __str__(self) -> str:
        return (
            f"{len(self.sessions)} session(s), {len(self.updated):,} symbols updated, "
            f"{len(self.readjusted):,} readjusted, {len(self.failed):,} failed, "
            f"{self.calls} API call(s)"
        )


def sessions_to_fetch(
    store: BarStore,
    provider_name: str,
    benchmark: Symbol,
    *,
    now: datetime,
    timeframe: Timeframe = Timeframe.D1,
    max_days: int = MAX_CATCHUP_DAYS,
) -> list[date]:
    """Calendar days between the store's last bar and today.

    The benchmark is the watermark because it is the one symbol guaranteed to
    print on every session — a thinly traded name can miss a day legitimately,
    and using it would make the store chase a bar that will never arrive. The
    cycle already refuses to run without this symbol, so it cannot be absent.

    Weekends and holidays are included and simply come back empty; asking the
    vendor for a closed day costs one call and answering "is the NYSE open"
    locally would mean shipping a holiday calendar and keeping it right.
    """
    stored = store.read(provider_name, benchmark, timeframe)
    today = now.date()
    if stored.empty:
        raise ValueError(
            f"{benchmark} is not in the store, so there is no watermark to refresh "
            "from. Run scripts/build_universe.py first — a refresh appends to "
            "history, it does not create it."
        )

    last = stored.index[-1].date()
    days = [last + timedelta(days=n) for n in range(1, (today - last).days + 1)]
    if len(days) > max_days:
        logger.warning(
            "store is {} days behind at {}; refreshing only the most recent {}. "
            "A gap this size is a restore, not a refresh — see scripts/build_universe.py",
            len(days),
            last,
            max_days,
        )
        days = days[-max_days:]
    return days


def refresh(
    provider: EODHDProvider,
    store: BarStore,
    universe: Sequence[Symbol],
    *,
    benchmark: Symbol,
    now: datetime | None = None,
    timeframe: Timeframe = Timeframe.D1,
    max_days: int = MAX_CATCHUP_DAYS,
) -> RefreshResult:
    """Bring the store up to today for every symbol in ``universe``."""
    moment = now or datetime.now(UTC)
    result = RefreshResult()
    wanted = set(universe) | {benchmark}

    for day in sessions_to_fetch(
        store, provider.name, benchmark, now=moment, timeframe=timeframe, max_days=max_days
    ):
        result.calls += 1
        bars = provider.fetch_bulk_day(day)
        if not bars:
            logger.debug("{}: no bars — closed", day)
            continue

        result.sessions.append(day)
        stored = 0
        for symbol, frame in bars.items():
            if symbol not in wanted or frame.empty:
                continue
            try:
                store.upsert(provider.name, symbol, timeframe, frame)
            except Exception as exc:  # one symbol must not stop the night
                result.failed[symbol] = f"{type(exc).__name__}: {exc}"
                continue
            result.updated.add(symbol)
            stored += 1
        logger.info("{}: {:,} of {:,} returned symbols are ours", day, stored, len(bars))

        result.calls += 2
        touched = provider.fetch_corporate_actions(day) & wanted
        for symbol in sorted(touched, key=str):
            _readjust(provider, store, symbol, timeframe, result)

    logger.info("refresh: {}", result)
    return result


def _readjust(
    provider: EODHDProvider,
    store: BarStore,
    symbol: Symbol,
    timeframe: Timeframe,
    result: RefreshResult,
) -> None:
    """Refetch a symbol's whole history after a split or dividend.

    The entire series, not the recent part: the vendor re-derives
    ``adjusted_close`` for every bar back to listing, so a partial refetch
    leaves the same discontinuity further back, where it is harder to see and
    just as wrong.

    ``write`` rather than ``upsert``, for the same reason — merging would keep
    the stale rows this call exists to replace.
    """
    stored = store.read(provider.name, symbol, timeframe)
    if stored.empty:
        return

    since = stored.index[0].to_pydatetime()
    result.calls += 1
    try:
        fetched = provider.fetch_ohlcv(symbol, timeframe, since, datetime.now(UTC))
        if fetched.bars.empty:
            result.failed[symbol] = "corporate action, but the refetch came back empty"
            return
        store.write(provider.name, symbol, timeframe, fetched.bars)
    except Exception as exc:
        # Loud, because the alternative is a split sitting in the series as a
        # price move. The next run retries it: the action is still on that
        # day's list until the day falls out of the window.
        result.failed[symbol] = f"readjust failed: {type(exc).__name__}: {exc}"
        logger.error("could not readjust {} after a corporate action: {}", symbol, exc)
        return
    result.readjusted.add(symbol)
    logger.info("readjusted {} after a corporate action ({:,} bars)", symbol, len(fetched.bars))
