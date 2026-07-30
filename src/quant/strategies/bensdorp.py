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

from quant.research.panel import Panel
from quant.strategies.indicators import (
    atr_frame,
    historic_volatility,
    index_above_sma,
    rsi_frame,
    sma,
)
from quant.types import Symbol

# Re-exported: these lived here before the crypto port needed them too.
__all__ = [
    "LongTrendHighMomentum",
    "LongTrendLowVolatility",
    "atr_frame",
    "historic_volatility",
    "rsi_frame",
]


@dataclass(slots=True)
class _TrendSystemBase:
    """Shared machinery. Both systems differ only in filters, setup and ranking."""

    max_positions: int = 10
    risk_fraction: float = 0.02
    max_position_fraction: float = 0.10

    _eligible: pd.DataFrame | None = None
    _rank: pd.DataFrame | None = None
    _atr: pd.DataFrame | None = None
    _symbols: list[Symbol] | None = None

    @property
    def trailing_stop_pct(self) -> float:  # overridden
        return 0.0

    def ranked_candidates(self, i: int) -> list[Symbol]:
        if self._eligible is None or self._rank is None or self._symbols is None:
            raise RuntimeError("prepare() must be called before ranked_candidates()")

        eligible = self._eligible.iloc[i]
        if not bool(eligible.any()):
            return []

        scores = self._rank.iloc[i].where(eligible)
        scores = scores.dropna()
        if scores.empty:
            return []
        return [Symbol(s) for s in scores.sort_values(ascending=self._rank_ascending).index]

    @property
    def _rank_ascending(self) -> bool:
        return False


@dataclass(slots=True)
class LongTrendHighMomentum(_TrendSystemBase):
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

        self._eligible = (
            (liquidity > self.min_dollar_volume)
            # The $5 floor is about the price on the screen that day. Tested
            # against adjusted prices it excludes AAPL until October 2007.
            & (panel.raw_close >= self.min_price)
            & setup
            & panel.tradable
        ).mul(regime, axis=0)

        self._rank = panel.close / panel.close.shift(self.roc_window) - 1.0
        self._atr = atr_frame(panel, self.atr_window)
        self._symbols = panel.symbols

    def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
        if self._atr is None:
            raise RuntimeError("prepare() must be called first")
        atr = self._atr.to_numpy()[i, self._atr.columns.get_loc(symbol)]
        if not np.isfinite(atr) or atr <= 0:
            return float("nan")
        return fill_price - self.atr_multiple * float(atr)


@dataclass(slots=True)
class LongTrendLowVolatility(_TrendSystemBase):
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

        self._eligible = (
            (liquidity > self.min_dollar_volume)
            & (volatility >= self.min_volatility)
            & (volatility <= self.max_volatility)
            & setup
            & panel.tradable
        ).mul(regime, axis=0)

        self._rank = rsi_frame(panel.close, self.rsi_window)
        self._atr = atr_frame(panel, self.atr_window)
        self._symbols = panel.symbols

    def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
        if self._atr is None:
            raise RuntimeError("prepare() must be called first")
        atr = self._atr.to_numpy()[i, self._atr.columns.get_loc(symbol)]
        if not np.isfinite(atr) or atr <= 0:
            return float("nan")
        return fill_price - self.atr_multiple * float(atr)
