"""Backtest engine, metrics, synthetic data and the walk-forward harness."""

from quant.research.currency import DualCurrencyEquity, convert_equity, to_home_currency
from quant.research.engine import BacktestResult, Trade, run_backtest
from quant.research.metrics import (
    CRYPTO_PERIODS,
    EQUITY_PERIODS,
    PerformanceSummary,
    cagr,
    max_drawdown,
    max_drawdown_duration,
    sharpe,
    summarise,
    win_loss_ratio,
    win_rate,
)
from quant.research.synthetic import mean_reverting_bars, ou_process, random_walk_bars

__all__ = [
    "CRYPTO_PERIODS",
    "EQUITY_PERIODS",
    "BacktestResult",
    "DualCurrencyEquity",
    "PerformanceSummary",
    "Trade",
    "cagr",
    "convert_equity",
    "max_drawdown",
    "max_drawdown_duration",
    "mean_reverting_bars",
    "ou_process",
    "random_walk_bars",
    "run_backtest",
    "sharpe",
    "summarise",
    "to_home_currency",
    "win_loss_ratio",
    "win_rate",
]
