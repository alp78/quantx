"""TEST B — EDGE RECOVERY. The complement to the null test.

Test A proves the harness cannot manufacture profit from noise. On its own that
is satisfied by a harness that always returns zero. Test B proves the other
half: that it **finds an edge that is genuinely there**.

Together they bracket the harness. A is the ceiling (no false positives), B is
the floor (no false negatives).

The data carries a known Ornstein-Uhlenbeck component with a chosen half-life
and amplitude, so unlike real market data the ground truth is exact.
"""

from __future__ import annotations

import numpy as np
import pytest

from quantx.research.engine import run_backtest
from quantx.research.metrics import summarise
from quantx.research.synthetic import mean_reverting_bars, random_walk_bars
from quantx.strategies.signals import zscore_reversion

N_SEEDS = 40
N_BARS = 750
COMMISSION = 0.0005
SLIPPAGE = 0.0002
T_THRESHOLD = 3.0


def _returns(bars_fn, seeds: int = N_SEEDS, **kwargs) -> list[float]:
    out: list[float] = []
    for seed in range(seeds):
        bars = bars_fn(N_BARS, seed=seed, **kwargs)
        weight = zscore_reversion(bars, lookback=20, entry_z=1.0)
        result = run_backtest(bars, weight, commission_rate=COMMISSION, slippage_rate=SLIPPAGE)
        out.append(result.total_return)
    return out


def _t_statistic(values: list[float]) -> float:
    arr = np.asarray(values, dtype=np.float64)
    sd = float(np.std(arr, ddof=1))
    return 0.0 if sd == 0.0 else float(np.mean(arr)) / (sd / np.sqrt(len(arr)))


# -- the gate ---------------------------------------------------------------


def test_recovers_injected_edge():
    """A mean-reversion strategy must find an injected mean-reverting component."""
    returns = _returns(mean_reverting_bars, half_life=10.0, amplitude=0.05, volatility=0.005)
    t = _t_statistic(returns)

    assert t > T_THRESHOLD, (
        f"the harness failed to detect a known injected edge (mean "
        f"{np.mean(returns):+.2%}, t={t:.2f}). A harness that cannot find a "
        f"planted edge will not find a real one."
    )
    assert np.median(returns) > 0, "edge found on average but not typically"


def test_edge_and_no_edge_are_clearly_separated():
    """The same strategy must lose on a random walk and win on the planted edge.

    If these two are not clearly separated, the result on real data means nothing.
    """
    with_edge = _returns(mean_reverting_bars, half_life=10.0, amplitude=0.05, volatility=0.005)
    without_edge = _returns(random_walk_bars, drift=0.0, volatility=0.01)

    assert np.mean(without_edge) < 0, "no-edge case was profitable — see test_null"
    assert np.mean(with_edge) > 0, "planted-edge case was not profitable"
    assert np.mean(with_edge) > np.mean(without_edge) + 0.20, (
        f"edge and no-edge are not separated: {np.mean(with_edge):+.2%} vs "
        f"{np.mean(without_edge):+.2%}"
    )


@pytest.mark.parametrize(
    ("half_life", "expect_stronger_than"),
    [(5.0, 10.0), (10.0, 20.0)],
)
def test_faster_reversion_is_a_bigger_edge(half_life: float, expect_stronger_than: float):
    """Faster mean reversion must be recovered as a *larger* edge.

    Monotonicity is a stronger claim than any single threshold: it says the
    harness measures the edge, not merely that it noticed one.
    """
    faster = _returns(
        mean_reverting_bars, seeds=25, half_life=half_life, amplitude=0.05, volatility=0.005
    )
    slower = _returns(
        mean_reverting_bars,
        seeds=25,
        half_life=expect_stronger_than,
        amplitude=0.05,
        volatility=0.005,
    )
    assert np.mean(faster) > np.mean(slower), (
        f"half-life {half_life} produced {np.mean(faster):+.2%}, not more than "
        f"half-life {expect_stronger_than} at {np.mean(slower):+.2%}"
    )


def test_larger_amplitude_is_a_bigger_edge():
    """A bigger injected deviation must be recovered as a bigger return."""
    big = _returns(mean_reverting_bars, seeds=25, half_life=10.0, amplitude=0.08, volatility=0.005)
    small = _returns(
        mean_reverting_bars, seeds=25, half_life=10.0, amplitude=0.05, volatility=0.005
    )
    assert np.mean(big) > np.mean(small), (
        f"amplitude 0.08 gave {np.mean(big):+.2%}, not more than "
        f"amplitude 0.05 at {np.mean(small):+.2%}"
    )


def test_edge_survives_realistic_costs():
    """A real edge must clear the spread. Costs must not erase it entirely."""
    bars = mean_reverting_bars(N_BARS, seed=0, half_life=10.0, amplitude=0.05, volatility=0.005)
    weight = zscore_reversion(bars, lookback=20, entry_z=1.0)

    free = run_backtest(bars, weight, commission_rate=0.0, slippage_rate=0.0)
    paid = run_backtest(bars, weight, commission_rate=COMMISSION, slippage_rate=SLIPPAGE)

    assert paid.total_return > 0, "the edge did not survive costs"
    assert paid.total_return < free.total_return, "costs did not reduce the return"


def test_summary_metrics_are_sane_on_a_real_edge():
    """The reporting path must produce coherent numbers, not just the engine."""
    bars = mean_reverting_bars(N_BARS, seed=0, half_life=10.0, amplitude=0.05, volatility=0.005)
    weight = zscore_reversion(bars, lookback=20, entry_z=1.0)
    result = run_backtest(bars, weight, commission_rate=COMMISSION, slippage_rate=SLIPPAGE)
    summary = summarise(result)

    assert summary.sharpe > 0.5
    assert summary.cagr > 0
    assert -1.0 < summary.max_drawdown < 0
    assert summary.n_trades > 10
    assert summary.mar > 0
    assert 0 <= summary.win_rate <= 1
