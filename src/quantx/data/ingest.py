"""Ingest orchestration: fetch -> validate -> store.

Validation sits *between* fetch and store deliberately. Bad data that reaches
the store gets merged into the history and is then hard to distinguish from
good data later. Catching it at the boundary keeps the store trustworthy.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from loguru import logger

from quantx.data.provider import DataProvider
from quantx.data.quality import QualityReport, check_result
from quantx.data.store import BarStore
from quantx.types import Symbol, Timeframe

__all__ = ["IngestResult", "ingest", "ingest_many"]


@dataclass(frozen=True, slots=True)
class IngestResult:
    symbol: Symbol
    timeframe: Timeframe
    report: QualityReport
    n_fetched: int
    n_stored: int
    stored: bool

    @property
    def ok(self) -> bool:
        return self.report.ok


def ingest(
    provider: DataProvider,
    store: BarStore,
    symbol: Symbol,
    timeframe: Timeframe,
    *,
    since: datetime,
    until: datetime,
    expect_continuous: bool = True,
    strict: bool = True,
) -> IngestResult:
    """Fetch, validate and store one symbol.

    With ``strict=True`` a quality error aborts before anything is written, so a
    failed ingest leaves the store exactly as it was. This is what makes
    re-running safe after a failure.
    """
    result = provider.fetch_ohlcv(symbol, timeframe, since, until)
    report = check_result(result, expect_continuous=expect_continuous)

    if not report.ok:
        logger.error("{} {}: refusing to store\n{}", symbol, timeframe.value, report)
        if strict:
            report.raise_if_failed()
        return IngestResult(symbol, timeframe, report, len(result.bars), 0, stored=False)

    for issue in report.warnings:
        logger.warning("{} {}: {}", symbol, timeframe.value, issue)

    store.upsert(provider.name, symbol, timeframe, result.bars)
    n_stored = len(store.read(provider.name, symbol, timeframe))

    logger.info(
        "{} {}: fetched {} bars, store now holds {}",
        symbol,
        timeframe.value,
        len(result.bars),
        n_stored,
    )
    return IngestResult(symbol, timeframe, report, len(result.bars), n_stored, stored=True)


def ingest_many(
    provider: DataProvider,
    store: BarStore,
    symbols: list[Symbol],
    timeframe: Timeframe,
    *,
    since: datetime,
    until: datetime,
    expect_continuous: bool = True,
) -> list[IngestResult]:
    """Ingest several symbols, continuing past individual failures.

    Never strict: one bad symbol should not abort the run. Failures are logged
    and reported, and nothing is written for them.
    """
    results: list[IngestResult] = []
    for symbol in symbols:
        try:
            results.append(
                ingest(
                    provider,
                    store,
                    symbol,
                    timeframe,
                    since=since,
                    until=until,
                    expect_continuous=expect_continuous,
                    strict=False,
                )
            )
        except Exception as exc:  # one symbol must not stop the run
            logger.exception("{} {}: ingest failed: {}", symbol, timeframe.value, exc)

    failed = [r for r in results if not r.ok]
    logger.info("ingested {}/{} symbols", len(results) - len(failed), len(symbols))
    return results
