"""Trade-accounting invariants.

The equity curve and the trade log are computed by two different code paths —
the loop moves cash and units, the tracker books round trips. They can disagree
silently: the curve stays correct while the log is wrong, so returns look fine
and only win rate and win/loss ratio are corrupted.

Those two are Test C gate metrics (Bensdorp: 45% win rate, 3.24 W/L), so the
disagreement has to be caught here rather than noticed later.

**The invariant: when a position ends flat, trade P&Ls must sum to the change
in equity.**
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantx.research.engine import run_backtest
from quantx.research.metrics import summarise
from quantx.research.synthetic import mean_reverting_bars, random_walk_bars
from quantx.strategies.signals import sma_crossover, zscore_reversion


def _weights(bars: pd.DataFrame, spec: list[tuple[int, int, float]]) -> pd.Series:
    w = pd.Series(0.0, index=bars.index, name="target_weight")
    for start, stop, value in spec:
        w.iloc[start:stop] = value
    return w


def _check_reconciles(result, tolerance: float = 1e-6) -> None:
    booked = sum(t.pnl for t in result.trades)
    actual = result.final_equity - result.initial_equity
    assert booked == pytest.approx(actual, abs=tolerance), (
        f"trade log says {booked:+.4f} but equity moved {actual:+.4f} "
        f"(difference {abs(booked - actual):.4f}) across {result.n_trades} trades"
    )


# -- the flip: what the naive tracker got wrong -----------------------------


def test_flip_closes_one_trade_and_opens_another():
    """long -> short without passing through flat must book TWO trades."""
    bars = random_walk_bars(12, seed=0, drift=0.0)
    w = _weights(bars, [(2, 5, 1.0), (5, 8, -1.0)])

    result = run_backtest(bars, w, commission_rate=0.0, slippage_rate=0.0)

    assert result.n_trades == 2, "a flip was booked as one continuing trade"
    assert result.trades[0].quantity > 0, "first leg should be long"
    assert result.trades[1].quantity < 0, "second leg should be short"
    _check_reconciles(result)


def test_flip_does_not_book_a_loss_as_a_win():
    """The concrete regression: account lost money, log claimed a win."""
    bars = random_walk_bars(12, seed=0, drift=0.0)
    w = _weights(bars, [(2, 5, 1.0), (5, 8, -1.0)])

    result = run_backtest(bars, w, commission_rate=0.0, slippage_rate=0.0)

    lost_money = result.final_equity < result.initial_equity
    log_says_profit = sum(t.pnl for t in result.trades) > 0
    assert not (lost_money and log_says_profit), "equity fell but the trade log reports a profit"


def test_multiple_flips_reconcile():
    bars = random_walk_bars(30, seed=3, drift=0.0)
    w = _weights(bars, [(2, 7, 1.0), (7, 12, -1.0), (12, 17, 1.0), (17, 22, -1.0)])

    result = run_backtest(bars, w, commission_rate=0.0005, slippage_rate=0.0002)
    assert result.n_trades == 4
    _check_reconciles(result)


# -- scaling in and out -----------------------------------------------------


def test_scaling_in_blends_the_entry_price():
    bars = random_walk_bars(15, seed=1, drift=0.0)
    w = _weights(bars, [(2, 5, 0.4), (5, 9, 0.9)])

    result = run_backtest(bars, w, commission_rate=0.0, slippage_rate=0.0)
    assert result.n_trades == 1
    entry = result.trades[0].entry_price
    first, second = float(bars["open"].iloc[3]), float(bars["open"].iloc[6])
    assert min(first, second) <= entry <= max(first, second), "entry not blended"
    _check_reconciles(result)


def test_scaling_out_realises_the_closed_portion():
    """Reducing a position must realise P&L on the units sold, not defer it."""
    bars = random_walk_bars(15, seed=2, drift=0.0)
    w = _weights(bars, [(2, 6, 1.0), (6, 10, 0.3)])

    result = run_backtest(bars, w, commission_rate=0.0, slippage_rate=0.0)
    _check_reconciles(result)


# -- the general invariant, across real strategies --------------------------


@pytest.mark.parametrize("seed", range(8))
def test_reconciles_for_mean_reversion(seed: int):
    """zscore_reversion flips +1 <-> -1 constantly, so this is the stress case."""
    bars = mean_reverting_bars(400, seed=seed, half_life=10.0, amplitude=0.05)
    w = zscore_reversion(bars, lookback=20, entry_z=1.0)

    result = run_backtest(bars, w, commission_rate=0.0005, slippage_rate=0.0002)
    if abs(result.weight.iloc[-1]) < 1e-9:  # only when it ends flat
        _check_reconciles(result, tolerance=1e-4)


@pytest.mark.parametrize("seed", range(8))
def test_reconciles_for_trend_following(seed: int):
    bars = random_walk_bars(400, seed=seed, drift=0.0)
    w = sma_crossover(bars, fast=10, slow=30)

    result = run_backtest(bars, w, commission_rate=0.0005, slippage_rate=0.0002)
    if abs(result.weight.iloc[-1]) < 1e-9:
        _check_reconciles(result, tolerance=1e-4)


def test_win_rate_is_believable_after_the_fix():
    """A flip-heavy strategy must not report an implausible win rate.

    The old tracker booked reversals as single winning trades, which inflated
    win rate toward 100% while the equity curve told a different story.
    """
    rates = []
    for seed in range(10):
        bars = mean_reverting_bars(400, seed=seed, half_life=10.0, amplitude=0.05)
        w = zscore_reversion(bars, lookback=20, entry_z=1.0)
        result = run_backtest(bars, w, commission_rate=0.001, slippage_rate=0.0005)
        if result.n_trades >= 5:
            rates.append(summarise(result).win_rate)

    assert rates, "no strategy produced enough trades to judge"
    assert all(0.0 <= r <= 1.0 for r in rates)
    assert np.mean(rates) < 0.95, f"implausible mean win rate {np.mean(rates):.1%}"


def test_costs_are_attributed_to_trades():
    bars = random_walk_bars(20, seed=5, drift=0.0)
    w = _weights(bars, [(2, 8, 1.0)])

    result = run_backtest(bars, w, commission_rate=0.001, slippage_rate=0.0005)
    assert result.n_trades == 1
    assert result.trades[0].costs > 0
    assert result.trades[0].costs == pytest.approx(result.total_costs, rel=1e-9)
