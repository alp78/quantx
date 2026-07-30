"""Bensdorp's System 4, ported to crypto.

System 4 is the one that survived: it reproduced its published drawdown to 0.06
points and its per-trade edge to 0.01R, and its 21% drawdown is the only one of
the two inside a 20% tolerance. So it is the logic worth porting.

**What transfers and what does not.** The logic transfers — trend filter,
oversold entry, ATR stop, percentage trailing stop, risk-based sizing. The
*diversification* does not. Crypto runs at roughly 0.8 correlation to BTC, so a
ten-position portfolio here behaves closer to one leveraged BTC position than
the position count suggests, and its drawdowns will arrive all at once.

Three deliberate changes, and no others:

1. **Regime filter reads BTC, not SPY.** Same role: do not open new positions
   while the market the venue is priced against is below its own long average.

2. **The volatility filter is cross-sectional, not absolute.** The book says
   10-40% "puts us in the lower range on that metric". In crypto essentially
   nothing sits under 40% annualised, so the absolute band would gate the system
   off permanently. A quantile preserves the stated intent — hold the calmer
   half of what is available — without a number chosen to make results look
   good, which is what any hand-picked crypto band would be.

3. **Costs are percentage, and lots are fractional.** Both are venue mechanics
   rather than strategy: ``commission_rate`` instead of per-share, and a
   ``lot_size`` the engine can actually fill. Whole-lot sizing on a $50,000 coin
   silently trades nothing at all.

Everything else — RSI(4) ranking, 1.5x ATR(40) stop placed the day after entry,
20% trailing stop, 2% risk, 10% cap — is unchanged from the equity version.

**Read any backtest of this with the universe caveat in front of you.** The
crypto universe is active listings only; see ``scripts/build_crypto_universe.py``.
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

__all__ = ["CryptoTrendLowVolatility"]

#: Binance charges 0.1% a side at the base tier, and this project will never
#: qualify for better. Applied to both legs by the engine.
BINANCE_TAKER_FEE = 0.001

#: Smallest increment the venue fills. BTC is 1e-5, most alts are coarser in
#: quantity but far cheaper per unit, so this is safe across the board.
CRYPTO_LOT_SIZE = 1e-6


@dataclass(slots=True)
class CryptoTrendLowVolatility:
    """System 4's logic on a crypto panel.

    Filter    average daily dollar volume over ``dollar_volume_window`` days
              above ``min_dollar_volume``; historic volatility in the calmest
              ``volatility_quantile`` of the cross-section that day
    Setup     BTC above its 200-day SMA; coin above its own 200-day SMA
    Rank      lowest 4-day RSI — the most oversold
    Stop      1.5 x ATR(40) below the fill, placed the day after entry
    Trailing  20%
    Sizing    2% risk, 10% cap, 10 positions
    """

    max_positions: int = 10
    risk_fraction: float = 0.02
    max_position_fraction: float = 0.10

    #: $10M/day is roughly the bottom of what is tradeable on Binance without
    #: moving the book. It is not comparable to the equity system's $100M: the
    #: venue is smaller, and this is a floor on tradeability rather than a
    #: selection criterion.
    min_dollar_volume: float = 10_000_000.0
    dollar_volume_window: int = 50
    #: Keep the calmest half of eligible coins. See the module docstring on why
    #: this is a quantile rather than the book's absolute 10-40% band.
    volatility_quantile: float = 0.5
    volatility_window: int = 100
    index_sma: int = 200
    trend_sma: int = 200
    rsi_window: int = 4
    atr_window: int = 40
    atr_multiple: float = 1.5
    _trailing: float = 0.20

    _eligible: pd.DataFrame | None = None
    _rank: pd.DataFrame | None = None
    _atr: pd.DataFrame | None = None

    @property
    def name(self) -> str:
        return "Crypto: Trend Low Volatility (System 4 port)"

    @property
    def trailing_stop_pct(self) -> float:
        return self._trailing

    def prepare(self, panel: Panel, benchmark: pd.Series | None) -> None:
        liquidity = panel.dollar_volume.rolling(
            self.dollar_volume_window, min_periods=self.dollar_volume_window
        ).mean()
        liquid = liquidity > self.min_dollar_volume

        volatility = historic_volatility(panel.close, self.volatility_window)
        # The threshold is computed per bar from the coins that are liquid *on
        # that bar*, so it cannot see the future and cannot be dragged by
        # illiquid noise. quantile() skips NaN, so pre-listing bars are ignored.
        cutoff = volatility.where(liquid).quantile(self.volatility_quantile, axis=1)
        calm = volatility.le(cutoff, axis=0)

        regime = index_above_sma(benchmark, panel, self.index_sma)
        setup = panel.close > sma(panel.close, self.trend_sma)

        self._eligible = (liquid & calm & setup & panel.tradable).mul(regime, axis=0)
        self._rank = rsi_frame(panel.close, self.rsi_window)
        self._atr = atr_frame(panel, self.atr_window)

    def ranked_candidates(self, i: int) -> list[Symbol]:
        if self._eligible is None or self._rank is None:
            raise RuntimeError("prepare() must be called before ranked_candidates()")

        eligible = self._eligible.iloc[i]
        if not bool(eligible.any()):
            return []
        scores = self._rank.iloc[i].where(eligible).dropna()
        if scores.empty:
            return []
        return [Symbol(s) for s in scores.sort_values(ascending=True).index]

    def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
        if self._atr is None:
            raise RuntimeError("prepare() must be called first")
        atr = self._atr.to_numpy()[i, self._atr.columns.get_loc(symbol)]
        if not np.isfinite(atr) or atr <= 0:
            return float("nan")
        return fill_price - self.atr_multiple * float(atr)
