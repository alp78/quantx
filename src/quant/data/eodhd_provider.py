"""``DataProvider`` backed by EODHD.

The equity counterpart to :mod:`quant.data.ccxt_provider`. Same protocol, so the
quality suite, store and ingest path work on it unchanged.

**Price adjustment is the whole difficulty here.** EODHD returns raw ``open``,
``high``, ``low``, ``close`` plus a separate ``adjusted_close``. Using
``adjusted_close`` as the close while leaving the other three raw produces bars
where high and low do not bracket the close — the quality suite would (rightly)
reject every one. Scaling all four by ``adjusted_close / close`` keeps them
internally consistent.

The scale of this is easy to underestimate. AAPL on 1995-01-03 closed at 38.37
raw and 0.2839 adjusted — a factor of ~135. Feeding raw closes into a
mean-reversion system would register a series of catastrophic phantom crashes on
every split.

⚠️ **Volume is deliberately left unadjusted.** ``adjusted_close`` folds in both
splits *and* dividends, but volume should only ever be adjusted for splits, so
reusing that factor would over-adjust it. Leaving volume raw also happens to be
what liquidity filters want: raw price times raw volume is the true historical
dollar volume traded. Compute dollar-volume filters from ``adjust=False`` bars.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

import httpx
import numpy as np
import pandas as pd
from loguru import logger

from quant.data.provider import FetchResult
from quant.types import OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol, Timeframe

__all__ = ["DEMO_SYMBOLS", "EODHDProvider"]

_BASE_URL = "https://eodhd.com/api"

#: Timeframes the /eod endpoint serves. Intraday is a different endpoint with
#: much shallower history and is not what this project trades.
_PERIOD_FOR = {Timeframe.D1: "d", Timeframe.W1: "w"}

#: Full history, all data types, no call limit — and no account required.
#: Develop against these rather than burning a free key's 20 calls/day.
DEMO_SYMBOLS: frozenset[str] = frozenset(
    {"AAPL.US", "TSLA.US", "VTI.US", "AMZN.US", "BTC-USD.CC", "EURUSD.FOREX"}
)


class EODHDProvider:
    """End-of-day equity bars from EODHD.

    Symbols are ``TICKER.EXCHANGE`` (e.g. ``AAPL.US``). With the default
    ``api_token="demo"`` only :data:`DEMO_SYMBOLS` resolve, but they resolve with
    full history and no rate limit.
    """

    def __init__(
        self,
        api_token: str = "demo",
        *,
        adjust: bool = True,
        timeout: float = 30.0,
        client: httpx.Client | None = None,
    ) -> None:
        if not api_token:
            raise ValueError("api_token must not be empty")
        self._token = api_token
        self._adjust = adjust
        self._client = client or httpx.Client(timeout=timeout)

        if api_token == "demo":
            logger.info("EODHD demo token: only {} resolve", sorted(DEMO_SYMBOLS))

    @property
    def name(self) -> str:
        return "eodhd"

    @property
    def is_demo(self) -> bool:
        return self._token == "demo"

    # -- http ---------------------------------------------------------------

    def _get(self, path: str, params: dict[str, str]) -> Any:
        response = self._client.get(
            f"{_BASE_URL}/{path}",
            params={**params, "api_token": self._token, "fmt": "json"},
        )
        if response.status_code == httpx.codes.UNAUTHORIZED:
            raise PermissionError("EODHD rejected the API token. Check EODHD_API_KEY in .env.")
        if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
            raise RuntimeError(
                "EODHD daily API call limit reached. The free tier allows 20/day; "
                "develop against api_token='demo' instead, which is unlimited."
            )
        response.raise_for_status()
        return response.json()

    # -- protocol -----------------------------------------------------------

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

        period = _PERIOD_FOR.get(timeframe)
        if period is None:
            raise ValueError(
                f"EODHD's /eod endpoint serves {sorted(t.value for t in _PERIOD_FOR)}, "
                f"not {timeframe.value}. Intraday needs a different endpoint and has "
                f"far shallower history."
            )

        if self.is_demo and str(symbol) not in DEMO_SYMBOLS:
            raise ValueError(
                f"{symbol!r} is not available on the demo token. "
                f"Use one of {sorted(DEMO_SYMBOLS)}, or supply a real api_token."
            )

        rows = self._get(
            f"eod/{symbol}",
            {
                "from": since.date().isoformat(),
                "to": until.date().isoformat(),
                "period": period,
            },
        )

        return FetchResult(
            bars=self._to_frame(rows if isinstance(rows, list) else []),
            symbol=symbol,
            timeframe=timeframe,
            requested_since=since,
            requested_until=until,
            provider=self.name,
        )

    def list_symbols(self, exchange: str = "US") -> list[Symbol]:
        """Every ticker on an exchange, **including delisted ones on paid plans**.

        Costs one API call. On the free tier this is one of only 20 per day.
        """
        if self.is_demo:
            return [Symbol(s) for s in sorted(DEMO_SYMBOLS)]

        rows = self._get(f"exchange-symbol-list/{exchange}", {})
        if not isinstance(rows, list):
            return []
        return [Symbol(f"{r['Code']}.{exchange}") for r in rows if r.get("Code")]

    # -- parsing ------------------------------------------------------------

    def _to_frame(self, rows: list[dict[str, Any]]) -> pd.DataFrame:
        if not rows:
            idx = pd.DatetimeIndex([], tz="UTC", name=TIMESTAMP_INDEX)
            return pd.DataFrame({c: pd.Series(dtype="float64") for c in OHLCV_COLUMNS}, index=idx)

        raw = pd.DataFrame(rows)
        idx = pd.DatetimeIndex(pd.to_datetime(raw["date"], utc=True), name=TIMESTAMP_INDEX)

        values = {c: raw[c].to_numpy(dtype="float64") for c in OHLCV_COLUMNS}

        if self._adjust and "adjusted_close" in raw.columns:
            adjusted = raw["adjusted_close"].to_numpy(dtype="float64")
            close = values["close"]
            # Guard against a zero or missing close; fall back to no adjustment.
            # np.divide with `where` skips the bad elements entirely rather than
            # computing them and masking afterwards, which would still warn.
            factor = np.divide(adjusted, close, out=np.ones_like(close), where=close > 0)
            factor = np.where(np.isfinite(factor) & (factor > 0), factor, 1.0)

            for column in ("open", "high", "low"):
                values[column] = values[column] * factor
            values["close"] = adjusted
            # volume intentionally untouched — see the module docstring

        return pd.DataFrame(values, index=idx).sort_index()

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> EODHDProvider:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
