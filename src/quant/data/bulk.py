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
from datetime import datetime
from pathlib import Path

from loguru import logger

from quant.data.provider import DataProvider
from quant.data.quality import check_result
from quant.data.store import BarStore
from quant.types import Symbol, Timeframe

__all__ = ["BulkResult", "download_universe", "load_universe", "save_universe"]


@dataclass(slots=True)
class BulkResult:
    downloaded: list[Symbol] = field(default_factory=list)
    skipped: list[Symbol] = field(default_factory=list)
    empty: list[Symbol] = field(default_factory=list)
    failed: dict[Symbol, str] = field(default_factory=dict)
    rejected: dict[Symbol, str] = field(default_factory=dict)

    @property
    def attempted(self) -> int:
        return len(self.downloaded) + len(self.empty) + len(self.failed) + len(self.rejected)

    def __str__(self) -> str:
        return (
            f"{len(self.downloaded):,} stored, {len(self.skipped):,} already present, "
            f"{len(self.empty):,} empty, {len(self.rejected):,} rejected on quality, "
            f"{len(self.failed):,} failed"
        )


def save_universe(path: Path, symbols: Sequence[Symbol], meta: dict[str, object]) -> None:
    """Record the universe so a run is reproducible.

    Which symbols were *considered* is as much a part of a backtest as the
    rules. Regenerating the list later from a live API would silently give a
    different universe.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"meta": meta, "symbols": sorted(str(s) for s in symbols)}, indent=2)
    )


def load_universe(path: Path) -> list[Symbol]:
    payload = json.loads(path.read_text())
    return [Symbol(s) for s in payload["symbols"]]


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

    pending: list[Symbol] = []
    for symbol in symbols:
        if skip_existing and store.exists(provider.name, symbol, timeframe):
            result.skipped.append(symbol)
        else:
            pending.append(symbol)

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
