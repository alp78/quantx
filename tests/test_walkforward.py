"""Walk-forward tests.

The two that matter extend the existing gates into the harness:

* **Null** — walk-forward on a random walk must not manufacture an edge. Test A
  proved the engine cannot; this proves the optimiser cannot either. Parameter
  search over noise is a *more* likely source of fake profit than the engine.
* **Recovery** — walk-forward on a planted edge must still find it, out of
  sample. A harness so conservative it rejects real edges is useless.
"""

from __future__ import annotations

import numpy as np
import pytest

from quantx.research.selection import (
    ParamScore,
    deflated_sharpe,
    expand_grid,
    expected_max_sharpe,
    select_best,
    select_plateau,
    trial_sharpe_variance,
)
from quantx.research.synthetic import mean_reverting_bars, random_walk_bars
from quantx.research.walkforward import make_folds, walk_forward
from quantx.strategies.signals import zscore_reversion

GRID = expand_grid({"lookback": [10, 15, 20, 30, 40], "entry_z": [0.5, 1.0, 1.5, 2.0]})


def _t(values: list[float]) -> float:
    arr = np.asarray(values, dtype=np.float64)
    sd = float(np.std(arr, ddof=1))
    return 0.0 if sd == 0.0 else float(np.mean(arr)) / (sd / np.sqrt(len(arr)))


# -- folds ------------------------------------------------------------------


def test_folds_are_contiguous_and_ordered():
    folds = make_folds(1_000, train_size=400, test_size=100)
    assert len(folds) == 6
    for f in folds:
        assert f.train_end <= f.test_start
        assert f.test_start < f.test_end
        assert f.n_train == 400
        assert f.n_test == 100
    starts = [f.test_start for f in folds]
    assert starts == sorted(starts)


def test_training_always_precedes_testing():
    """The structural guarantee. If this fails, everything else is meaningless."""
    for purge in (0, 5, 25):
        for f in make_folds(1_000, train_size=300, test_size=100, purge=purge):
            assert f.train_end <= f.test_start


def test_purge_opens_a_gap_before_the_test_window():
    for f in make_folds(1_000, train_size=300, test_size=100, purge=20):
        assert f.test_start - f.train_end == 20


def test_embargo_does_not_touch_forward_folds():
    """It is a no-op here, and that is the correct behaviour.

    The embargo exists to stop a test label resolving into training data that
    comes *after* it. A forward walk-forward's training window always ends
    before its own test window, and every earlier test window is further back
    still, so the zone can never intersect a training range. It starts mattering
    under CPCV, where a training block genuinely can follow a test block.
    """
    plain = make_folds(1_000, train_size=300, test_size=100, purge=10, embargo=0)
    held = make_folds(1_000, train_size=300, test_size=100, purge=10, embargo=50)
    assert held == plain


def test_embargo_does_not_silently_shrink_the_training_window():
    """The regression. An earlier version cut 500 bars to 80 without a word.

    It applied the embargo by pushing ``train_start`` past the previous test
    window entirely, which both dropped folds and truncated the ones that
    survived — so a caller asking for 500 training bars got 80, and half the
    out-of-sample record simply vanished.
    """
    folds = make_folds(3_000, train_size=500, test_size=100, purge=10, embargo=10)

    assert len(folds) == 24, "folds were dropped"
    assert sum(f.n_test for f in folds) == 2_400, "out-of-sample coverage was lost"
    assert {f.n_train for f in folds} == {500}, "training windows were truncated"


def test_an_embargo_that_cannot_be_honoured_is_an_error():
    """A hole in a contiguous range cannot be expressed, so it must not be faked.

    A ``step`` larger than ``test_size`` leaves gaps between test windows, and
    the next training window then reaches over a previous test window and into
    the bars right behind it. There is no honest contiguous answer, so this
    raises rather than quietly doing something else.
    """
    with pytest.raises(ValueError, match="embargo"):
        make_folds(2_000, train_size=300, test_size=100, step=400, purge=0, embargo=100)

    # The same geometry is fine without an embargo, so the error is about the
    # embargo specifically and not about the step.
    assert make_folds(2_000, train_size=300, test_size=100, step=400, purge=0, embargo=0)


def test_anchored_windows_expand_from_zero():
    folds = make_folds(1_000, train_size=300, test_size=100, anchored=True)
    assert all(f.train_start == 0 for f in folds)
    assert folds[-1].n_train > folds[0].n_train


def test_no_folds_when_data_is_too_short():
    assert make_folds(50, train_size=400, test_size=100) == []


def test_rejects_nonsense_sizes():
    with pytest.raises(ValueError, match="must be >= 1"):
        make_folds(1_000, train_size=0, test_size=100)
    with pytest.raises(ValueError, match="must be >= 0"):
        make_folds(1_000, train_size=100, test_size=100, purge=-1)


# -- plateau selection ------------------------------------------------------


def test_plateau_beats_an_isolated_spike():
    """The whole point of standing rule 9.

    One parameter set scores best outright but every neighbour is poor — a
    curve-fit spike. A slightly lower set sits in a good region. Plateau
    selection must take the region.
    """
    scored = [
        ParamScore({"lookback": 10}, 0.10),
        ParamScore({"lookback": 20}, 2.00),  # lucky spike
        ParamScore({"lookback": 30}, 0.10),
        ParamScore({"lookback": 40}, 0.90),
        ParamScore({"lookback": 50}, 0.95),  # genuine plateau
        ParamScore({"lookback": 60}, 0.92),
    ]
    assert select_best(scored).params == {"lookback": 20}
    assert select_plateau(scored, radius=0.3).params["lookback"] in (40, 50, 60)


def test_mean_statistic_is_contaminated_by_the_spike():
    """Why the neighbourhood statistic must be robust, not an average.

    With a mean, the spike inflates every set adjacent to it: lookback=30 scores
    (0.10 + 2.00 + 0.90)/3 = 1.00 and wins, purely by sitting next to the noise.
    This is the exact failure plateau selection exists to prevent, and it is why
    the default is the median.
    """
    scored = [
        ParamScore({"lookback": 10}, 0.10),
        ParamScore({"lookback": 20}, 2.00),
        ParamScore({"lookback": 30}, 0.10),
        ParamScore({"lookback": 40}, 0.90),
        ParamScore({"lookback": 50}, 0.95),
        ParamScore({"lookback": 60}, 0.92),
    ]
    contaminated = select_plateau(scored, radius=0.3, statistic="mean")
    assert contaminated.params["lookback"] == 30, "expected the mean to be fooled"

    robust = select_plateau(scored, radius=0.3, statistic="median")
    assert robust.params["lookback"] in (40, 50, 60)


def test_min_statistic_is_the_most_conservative():
    scored = [
        ParamScore({"lookback": 10}, 0.10),
        ParamScore({"lookback": 20}, 2.00),
        ParamScore({"lookback": 30}, 0.10),
        ParamScore({"lookback": 40}, 0.90),
        ParamScore({"lookback": 50}, 0.95),
        ParamScore({"lookback": 60}, 0.92),
    ]
    assert select_plateau(scored, radius=0.3, statistic="min").params["lookback"] == 50


def test_plateau_and_best_agree_when_the_peak_is_broad():
    scored = [
        ParamScore({"x": v}, s)
        for v, s in zip(range(6), [0.1, 0.4, 0.9, 1.0, 0.95, 0.5], strict=True)
    ]
    assert select_plateau(scored, radius=0.25).params["x"] in (2, 3, 4)


def test_single_candidate_is_returned_unchanged():
    only = ParamScore({"x": 1}, 0.5)
    assert select_plateau([only]) is only


def test_selection_rejects_empty():
    with pytest.raises(ValueError, match="no candidates"):
        select_plateau([])


def test_expand_grid_is_the_cartesian_product():
    grid = expand_grid({"a": [1, 2], "b": [3, 4, 5]})
    assert len(grid) == 6
    assert {"a": 1, "b": 3} in grid
    assert expand_grid({}) == [{}]


# -- multiple testing -------------------------------------------------------


def test_expected_max_sharpe_grows_with_trial_count():
    """Try enough things and something looks good. Quantify how good."""
    assert expected_max_sharpe(1) == 0.0
    values = [expected_max_sharpe(n) for n in (10, 100, 1_000)]
    assert values == sorted(values)
    # In units of the trial Sharpe standard deviation, 100 trials gives ~2.53.
    assert expected_max_sharpe(100) == pytest.approx(2.53, abs=0.05)
    # Scaled by a realistic sweep spread (sd ~0.3), that is ~0.76 — which is the
    # level a great many published strategies report.
    assert expected_max_sharpe(100, sharpe_variance=0.09) == pytest.approx(0.76, abs=0.05)


def test_trial_variance_is_measured_from_the_sweep():
    rng = np.random.default_rng(0)
    scores = list(rng.normal(0.2, 0.3, 500))
    assert trial_sharpe_variance(scores) == pytest.approx(0.09, abs=0.02)
    assert trial_sharpe_variance([1.0]) == 1.0


def test_deflated_sharpe_punishes_wide_searches():
    """The same Sharpe is less credible when it came from more attempts."""
    # Kept near the decision boundary: with a long sample and a high Sharpe the
    # CDF saturates at exactly 1.0 and the comparison stops being informative.
    kw = {"n_observations": 100, "sharpe_variance": 0.09}
    narrow = deflated_sharpe(1.0, n_trials=5, **kw)
    wide = deflated_sharpe(1.0, n_trials=5_000, **kw)
    assert narrow > wide
    assert wide < 0.95, "a 5,000-combination sweep should not clear the bar this easily"


def test_deflated_sharpe_rewards_longer_samples():
    """More evidence for the same result raises confidence.

    Framed above the benchmark: below it the statistic is negative and more
    observations correctly make the verdict *worse*, not better.
    """
    kw = {"n_trials": 100, "sharpe_variance": 0.09}
    short = deflated_sharpe(1.5, n_observations=100, **kw)
    long = deflated_sharpe(1.5, n_observations=5_000, **kw)
    assert long > short


def test_deflated_sharpe_rejects_a_noise_level_result():
    """A Sharpe at the expected-max level must not read as significant."""
    benchmark = expected_max_sharpe(200, sharpe_variance=0.09)
    assert (
        deflated_sharpe(benchmark, n_trials=200, n_observations=1_000, sharpe_variance=0.09) < 0.6
    )


def test_deflated_sharpe_accepts_a_strong_result():
    assert deflated_sharpe(2.5, n_trials=20, n_observations=2_000, sharpe_variance=0.09) > 0.95


def test_negative_skew_reduces_confidence():
    """Most trading strategies have negative skew, and it should cost them."""
    kw = {"n_trials": 50, "n_observations": 100, "sharpe_variance": 0.09}
    symmetric = deflated_sharpe(0.9, skew=0.0, **kw)
    skewed = deflated_sharpe(0.9, skew=-1.0, **kw)
    assert skewed < symmetric


# -- THE GATES --------------------------------------------------------------


def test_walk_forward_finds_no_edge_on_a_random_walk():
    """Null test, extended to the optimiser.

    Test A showed the engine cannot manufacture profit from noise. This shows
    parameter *search* cannot either — a 20-combination sweep re-run every fold
    is a far richer opportunity to curve-fit than a single fixed backtest.
    """
    returns = []
    for seed in range(25):
        bars = random_walk_bars(1_200, seed=seed, drift=0.0)
        result = walk_forward(
            bars,
            zscore_reversion,
            GRID,
            train_size=400,
            test_size=100,
            purge=10,
            warmup=50,
            commission_rate=0.0005,
            slippage_rate=0.0002,
        )
        returns.append(result.total_return)

    t = _t(returns)
    assert t < 3.3, (
        f"walk-forward produced a significant edge on a driftless random walk "
        f"(mean {np.mean(returns):+.2%}, t={t:.2f}). The optimiser is fitting noise."
    )
    assert np.mean(returns) < 0, "no-edge case should lose roughly the costs"


def test_walk_forward_recovers_a_planted_edge_out_of_sample():
    """Recovery test. A harness that rejects real edges is useless."""
    returns = []
    for seed in range(25):
        bars = mean_reverting_bars(
            1_200, seed=seed, half_life=10.0, amplitude=0.05, volatility=0.005
        )
        result = walk_forward(
            bars,
            zscore_reversion,
            GRID,
            train_size=400,
            test_size=100,
            purge=10,
            warmup=50,
            commission_rate=0.0005,
            slippage_rate=0.0002,
        )
        returns.append(result.total_return)

    t = _t(returns)
    assert t > 3.0, (
        f"walk-forward failed to recover a known injected edge "
        f"(mean {np.mean(returns):+.2%}, t={t:.2f})"
    )


# -- diagnostics ------------------------------------------------------------


def test_result_reports_consistency_and_stability():
    bars = mean_reverting_bars(1_200, seed=0, half_life=10.0, amplitude=0.05, volatility=0.005)
    result = walk_forward(
        bars, zscore_reversion, GRID, train_size=400, test_size=100, purge=10, warmup=50
    )

    assert result.n_folds > 3
    assert len(result.chosen) == result.n_folds
    assert 0.0 <= result.consistency <= 1.0
    assert 0.0 <= result.parameter_stability <= 1.0
    assert len(result.equity) > 0
    assert result.equity.index.is_monotonic_increasing


def test_stitched_curve_is_continuous_across_folds():
    """Each fold must start from where the previous one ended."""
    bars = mean_reverting_bars(1_200, seed=1, half_life=10.0, amplitude=0.05, volatility=0.005)
    result = walk_forward(
        bars, zscore_reversion, GRID, train_size=400, test_size=100, purge=10, warmup=50
    )
    for previous, following in zip(result.out_of_sample, result.out_of_sample[1:], strict=False):
        assert following.initial_equity == pytest.approx(previous.final_equity)


def test_walk_forward_needs_candidates():
    bars = random_walk_bars(600, seed=0)
    with pytest.raises(ValueError, match="no candidate"):
        walk_forward(bars, zscore_reversion, [], train_size=200, test_size=50)


def test_walk_forward_errors_when_no_folds_fit():
    bars = random_walk_bars(100, seed=0)
    with pytest.raises(ValueError, match="no folds fit"):
        walk_forward(bars, zscore_reversion, GRID, train_size=400, test_size=100)
