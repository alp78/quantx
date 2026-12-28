"""``DataProvider`` backed by ccxt.

Pagination is the whole job. ``fetch_ohlcv`` returns at most a few hundred to a
few thousand bars per call, so history requires walking forward with a cursor.
Two failure modes are guarded explicitly, because both are silent otherwise:

1. **The venue ignores ``since``.** Kraken returns only the most recent ~720
   bars regardless of what you ask for. Naive pagination re-requests the same
   window forever. The cursor-progress guard breaks out, and the coverage check
   in :mod:`quantx.data.quality` reports it.
2. **The venue returns bars outside the requested window**, which would
   otherwise silently widen your backtest period.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import ccxt
import pandas as pd
from loguru import logger

from quantx.data.provider import FetchResult
from quantx.types import OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol, Timeframe

__all__ = ["CCXTProvider"]

#: Venues known to ignore `since` on the OHLCV endpoint — verified 2026-07-30.
#: Usable for live prices, never for history.
KNOWN_SINCE_IGNORING = frozenset({"kraken"})

_MAX_PAGES = 10_000  # backstop; ~10M bars at 1000/page


class CCXTProvider:
    """Read-only market data via ccxt. No API key required."""

    def __init__(
        self,
        exchange_id: str = "binance",
        *,
        page_limit: int = 1000,
        params: dict[str, Any] | None = None,
    ) -> None:
        if not hasattr(ccxt, exchange_id):
            raise ValueError(f"unknown ccxt exchange: {exchange_id!r}")

        self._exchange_id = exchange_id
        self._page_limit = page_limit
        # enableRateLimit makes ccxt sleep between calls per the venue's limits.
        self._exchange: Any = getattr(ccxt, exchange_id)(
            {"enableRateLimit": True, **(params or {})}
        )

        if exchange_id in KNOWN_SINCE_IGNORING:
            logger.warning(
                "{} ignores `since` on fetch_ohlcv and returns only recent bars. "
                "Safe for live prices, unusable for history.",
                exchange_id,
            )

    @property
    def name(self) -> str:
        return self._exchange_id

    def list_symbols(self) -> list[Symbol]:
        self._exchange.load_markets()
        return [Symbol(s) for s in sorted(self._exchange.symbols or [])]

    def markets(self) -> dict[str, dict[str, Any]]:
        """Venue metadata per symbol: base, quote, spot/active flags, precision.

        Needed to build a universe — ``list_symbols`` cannot distinguish a spot
        pair from a perpetual, or a coin from a leveraged token. Note that this
        describes the venue **today**, which is why any universe derived from it
        carries survivorship bias.
        """
        return dict(self._exchange.load_markets())

    def fetch_ohlcv(
        self,
        symbol: Symbol,
        timeframe: Timeframe,
        since: datetime,
        until: datetime,
    ) -> FetchResult:
        if since.tzinfo is None or until.tzinfo is None:
            raise ValueError("since/until must be timezone-aware")
        if since > until:
            raise ValueError(f"since ({since}) is after until ({until})")

        since_ms = int(since.timestamp() * 1000)
        until_ms = int(until.timestamp() * 1000)
        step_ms = timeframe.milliseconds

        rows: list[list[float]] = []
        cursor = since_ms
        pages = 0

        while cursor <= until_ms and pages < _MAX_PAGES:
            batch = self._exchange.fetch_ohlcv(
                str(symbol), timeframe.value, since=cursor, limit=self._page_limit
            )
            pages += 1

            if not batch:
                break

            rows.extend(batch)
            last_ts = int(batch[-1][0])
            next_cursor = last_ts + step_ms

            # Cursor made no forward progress: the venue is ignoring `since`, or
            # we have reached the end of available history. Either way, stop —
            # continuing would loop forever on the same window.
            if next_cursor <= cursor:
                logger.warning(
                    "{}: cursor stalled at {} for {} {} after {} page(s); "
                    "stopping. The venue may be ignoring `since`.",
                    self._exchange_id,
                    pd.Timestamp(cursor, unit="ms", tz="UTC"),
                    symbol,
                    timeframe.value,
                    pages,
                )
                break

            cursor = next_cursor

            # A short page means history is exhausted.
            if len(batch) < self._page_limit:
                break

        if pages >= _MAX_PAGES:
            logger.warning("{}: hit the {} page backstop", self._exchange_id, _MAX_PAGES)

        return FetchResult(
            bars=self._to_frame(rows, since_ms, until_ms),
            symbol=symbol,
            timeframe=timeframe,
            requested_since=since,
            requested_until=until,
            provider=self._exchange_id,
        )

    @staticmethod
    def _to_frame(rows: list[list[float]], since_ms: int, until_ms: int) -> pd.DataFrame:
        if not rows:
            idx = pd.DatetimeIndex([], tz="UTC", name=TIMESTAMP_INDEX)
            return pd.DataFrame({c: pd.Series(dtype="float64") for c in OHLCV_COLUMNS}, index=idx)

        df = pd.DataFrame(rows, columns=["ts", *OHLCV_COLUMNS])

        # Pagination windows overlap at the boundaries; drop the repeats.
        df = df.drop_duplicates(subset="ts", keep="last")

        # Never return bars outside what was asked for — that would silently
        # widen the backtest window.
        df = df[(df["ts"] >= since_ms) & (df["ts"] <= until_ms)]

        idx = pd.DatetimeIndex(pd.to_datetime(df["ts"], unit="ms", utc=True), name=TIMESTAMP_INDEX)
        out = pd.DataFrame(
            {c: df.loc[:, c].to_numpy(dtype="float64") for c in OHLCV_COLUMNS}, index=idx
        )
        return out.sort_index()
