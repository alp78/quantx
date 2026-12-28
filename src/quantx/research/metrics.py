"""Performance metrics.

Written here rather than taken from ``quantstats`` because these are the
numbers the project gates on, and a gate you cannot unit-test is not a gate.
``quantstats`` is still the right tool for exploratory tearsheets.

Note ``periods_per_year``: **365 for crypto** (24/7) and **252 for equities**.
Getting it wrong rescales Sharpe and CAGR by ~20% and is a common silent error.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from quantx.research.engine import BacktestResult, Trade
from quantx.research.tax import assess_safe_harbour

__all__ = [
    "CRYPTO_PERIODS",
    "EQUITY_PERIODS",
    "PerformanceSummary",
    "cagr",
    "max_drawdown",
    "max_drawdown_duration",
    "sharpe",
    "summarise",
    "win_loss_ratio",
    "win_rate",
]

CRYPTO_PERIODS = 365
EQUITY_PERIODS = 252

#: Equities are the default because they are what this project trades. It used
#: to be 365, which silently inflated Sharpe by sqrt(365/252) ~ 1.20 and
#: overstated CAGR by treating 252 trading days as 0.69 of a year. Every
#: production script passed the override explicitly, so the bug was latent --
#: but a new script that forgot would have produced wrong numbers that looked
#: entirely reasonable.

#: Standard deviations below this are treated as zero variation.
#: An exact ``sd == 0`` check is not enough: a constant return series gives
#: ~1e-18 rather than 0 in floating point, which turns Sharpe into ~1e17. Any
#: real return series has a standard deviation many orders of magnitude above
#: this, so the floor only ever catches degenerate input.
_MIN_RETURN_STD = 1e-12


def cagr(equity: pd.Series, periods_per_year: int = EQUITY_PERIODS) -> float:
    """Compound annual growth rate."""
    if len(equity) < 2:
        return 0.0
    start, end = float(equity.iloc[0]), float(equity.iloc[-1])
    if start <= 0 or end <= 0:
        return -1.0
    years = (len(equity) - 1) / periods_per_year
    if years <= 0:
        return 0.0
    return (end / start) ** (1.0 / years) - 1.0


def max_drawdown(equity: pd.Series) -> float:
    """Largest peak-to-trough decline, as a negative fraction."""
    if len(equity) == 0:
        return 0.0
    values = equity.to_numpy(dtype=np.float64)
    peaks = np.maximum.accumulate(values)
    with np.errstate(divide="ignore", invalid="ignore"):
        drawdowns = np.where(peaks > 0, (values - peaks) / peaks, 0.0)
    return float(np.min(drawdowns))


def max_drawdown_duration(equity: pd.Series) -> int:
    """Longest run of bars spent below a prior peak.

    Bensdorp's point: this is often harder to live through than the depth. An
    11-month drawdown at 11% ends more systems than a 40% one that recovers in
    six weeks.
    """
    if len(equity) == 0:
        return 0
    values = equity.to_numpy(dtype=np.float64)
    peaks = np.maximum.accumulate(values)
    underwater = values < peaks

    longest = 0
    current = 0
    for flag in underwater:
        current = current + 1 if flag else 0
        longest = max(longest, current)
    return longest


def sharpe(
    returns: pd.Series,
    periods_per_year: int = EQUITY_PERIODS,
    risk_free_rate: float = 0.0,
) -> float:
    """Annualised Sharpe ratio. Zero when there is no variation."""
    if len(returns) < 2:
        return 0.0
    excess = returns.to_numpy(dtype=np.float64) - risk_free_rate / periods_per_year
    sd = float(np.std(excess, ddof=1))
    if not np.isfinite(sd) or sd < _MIN_RETURN_STD:
        return 0.0
    return float(np.mean(excess)) / sd * np.sqrt(periods_per_year)


def win_rate(trades: list[Trade]) -> float:
    if not trades:
        return 0.0
    return sum(1 for t in trades if t.is_win) / len(trades)


def win_loss_ratio(trades: list[Trade]) -> float:
    """Mean win divided by mean loss.

    The asymmetry that matters: a system winning 45% of the time with a ratio
    above 2 beats one winning 70% at 1:1. ``inf`` when there are no losses.
    """
    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [-t.pnl for t in trades if t.pnl < 0]
    if not wins:
        return 0.0
    if not losses:
        return float("inf")
    return (sum(wins) / len(wins)) / (sum(losses) / len(losses))


@dataclass(frozen=True, slots=True)
class PerformanceSummary:
    total_return: float
    cagr: float
    max_drawdown: float
    max_drawdown_duration: int
    sharpe: float
    mar: float
    win_rate: float
    win_loss_ratio: float
    n_trades: int
    total_costs: float
    final_equity: float

    turnover: float
    """Worst calendar year's transaction volume, as a multiple of opening value.

    A tax constraint, not a performance one — see :mod:`quantx.research.tax`. It
    lives in the same object as the return metrics precisely because the two
    have to be read together: a parameter set that wins on CAGR while pushing
    turnover past 5x is worse after tax, and no return metric can show that.
    """

    held_to_term: float
    """Fraction of closed positions held at least six months."""

    def __str__(self) -> str:
        return "\n".join(
            [
                f"  total return   {self.total_return:>10.2%}",
                f"  CAGR           {self.cagr:>10.2%}",
                f"  max drawdown   {self.max_drawdown:>10.2%}",
                f"  DD duration    {self.max_drawdown_duration:>10d} bars",
                f"  Sharpe         {self.sharpe:>10.2f}",
                f"  MAR            {self.mar:>10.2f}",
                f"  win rate       {self.win_rate:>10.2%}",
                f"  win/loss       {self.win_loss_ratio:>10.2f}",
                f"  trades         {self.n_trades:>10d}",
                f"  costs paid     {self.total_costs:>10,.2f}",
                f"  final equity   {self.final_equity:>10,.2f}",
                f"  turnover       {self.turnover:>10.2f}x worst year",
                f"  held 6m+       {self.held_to_term:>10.1%} of exits",
            ]
        )


def summarise(result: BacktestResult, periods_per_year: int = EQUITY_PERIODS) -> PerformanceSummary:
    """Every gate metric in one object."""
    growth = cagr(result.equity, periods_per_year)
    drawdown = max_drawdown(result.equity)
    # MAR is CAGR over max drawdown — return per unit of the worst pain.
    mar = growth / abs(drawdown) if drawdown < 0 else 0.0
    harbour = assess_safe_harbour(result.trades, result.equity)

    return PerformanceSummary(
        total_return=result.total_return,
        cagr=growth,
        max_drawdown=drawdown,
        max_drawdown_duration=max_drawdown_duration(result.equity),
        sharpe=sharpe(result.returns, periods_per_year),
        mar=mar,
        win_rate=win_rate(result.trades),
        win_loss_ratio=win_loss_ratio(result.trades),
        n_trades=result.n_trades,
        total_costs=result.total_costs,
        final_equity=result.final_equity,
        turnover=harbour.worst_turnover,
        held_to_term=harbour.held_to_term,
    )
