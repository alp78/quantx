"""Aligned multi-symbol bar data.

Cross-sectional strategies rank thousands of symbols each bar, so the natural
layout is one wide frame per OHLCV field — rows are timestamps, columns are
symbols. Ranking is then a single row-wise operation rather than a loop.

**Missing data is meaningful here, not an annoyance.** A NaN means the symbol
was not trading on that bar: not yet listed, or already delisted. Preserving
that is the whole point of survivorship-bias-free backtesting — a universe that
silently forward-fills delisted stocks measures "did not go bankrupt", which is
a guarantee rather than an edge.

**The calendar is the union of every symbol's dates, which is not safe on its
own.** Over 13,886 US tickers a handful carry bars on days the exchange was
shut — MLK Day, Good Friday, Thanksgiving, Christmas. Each such date joins the
union calendar as a bar on which essentially nothing trades, and a strategy then
sees the whole market vanish and reappear. Found by Test C: the raw union of the
Bensdorp universe held 5,207 bars against 5,031 real NYSE sessions, so 176
phantom dates in 20 years. Those are filtered out by ``min_participation``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd
from loguru import logger

from quant.data.quality import bad_price_mask, recycled_ticker_mask
from quant.types import ADJ_FACTOR, OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol

__all__ = ["MIN_PARTICIPATION", "Panel"]

MIN_PARTICIPATION = 0.10
"""Fraction of *listed* symbols that must trade for a date to be a real session.

Measured on 3,000 symbols of the Bensdorp universe, the distribution is sharply
bimodal: 21 dates sat at or below 0.003, and the next value up was 0.928. There
is no continuum between an exchange holiday and a trading day, so any threshold
in that gap gives an identical answer. 0.10 sits two orders of magnitude above
the phantom dates and one below the real ones.
"""


def _is_session(close: pd.DataFrame, min_participation: float) -> np.ndarray:
    """Mask of dates on which enough listed symbols traded to be a real session.

    Participation is measured against the symbols *listed* on that date — those
    between their first and last observed bar — not against every column. In
    2000 the modern universe barely exists, and judging that date against 2019's
    symbol count would discard the first decade of history wholesale.

    Known boundary: a phantom date lying beyond every *other* symbol's last bar
    has exactly one listed symbol and so scores 1.0. Real exchange holidays fall
    mid-history where thousands of symbols are listed, so this does not arise in
    practice — but a single-symbol panel is never filtered, by construction.
    """
    traded = close.notna()
    listed = traded.cummax() & traded[::-1].cummax()[::-1]

    n_traded = traded.to_numpy().sum(axis=1)
    n_listed = listed.to_numpy().sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        ratio = np.where(n_listed > 0, n_traded / n_listed, 0.0)
    return ratio >= min_participation


@dataclass(frozen=True, slots=True)
class Panel:
    """OHLCV for many symbols on a shared calendar."""

    open: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    close: pd.DataFrame
    volume: pd.DataFrame
    adj_factor: pd.DataFrame | None = None
    """``close / adj_factor`` is the price that actually traded. See
    :data:`quant.types.ADJ_FACTOR`. ``None`` means unadjusted data."""

    def __post_init__(self) -> None:
        frames = [self.open, self.high, self.low, self.close, self.volume]
        if self.adj_factor is not None:
            frames.append(self.adj_factor)
        reference = frames[0]
        for frame in frames[1:]:
            if not frame.index.equals(reference.index):
                raise ValueError("all fields must share one index")
            if list(frame.columns) != list(reference.columns):
                raise ValueError("all fields must share one column order")

    # -- construction ------------------------------------------------------

    @classmethod
    def from_bars(
        cls,
        bars: Mapping[Symbol, pd.DataFrame],
        *,
        min_participation: float = MIN_PARTICIPATION,
        scrub: bool = True,
    ) -> Panel:
        """Align per-symbol frames onto the union of their calendars.

        Symbols absent on a given date become NaN rather than being dropped or
        filled — see the module docstring.

        Dates on which fewer than ``min_participation`` of the *listed* symbols
        trade are dropped as exchange holidays leaking in from bad vendor rows.
        Pass ``0.0`` to keep the raw union.

        ``scrub`` blanks bars whose prices cannot be real — zero prints, spikes
        and the non-dominant half of a recycled ticker — via
        :func:`quant.data.quality.bad_price_mask` and
        :func:`quant.data.quality.recycled_ticker_mask`. It
        defaults to on because the failure is silent and severe: a cross-
        sectional ranker preferentially *selects* corrupt bars. Pass ``False``
        to inspect the raw vendor data.
        """
        if not bars:
            raise ValueError("no symbols supplied")

        symbols = sorted(bars)
        wanted = list(OHLCV_COLUMNS)
        # If *any* symbol carries the factor, keep it and default the rest to
        # 1.0. Requiring all of them would let one unadjusted frame silently
        # drop the factor for the whole panel, turning every nominal-price
        # filter back into the adjusted-price bug it exists to prevent.
        if any(ADJ_FACTOR in bars[s].columns for s in symbols):
            wanted.append(ADJ_FACTOR)

        fields: dict[str, pd.DataFrame] = {}
        for field in wanted:
            columns = {}
            for symbol in symbols:
                frame = bars[symbol]
                if field not in frame.columns:
                    if field == ADJ_FACTOR:
                        columns[symbol] = pd.Series(1.0, index=frame.index)
                        continue
                    raise ValueError(f"{symbol}: missing column {field!r}")
                columns[symbol] = frame[field]
            merged = pd.DataFrame(columns)
            merged.index.name = TIMESTAMP_INDEX
            fields[field] = merged.sort_index()

        if scrub:
            # Order matters: remove bad prints first, then look for security
            # joins in what remains. A spike left in place looks like two
            # discontinuities and would split an otherwise sound series.
            bad = bad_price_mask(
                fields["open"], fields["high"], fields["low"], fields["close"]
            )
            bad |= recycled_ticker_mask(
                fields["close"].mask(bad), fields["volume"].mask(bad)
            )
            if bool(bad.to_numpy().any()):
                logger.info(
                    "scrubbed {:,} unusable bars across {:,} symbols",
                    int(bad.to_numpy().sum()),
                    int((bad.to_numpy().sum(axis=0) > 0).sum()),
                )
                for field in wanted:
                    fields[field] = fields[field].mask(bad)

        index = fields["close"].index
        if min_participation > 0:
            index = index[_is_session(fields["close"], min_participation)]

        for field in wanted:
            fields[field] = fields[field].reindex(index)

        return cls(**fields)

    # -- shape -------------------------------------------------------------

    @property
    def symbols(self) -> list[Symbol]:
        return [Symbol(c) for c in self.close.columns]

    @property
    def index(self) -> pd.DatetimeIndex:
        return pd.DatetimeIndex(self.close.index)

    @property
    def n_bars(self) -> int:
        return len(self.close)

    @property
    def n_symbols(self) -> int:
        return len(self.close.columns)

    def __len__(self) -> int:
        return self.n_bars

    def __str__(self) -> str:
        if self.n_bars == 0:
            return "Panel(empty)"
        return (
            f"Panel({self.n_symbols} symbols, {self.n_bars} bars, "
            f"{self.index[0].date()} -> {self.index[-1].date()})"
        )

    # -- derived -----------------------------------------------------------

    @property
    def dollar_volume(self) -> pd.DataFrame:
        """Close times volume. Bensdorp's liquidity filters are built on this.

        Unaffected by adjustment: the provider divides volume by the same factor
        it multiplies price by, so this equals the raw dollars traded.
        """
        return self.close * self.volume

    @property
    def raw_close(self) -> pd.DataFrame:
        """The price that actually printed, before split and dividend adjustment.

        **Any threshold denominated in dollars belongs here, not on ``close``.**
        A $5 minimum tested against adjusted prices excludes AAPL until October
        2007 — 45% of a 2000-2019 backtest — because the stocks that split most
        are exactly the ones a momentum system is trying to hold. Returns,
        ranking and stops all belong on the adjusted ``close``.
        """
        if self.adj_factor is None:
            return self.close
        return self.close / self.adj_factor

    @property
    def tradable(self) -> pd.DataFrame:
        """Boolean mask: the symbol had a usable price on that bar."""
        return self.close.notna() & (self.close > 0)

    def returns(self) -> pd.DataFrame:
        return self.close.pct_change()

    def subset(self, symbols: list[Symbol]) -> Panel:
        keep = [s for s in symbols if s in set(self.close.columns)]
        if not keep:
            raise ValueError("no requested symbol is present in the panel")
        return Panel(
            open=self.open[keep],
            high=self.high[keep],
            low=self.low[keep],
            close=self.close[keep],
            volume=self.volume[keep],
            adj_factor=None if self.adj_factor is None else self.adj_factor[keep],
        )

    def slice(self, start: int, stop: int) -> Panel:
        factor = self.adj_factor
        return Panel(
            open=self.open.iloc[start:stop],
            high=self.high.iloc[start:stop],
            low=self.low.iloc[start:stop],
            close=self.close.iloc[start:stop],
            volume=self.volume.iloc[start:stop],
            adj_factor=None if factor is None else factor.iloc[start:stop],
        )
