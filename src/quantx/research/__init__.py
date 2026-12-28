"""Backtest engine, metrics, synthetic data and the walk-forward harness."""

from quantx.research.currency import DualCurrencyEquity, convert_equity, to_home_currency
from quantx.research.engine import BacktestResult, Trade, run_backtest
from quantx.research.metrics import (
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
from quantx.research.panel import Panel
from quantx.research.portfolio import PortfolioResult, PortfolioTrade, run_portfolio
from quantx.research.selection import (
    ParamScore,
    deflated_sharpe,
    expand_grid,
    expected_max_sharpe,
    select_best,
    select_plateau,
)
from quantx.research.synthetic import mean_reverting_bars, ou_process, random_walk_bars
from quantx.research.trials import Trial, TrialCensus, census
from quantx.research.walkforward import Fold, WalkForwardResult, make_folds, walk_forward

__all__ = [
    "CRYPTO_PERIODS",
    "EQUITY_PERIODS",
    "BacktestResult",
    "DualCurrencyEquity",
    "Fold",
    "Panel",
    "ParamScore",
    "PerformanceSummary",
    "PortfolioResult",
    "PortfolioTrade",
    "Trade",
    "Trial",
    "TrialCensus",
    "WalkForwardResult",
    "cagr",
    "census",
    "convert_equity",
    "deflated_sharpe",
    "expand_grid",
    "expected_max_sharpe",
    "make_folds",
    "max_drawdown",
    "max_drawdown_duration",
    "mean_reverting_bars",
    "ou_process",
    "random_walk_bars",
    "run_backtest",
    "run_portfolio",
    "select_best",
    "select_plateau",
    "sharpe",
    "summarise",
    "to_home_currency",
    "walk_forward",
    "win_loss_ratio",
    "win_rate",
]
