"""Bulk universe download.

Downloading tens of thousands of symbols is a long-running job over a flaky
network, so the design goal is that **interrupting it costs nothing**. Every
symbol already in the store is skipped, failures are recorded rather than fatal,
and re-running picks up exactly where it stopped.

That property comes free from the store being idempotent (week 1's gate). It is
the first time that gate actually pays for itself.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from loguru import logger

from quantx.data.instruments import common_stock_only
from quantx.data.provider import DataProvider
from quantx.data.quality import check_result
from quantx.data.store import BarStore
from quantx.types import Symbol, Timeframe

__all__ = ["BulkResult", "download_universe", "load_universe", "save_universe"]

#: How far after the requested start stored data may begin before it is called
#: short. A symbol that listed later legitimately starts later; this only has to
#: be tight enough to catch a window that changed between runs.
_COVERAGE_SLACK = timedelta(days=7)


@dataclass(slots=True)
class BulkResult:
    downloaded: list[Symbol] = field(default_factory=list)
    skipped: list[Symbol] = field(default_factory=list)
    empty: list[Symbol] = field(default_factory=list)
    failed: dict[Symbol, str] = field(default_factory=dict)
    rejected: dict[Symbol, str] = field(default_factory=dict)
    partial: dict[Symbol, str] = field(default_factory=dict)
    """Skipped symbols whose stored window does not cover the request."""

    @property
    def attempted(self) -> int:
        return len(self.downloaded) + len(self.empty) + len(self.failed) + len(self.rejected)

    def __str__(self) -> str:
        return (
            f"{len(self.downloaded):,} stored, {len(self.skipped):,} already present, "
            f"{len(self.empty):,} empty, {len(self.rejected):,} rejected on quality, "
            f"{len(self.failed):,} failed"
            + (f", {len(self.partial):,} skipped with short coverage" if self.partial else "")
        )


def save_universe(path: Path, symbols: Sequence[Symbol], meta: dict[str, object]) -> None:
    """Record the universe so a run is reproducible.

    Which symbols were *considered* is as much a part of a backtest as the
    rules. Regenerating the list later from a live API would silently give a
    different universe.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"meta": meta, "symbols": sorted(str(s) for s in symbols)}, indent=2),
        encoding="utf-8",
    )


def load_universe(path: Path, *, common_stock: bool = True) -> list[Symbol]:
    """The stored universe, warrants and units removed by default.

    Filtered on the way *out* rather than only at build time, because the
    universe on disk was built before the problem was known and rebuilding it
    needs a live EODHD subscription. Every consumer gets the corrected list
    without a re-download.

    Pass ``common_stock=False`` to see what was stored, which is what
    ``tests`` and any audit of the filter itself should do.
    """
    payload = json.loads(path.read_text(encoding="utf-8"))
    symbols = [Symbol(s) for s in payload["symbols"]]
    if not common_stock:
        return symbols

    kept = common_stock_only(symbols)
    dropped = len(symbols) - len(kept)
    if dropped:
        # Logged every load, not once at build time: a silent filter is how a
        # universe quietly becomes something other than what the docs claim.
        logger.info(
            "universe: {:,} symbols, {:,} non-common-stock dropped (warrants, units, rights)",
            len(kept),
            dropped,
        )
    return kept


def _plan(
    provider_name: str,
    store: BarStore,
    symbols: Sequence[Symbol],
    timeframe: Timeframe,
    *,
    since: datetime,
    until: datetime | None,
    skip_existing: bool,
    result: BulkResult,
) -> list[Symbol]:
    """Split the universe into what to fetch and what is already on disk.

    ``exists`` answers "is there a file", not "does it cover what was asked
    for". A file written by an earlier run over a shorter window is silently
    trusted, and the shortfall surfaces somewhere far away: a stale BTC
    benchmark covering one year of nine left a regime filter on for 9.4% of
    bars, and the system read as "no setups" rather than as broken.

    Short coverage is recorded rather than acted on, because a delisted symbol
    legitimately has less data than was requested and re-fetching the whole
    universe every run would be worse.
    """
    pending: list[Symbol] = []
    for symbol in symbols:
        if not (skip_existing and store.exists(provider_name, symbol, timeframe)):
            pending.append(symbol)
            continue

        result.skipped.append(symbol)
        stored = store.read(provider_name, symbol, timeframe)
        if stored.empty or stored.index[-1] < since:
            result.partial[symbol] = "stored data does not reach the requested window"
        elif stored.index[0] > since + _COVERAGE_SLACK:
            result.partial[symbol] = f"starts {stored.index[0].date()}, requested {since.date()}"
        elif until is not None and stored.index[-1] < until - _COVERAGE_SLACK:
            # Only the *start* was checked before, so a symbol whose data
            # stopped two years early was silently accepted as complete. A
            # delisting explains many of these legitimately, which is why it is
            # recorded rather than refetched.
            result.partial[symbol] = f"ends {stored.index[-1].date()}, requested {until.date()}"

    if result.partial:
        logger.warning(
            "{:,} skipped symbols do not cover the requested window (delisting "
            "explains many; a changed window explains the rest) — re-run with "
            "skip_existing=False to refetch",
            len(result.partial),
        )
    return pending


def download_universe(
    provider: DataProvider,
    store: BarStore,
    symbols: Sequence[Symbol],
    timeframe: Timeframe,
    *,
    since: datetime,
    until: datetime,
    max_workers: int = 8,
    skip_existing: bool = True,
    min_bars: int = 100,
    strict_quality: bool = False,
    on_progress: Callable[[int, int], None] | None = None,
) -> BulkResult:
    """Fetch every symbol into the store.

    ``strict_quality=False`` by default: over 20,000 real tickers a handful will
    have genuinely odd history, and one bad symbol must not abort a job that
    takes an hour. Rejections are recorded and reported instead.
    """
    result = BulkResult()

    pending = _plan(
        provider.name,
        store,
        symbols,
        timeframe,
        since=since,
        until=until,
        skip_existing=skip_existing,
        result=result,
    )

    logger.info(
        "universe: {:,} symbols, {:,} already stored, {:,} to fetch",
        len(symbols),
        len(result.skipped),
        len(pending),
    )
    if not pending:
        return result

    def fetch(symbol: Symbol) -> tuple[Symbol, str, str]:
        try:
            fetched = provider.fetch_ohlcv(symbol, timeframe, since, until)
            if len(fetched.bars) < min_bars:
                return symbol, "empty", f"{len(fetched.bars)} bars"

            report = check_result(fetched, expect_continuous=False)
            if not report.ok and strict_quality:
                return symbol, "rejected", "; ".join(str(i) for i in report.errors)[:200]

            store.upsert(provider.name, symbol, timeframe, fetched.bars)
        except Exception as exc:  # one symbol must not stop the run
            return symbol, "failed", f"{type(exc).__name__}: {exc}"
        else:
            return symbol, "ok", ""

    done = 0
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = {pool.submit(fetch, s): s for s in pending}
        for future in as_completed(futures):
            symbol, status, detail = future.result()
            match status:
                case "ok":
                    result.downloaded.append(symbol)
                case "empty":
                    result.empty.append(symbol)
                case "rejected":
                    result.rejected[symbol] = detail
                case _:
                    result.failed[symbol] = detail

            done += 1
            if on_progress is not None and done % 250 == 0:
                on_progress(done, len(pending))

    logger.info("download complete: {}", result)
    return result
