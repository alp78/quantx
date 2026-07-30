"""Aligned multi-symbol bar data.

Cross-sectional strategies rank thousands of symbols each bar, so the natural
layout is one wide frame per OHLCV field — rows are timestamps, columns are
symbols. Ranking is then a single row-wise operation rather than a loop.

**Missing data is meaningful here, not an annoyance.** A NaN means the symbol
was not trading on that bar: not yet listed, or already delisted. Preserving
that is the whole point of survivorship-bias-free backtesting — a universe that
silently forward-fills delisted stocks measures "did not go bankrupt", which is
a guarantee rather than an edge.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import pandas as pd

from quant.types import OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol

__all__ = ["Panel"]


@dataclass(frozen=True, slots=True)
class Panel:
    """OHLCV for many symbols on a shared calendar."""

    open: pd.DataFrame
    high: pd.DataFrame
    low: pd.DataFrame
    close: pd.DataFrame
    volume: pd.DataFrame

    def __post_init__(self) -> None:
        frames = [self.open, self.high, self.low, self.close, self.volume]
        reference = frames[0]
        for frame in frames[1:]:
            if not frame.index.equals(reference.index):
                raise ValueError("all fields must share one index")
            if list(frame.columns) != list(reference.columns):
                raise ValueError("all fields must share one column order")

    # -- construction ------------------------------------------------------

    @classmethod
    def from_bars(cls, bars: Mapping[Symbol, pd.DataFrame]) -> Panel:
        """Align per-symbol frames onto the union of their calendars.

        Symbols absent on a given date become NaN rather than being dropped or
        filled — see the module docstring.
        """
        if not bars:
            raise ValueError("no symbols supplied")

        symbols = sorted(bars)
        fields: dict[str, pd.DataFrame] = {}
        for field in OHLCV_COLUMNS:
            columns = {}
            for symbol in symbols:
                frame = bars[symbol]
                if field not in frame.columns:
                    raise ValueError(f"{symbol}: missing column {field!r}")
                columns[symbol] = frame[field]
            merged = pd.DataFrame(columns)
            merged.index.name = TIMESTAMP_INDEX
            fields[field] = merged.sort_index()

        index = fields["close"].index
        for field in OHLCV_COLUMNS:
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
        """Close times volume. Bensdorp's liquidity filters are built on this."""
        return self.close * self.volume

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
        )

    def slice(self, start: int, stop: int) -> Panel:
        return Panel(
            open=self.open.iloc[start:stop],
            high=self.high.iloc[start:stop],
            low=self.low.iloc[start:stop],
            close=self.close.iloc[start:stop],
            volume=self.volume.iloc[start:stop],
        )
