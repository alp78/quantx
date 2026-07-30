"""Trading strategies.

Standing rule 1: everything here is a **pure function** — ``(bars, params) ->
target weight`` — with no I/O and full type annotations, checked strictly by
pyright. That is what lets identical code run in backtest and live, which is the
only basis for trusting that what you tested is what you are running.
"""

from quant.strategies.bensdorp import LongTrendHighMomentum, LongTrendLowVolatility
from quant.strategies.signals import (
    always_long,
    perfect_foresight,
    sma_crossover,
    zscore_reversion,
)

__all__ = [
    "LongTrendHighMomentum",
    "LongTrendLowVolatility",
    "always_long",
    "perfect_foresight",
    "sma_crossover",
    "zscore_reversion",
]
