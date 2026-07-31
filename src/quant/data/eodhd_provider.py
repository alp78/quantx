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

**Volume is divided by the same factor**, which is what makes dollar volume
correct. If ``adjusted_close = close * f`` then ``adjusted_volume = volume / f``
gives ``adj_close * adj_volume == close * volume`` exactly — the true historical
dollar traded, independent of what ``f`` contains.

This matters more than it sounds. Leaving volume raw understates dollar volume
by the full split factor: AAPL on 2005-06-01 shows $547M against a true $16.3B,
a 30x error. Bensdorp's $50M liquidity filter then rejects most of the market
and the strategy sits in cash. That is precisely what happened on the first
Test C run.

The trade-off is that ``volume`` alone is no longer a pure share count — it is
over-adjusted by the dividend component of ``f``. Dollar volume is what the
filters use, so this is the right way round.
"""

from __future__ import annotations

import time
from datetime import date, datetime
from typing import Any

import httpx
import numpy as np
import pandas as pd
from loguru import logger
from pydantic import SecretStr

from quant.data.provider import FetchResult
from quant.types import ADJ_FACTOR, OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol, Timeframe

__all__ = ["DEMO_SYMBOLS", "EODHDError", "EODHDProvider"]


class EODHDError(RuntimeError):
    """An HTTP error from EODHD, carrying no URL.

    Exists solely so the token cannot escape. ``httpx.HTTPStatusError`` renders
    the full request URL in its message, and the token is a query parameter, so
    letting one propagate puts the credential wherever the caller writes the
    error — which for the bulk downloader is the log.
    """


_BASE_URL = "https://eodhd.com/api"

#: Backoff for the per-minute rate cap.
_MAX_RETRIES = 6
_RETRY_BASE_DELAY = 2.0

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
        retry_base_delay: float = _RETRY_BASE_DELAY,
        max_retries: int = _MAX_RETRIES,
    ) -> None:
        if not api_token:
            raise ValueError("api_token must not be empty")
        # SecretStr, not str. A plain attribute renders in `vars()`, in a
        # debugger, and in any traceback that happens to print the instance.
        # The value is read only where the query is assembled.
        self._token = SecretStr(api_token)
        self._adjust = adjust
        self._client = client or httpx.Client(timeout=timeout)
        self._retry_base_delay = retry_base_delay
        self._max_retries = max_retries

        if api_token == "demo":
            logger.info("EODHD demo token: only {} resolve", sorted(DEMO_SYMBOLS))

    @property
    def name(self) -> str:
        return "eodhd"

    @property
    def is_demo(self) -> bool:
        return self._token.get_secret_value() == "demo"

    # -- http ---------------------------------------------------------------

    def _get(self, path: str, params: dict[str, str]) -> Any:
        """GET with backoff on 429.

        A 429 is usually the *per-minute* rate cap rather than the daily call
        budget — concurrent workers burst past it easily while the daily total
        is barely touched. Retrying after a pause is the correct response;
        aborting the symbol is not, and costs an hour of re-download.
        """
        query = {**params, "api_token": self._token.get_secret_value(), "fmt": "json"}
        delay = self._retry_base_delay

        for attempt in range(self._max_retries):
            response = self._client.get(f"{_BASE_URL}/{path}", params=query)

            if response.status_code == httpx.codes.UNAUTHORIZED:
                raise PermissionError("EODHD rejected the API token. Check EODHD_API_KEY in .env.")

            if response.status_code == httpx.codes.TOO_MANY_REQUESTS:
                if attempt == self._max_retries - 1:
                    raise RuntimeError(
                        f"EODHD rate limit still hit after {self._max_retries} retries. "
                        f"Reduce concurrency, or check the daily budget at /api/user."
                    )
                retry_after = response.headers.get("Retry-After")
                pause = float(retry_after) if retry_after and retry_after.isdigit() else delay
                logger.debug("429 on {}, sleeping {:.1f}s", path, pause)
                time.sleep(pause)
                delay *= 2
                continue

            if response.is_error:
                # NEVER `raise_for_status()` here. httpx puts the full request
                # URL in the exception message, the token is a query parameter,
                # and `bulk.download_universe` formats that message into
                # `result.failed[symbol]`, which `scripts/build_universe.py`
                # then writes to the log with `logger.warning`. A single 404 on
                # a delisted ticker — certain across 22,816 symbols — would put
                # EODHD_API_KEY in the log file, in journalctl, and in the
                # terminal scrollback.
                raise EODHDError(f"EODHD {response.status_code} on {path}")
            return response.json()

        raise RuntimeError("unreachable")  # pragma: no cover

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

    def fetch_bulk_day(self, day: date, exchange: str = "US") -> dict[Symbol, pd.DataFrame]:
        """Every symbol's bar for one session, in a single call.

        A daily refresh of this universe is 21,570 symbols. Fetched one at a
        time that is 21,570 calls against a 100,000/day budget, and about an
        hour of wall clock — every night, to append one bar each. This endpoint
        returns the whole exchange for one day in one call.

        Parsed through the same :meth:`_to_frame` as ``/eod`` so a bar appended
        here is indistinguishable from one backfilled there. They must agree:
        the adjustment convention is what makes a 200-day average meaningful,
        and two conventions in one file is a discontinuity the strategy would
        read as a price move.
        """
        rows = self._get(f"eod-bulk-last-day/{exchange}", {"date": day.isoformat()})
        if not isinstance(rows, list):
            return {}

        by_symbol: dict[Symbol, list[dict[str, Any]]] = {}
        for row in rows:
            code = row.get("code")
            if not code:
                continue
            # The bulk feed names the exchange in its own column; `/eod` wants
            # it in the symbol. Normalising here keeps the store keyed one way.
            by_symbol.setdefault(Symbol(f"{code}.{exchange}"), []).append(row)
        return {symbol: self._to_frame(rows) for symbol, rows in by_symbol.items()}

    def fetch_corporate_actions(self, day: date, exchange: str = "US") -> set[Symbol]:
        """Symbols with a split or dividend on ``day``.

        The reason a daily append is not enough on its own. ``adjusted_close``
        is computed backwards from the latest price, so a split rewrites *every
        historical bar* at the vendor while the copy on disk keeps the old
        basis. Appending one post-split bar to pre-split history puts a 2:1
        split in the series as a 50% overnight fall — which a trend system
        reads as a real move, stops out on, and never flags, because nothing
        about the file looks wrong.

        Two calls a day to learn which symbols need their history refetched is
        cheap next to that.
        """
        touched: set[Symbol] = set()
        for kind in ("splits", "dividends"):
            rows = self._get(
                f"eod-bulk-last-day/{exchange}", {"type": kind, "date": day.isoformat()}
            )
            if not isinstance(rows, list):
                continue
            touched |= {Symbol(f"{r['code']}.{exchange}") for r in rows if r.get("code")}
        return touched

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
            columns = (*OHLCV_COLUMNS, ADJ_FACTOR)
            return pd.DataFrame({c: pd.Series(dtype="float64") for c in columns}, index=idx)

        raw = pd.DataFrame(rows)
        idx = pd.DatetimeIndex(pd.to_datetime(raw["date"], utc=True), name=TIMESTAMP_INDEX)

        values = {c: raw[c].to_numpy(dtype="float64") for c in OHLCV_COLUMNS}
        values[ADJ_FACTOR] = np.ones(len(raw), dtype="float64")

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
            # Preserves close * volume exactly. See the module docstring.
            values["volume"] = values["volume"] / factor
            # Kept so the raw price is recoverable. Filters written against
            # nominal prices — a $5 minimum, a per-share commission — are about
            # the security as it traded, not as it is adjusted.
            values[ADJ_FACTOR] = factor

        return pd.DataFrame(values, index=idx).sort_index()

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> EODHDProvider:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
