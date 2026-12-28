"""TEST A — THE NULL TEST. The week 3-4 gate.

    Run the full pipeline on data that provably contains no edge.
    It must lose money at approximately the modelled cost rate.

A profit on a driftless random walk means look-ahead, leakage, or a sign error.
This catches most of the ways a backtest lies, costs nothing, and almost nobody
writes it. It runs in CI on every commit.

Structure:

1. **Zero costs** — mean return across many seeds must not be significantly
   positive. A single seed proves nothing; a one-sample t-test across seeds does.
2. **With costs** — must lose, and the loss must be approximately the costs paid.
3. **Teeth** — a deliberately cheating strategy must be rejected. A test that
   cannot fail is not a test, so we prove this one can.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantx.research.engine import run_backtest
from quantx.research.synthetic import random_walk_bars
from quantx.strategies.signals import perfect_foresight, sma_crossover

N_SEEDS = 60
N_BARS = 750

#: A t-statistic this large across N_SEEDS would be a ~1-in-1000 fluke.
#: Anything beyond it is far more likely to be a bug than luck.
T_THRESHOLD = 3.3


def _t_statistic(values: list[float]) -> float:
    """One-sample t against zero."""
    arr = np.asarray(values, dtype=np.float64)
    sd = float(np.std(arr, ddof=1))
    if sd == 0.0:
        return 0.0
    return float(np.mean(arr)) / (sd / np.sqrt(len(arr)))


def _run(seed: int, *, commission: float, slippage: float):
    bars = random_walk_bars(N_BARS, seed=seed, drift=0.0)
    weight = sma_crossover(bars, fast=10, slow=30)
    return run_backtest(bars, weight, commission_rate=commission, slippage_rate=slippage)


# -- 1. no costs: no edge --------------------------------------------------


def test_null_frictionless_has_no_edge():
    """With costs removed, mean return across seeds must not be positive.

    This is the assertion that catches look-ahead. A harness that peeks — even
    by a single bar — turns a random walk into a money printer, and it shows up
    here as a large positive t-statistic.
    """
    returns = [_run(seed, commission=0.0, slippage=0.0).total_return for seed in range(N_SEEDS)]
    t = _t_statistic(returns)

    assert t < T_THRESHOLD, (
        f"strategy is significantly profitable on a driftless random walk "
        f"(mean {np.mean(returns):+.4%}, t={t:.2f}). "
        f"This is look-ahead, leakage, or a sign error — not an edge."
    )


def test_null_frictionless_is_not_systematically_negative():
    """The mirror. A large negative t with zero costs means a sign error."""
    returns = [_run(seed, commission=0.0, slippage=0.0).total_return for seed in range(N_SEEDS)]
    t = _t_statistic(returns)
    assert t > -T_THRESHOLD, (
        f"strategy loses significantly with zero costs (t={t:.2f}); "
        f"suggests an inverted signal or a phantom cost"
    )


# -- 2. with costs: loses at the cost rate ---------------------------------


def test_null_with_costs_loses():
    """Realistic costs on no edge must produce a loss, on average."""
    returns = [
        _run(seed, commission=0.001, slippage=0.0005).total_return for seed in range(N_SEEDS)
    ]
    mean = float(np.mean(returns))
    assert mean < 0, f"no-edge strategy was profitable after costs (mean {mean:+.4%})"


def test_null_loss_is_explained_by_costs():
    """The gap between a free run and a costed run must *be* the costs.

    Comparing one seed's absolute P&L against its costs would not work: on a
    driftless random walk over 750 bars the terminal price alone has a standard
    deviation of roughly 27%, so a single path swinging tens of percent is
    ordinary noise, not leakage.

    The paired comparison removes that entirely. Same seed means the same price
    path and the same signals, so the only difference between the two runs is
    the costs — any residual is an accounting bug.
    """
    for seed in range(12):
        free = _run(seed, commission=0.0, slippage=0.0)
        paid = _run(seed, commission=0.001, slippage=0.0005)

        assert paid.total_costs > 0, "strategy traded but paid no costs"
        assert free.total_costs == 0.0, "frictionless run was charged costs"

        drag = free.total_return - paid.total_return
        expected = paid.total_costs / paid.initial_equity

        assert drag > 0, f"seed {seed}: costs did not reduce the return"
        # Not exact: costs lower equity, which lowers later position sizes and
        # therefore later costs. A factor of two bounds that feedback loop while
        # still catching order-of-magnitude divergence.
        assert 0.4 * expected < drag < 2.5 * expected, (
            f"seed {seed}: return drag {drag:.4%} is not explained by "
            f"costs of {expected:.4%} — unexplained leakage in the engine"
        )


def test_null_more_trading_costs_more():
    """Trading faster on no edge must lose more. Monotonic in turnover."""
    slow = [_run(s, commission=0.002, slippage=0.001).total_return for s in range(30)]
    fast_costs = []
    for seed in range(30):
        bars = random_walk_bars(N_BARS, seed=seed, drift=0.0)
        weight = sma_crossover(bars, fast=2, slow=5)  # trades far more often
        fast_costs.append(
            run_backtest(bars, weight, commission_rate=0.002, slippage_rate=0.001).total_return
        )

    assert np.mean(fast_costs) < np.mean(slow), (
        "higher turnover on a no-edge series did not cost more; costs may not be charged per trade"
    )


def test_zero_cost_beats_costed_on_same_data():
    """Same data, same signals — costs must only ever subtract."""
    for seed in range(10):
        free = _run(seed, commission=0.0, slippage=0.0).total_return
        paid = _run(seed, commission=0.001, slippage=0.0005).total_return
        assert paid <= free, f"seed {seed}: charging costs improved the result"


# -- 3. teeth: prove the test can fail -------------------------------------


def test_null_test_detects_look_ahead():
    """A cheating strategy must be caught by the exact assertion in test 1.

    ``perfect_foresight`` peeks one bar ahead. If the null test could not
    distinguish it from an honest strategy, the null test would be decoration.
    """
    returns = []
    for seed in range(N_SEEDS):
        bars = random_walk_bars(N_BARS, seed=seed, drift=0.0)
        weight = perfect_foresight(bars)
        returns.append(
            run_backtest(bars, weight, commission_rate=0.0, slippage_rate=0.0).total_return
        )

    t = _t_statistic(returns)
    assert t > T_THRESHOLD, (
        f"a strategy that peeks at the next bar was NOT flagged (t={t:.2f}). "
        f"The null test cannot detect look-ahead and is therefore worthless."
    )


@pytest.mark.parametrize("seed", [0, 1, 2])
def test_engine_executes_at_next_bar_open(seed: int):
    """Direct check of the execution contract.

    A signal at bar i must fill at the open of bar i+1. This is the mechanism
    the whole null test rests on, so it is asserted directly rather than only
    inferred from returns.
    """
    bars = random_walk_bars(50, seed=seed, drift=0.0)
    weight = pd.Series(0.0, index=bars.index, name="target_weight")
    weight.iloc[10] = 1.0  # decided at close of bar 10
    weight.iloc[11] = 0.0  # flat again at close of bar 11

    result = run_backtest(
        bars, weight, initial_equity=10_000.0, commission_rate=0.0, slippage_rate=0.0
    )

    assert len(result.trades) == 1
    trade = result.trades[0]
    assert trade.entry_time == bars.index[11], "entry must be at bar 11, not bar 10"
    assert trade.entry_price == pytest.approx(float(bars["open"].iloc[11]))
    assert trade.exit_time == bars.index[12]
    assert trade.exit_price == pytest.approx(float(bars["open"].iloc[12]))


def test_flat_strategy_never_loses_money():
    """A strategy that never trades must end exactly where it started."""
    bars = random_walk_bars(200, seed=7, drift=0.0)
    weight = pd.Series(0.0, index=bars.index, name="target_weight")
    result = run_backtest(bars, weight, commission_rate=0.01, slippage_rate=0.01)

    assert result.final_equity == pytest.approx(result.initial_equity)
    assert result.total_costs == 0.0
    assert result.n_trades == 0
