"""Bensdorp's long trend systems, implemented to the published specification.

Systems 1 and 4 specifically, and in that order, because Switzerland makes
holding period a tax decision: both hold for months, which is what Circular 36's
safe harbour wants. His short mean-reversion systems hold 2-6 days and are a
deliberate later choice.

Published targets, which Test C checks against:

======================  ==========  ==========
                        System 1    System 4
======================  ==========  ==========
CAGR                    22.52%      13.3%
max drawdown            42%         21.1%
win rate                45%         29.6%
win/loss ratio          3.24        6.4
average hold            213 days    --
======================  ==========  ==========

Both are asymmetric: they lose often and small, win rarely and large. System 4's
29.6% win rate is the point, not a flaw - it pairs with a 6.4:1 payoff.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from quantx.research.panel import Panel
from quantx.strategies.indicators import (
    atr_frame,
    historic_volatility,
    index_above_sma,
    rsi_frame,
    sma,
)
from quantx.types import Symbol

# Re-exported: these lived here before the crypto port needed them too.
__all__ = [
    "LongTrendHighMomentum",
    "LongTrendLowVolatility",
    "TrendSystemBase",
    "atr_frame",
    "historic_volatility",
    "rsi_frame",
]


@dataclass(slots=True)
class TrendSystemBase:
    """Shared machinery. Both systems differ only in filters, setup and ranking.

    **Indicators are cached as numpy, not pandas.** ``ranked_candidates`` is
    called once per bar — 6,294 times over a 25-year backtest — and profiling
    put 65% of the whole run inside it, almost all of that in pandas' per-row
    indexing machinery rather than in any arithmetic. Frames are built with
    pandas because that is where the rolling windows live, then converted once
    here. The event loop touches arrays only.
    """

    max_positions: int = 10
    risk_fraction: float = 0.02
    max_position_fraction: float = 0.10

    _eligible: np.ndarray | None = None
    _rank: np.ndarray | None = None
    _atr: np.ndarray | None = None
    _symbols: list[Symbol] | None = None
    _column: dict[Symbol, int] | None = None

    @property
    def trailing_stop_pct(self) -> float:  # overridden
        return 0.0

    def _cache(
        self, panel: Panel, eligible: pd.DataFrame, rank: pd.DataFrame, atr: pd.DataFrame
    ) -> None:
        """Freeze the prepared frames into arrays for the event loop."""
        # Via float, not ``astype(bool)``: a NaN cast to bool is True, which
        # would make every missing bar eligible. ``NaN > 0`` is False.
        self._eligible = eligible.to_numpy(dtype=np.float64) > 0.0
        self._rank = rank.to_numpy(dtype=np.float64)
        self._atr = atr.to_numpy(dtype=np.float64)
        self._symbols = panel.symbols
        self._column = {symbol: k for k, symbol in enumerate(self._symbols)}

    def ranked_candidates(self, i: int) -> list[Symbol]:
        if self._eligible is None or self._rank is None or self._symbols is None:
            raise RuntimeError("prepare() must be called before ranked_candidates()")

        eligible = self._eligible[i]
        if not eligible.any():
            return []

        scores = self._rank[i]
        usable = np.flatnonzero(eligible & np.isfinite(scores))
        if usable.size == 0:
            return []

        # Stable, so ties break by column order and two runs over the same panel
        # rank identically. pandas' default sort is not stable, which left tie
        # order unspecified — reproducible beats faithful-to-an-accident here.
        key = scores[usable] if self._rank_ascending else -scores[usable]
        return [self._symbols[k] for k in usable[np.argsort(key, kind="stable")]]

    def _atr_stop(self, symbol: Symbol, i: int, fill_price: float, multiple: float) -> float:
        if self._atr is None or self._column is None:
            raise RuntimeError("prepare() must be called first")
        atr = self._atr[i, self._column[symbol]]
        if not np.isfinite(atr) or atr <= 0:
            return float("nan")
        return fill_price - multiple * float(atr)

    @property
    def _rank_ascending(self) -> bool:
        return False


@dataclass(slots=True)
class LongTrendHighMomentum(TrendSystemBase):
    """System 1.

    Filter    average daily dollar volume > $50M over 20 days, minimum price $5
    Setup     SPY close above its 100-day SMA; stock 25-day SMA above 50-day SMA
    Rank      highest rate of change over 200 days
    Stop      5 x ATR(20) below the fill
    Trailing  25%
    Sizing    2% risk, 10% cap, 10 positions
    """

    min_dollar_volume: float = 50_000_000.0
    dollar_volume_window: int = 20
    min_price: float = 5.0
    index_sma: int = 100
    fast_sma: int = 25
    slow_sma: int = 50
    roc_window: int = 200
    atr_window: int = 20
    atr_multiple: float = 5.0
    _trailing: float = 0.25

    @property
    def name(self) -> str:
        return "System 1: Long Trend High Momentum"

    @property
    def trailing_stop_pct(self) -> float:
        return self._trailing

    def prepare(self, panel: Panel, benchmark: pd.Series | None) -> None:
        liquidity = panel.dollar_volume.rolling(
            self.dollar_volume_window, min_periods=self.dollar_volume_window
        ).mean()

        regime = index_above_sma(benchmark, panel, self.index_sma)
        setup = sma(panel.close, self.fast_sma) > sma(panel.close, self.slow_sma)

        eligible = (
            (liquidity > self.min_dollar_volume)
            # The $5 floor is about the price on the screen that day. Tested
            # against adjusted prices it excludes AAPL until October 2007.
            & (panel.raw_close >= self.min_price)
            & setup
            & panel.tradable
        ).mul(regime, axis=0)

        self._cache(
            panel,
            eligible,
            panel.close / panel.close.shift(self.roc_window) - 1.0,
            atr_frame(panel, self.atr_window),
        )

    def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
        return self._atr_stop(symbol, i, fill_price, self.atr_multiple)


@dataclass(slots=True)
class LongTrendLowVolatility(TrendSystemBase):
    """System 4.

    Filter    average daily dollar volume > $100M over 50 days,
              historic volatility between 10% and 40%
    Setup     SPY close above its 200-day SMA; stock close above its 200-day SMA
    Rank      **lowest** 4-day RSI - the most oversold
    Stop      1.5 x ATR(40) below the fill
    Trailing  20%
    Sizing    2% risk, 10% cap
    """

    min_dollar_volume: float = 100_000_000.0
    dollar_volume_window: int = 50
    min_volatility: float = 10.0
    max_volatility: float = 40.0
    index_sma: int = 200
    trend_sma: int = 200
    rsi_window: int = 4
    atr_window: int = 40
    atr_multiple: float = 1.5
    _trailing: float = 0.20

    @property
    def name(self) -> str:
        return "System 4: Long Trend Low Volatility"

    @property
    def trailing_stop_pct(self) -> float:
        return self._trailing

    @property
    def _rank_ascending(self) -> bool:
        return True  # lowest RSI first

    def prepare(self, panel: Panel, benchmark: pd.Series | None) -> None:
        liquidity = panel.dollar_volume.rolling(
            self.dollar_volume_window, min_periods=self.dollar_volume_window
        ).mean()
        volatility = historic_volatility(panel.close)

        regime = index_above_sma(benchmark, panel, self.index_sma)
        setup = panel.close > sma(panel.close, self.trend_sma)

        eligible = (
            (liquidity > self.min_dollar_volume)
            & (volatility >= self.min_volatility)
            & (volatility <= self.max_volatility)
            & setup
            & panel.tradable
        ).mul(regime, axis=0)

        self._cache(
            panel,
            eligible,
            rsi_frame(panel.close, self.rsi_window),
            atr_frame(panel, self.atr_window),
        )

    def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
        return self._atr_stop(symbol, i, fill_price, self.atr_multiple)
