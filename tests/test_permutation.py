"""Permutation testing.

The test is only as good as its null, so most of these check the *null* rather
than the statistic: a permuted panel that quietly changed a return distribution,
lost a listing window, or broke OHLC consistency would produce a p-value that
means nothing, and would do it silently.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quantx.research.panel import Panel
from quantx.research.permutation import (
    PermutationResult,
    panel_permutation_test,
    permutation_order,
    permutation_test,
    permute_panel,
    permute_series,
)
from quantx.research.synthetic import random_walk_bars
from quantx.types import Symbol


@pytest.fixture
def panel() -> Panel:
    bars = {
        Symbol("FULL"): random_walk_bars(400, seed=1, drift=0.0008),
        Symbol("LATE"): random_walk_bars(400, seed=2, drift=0.0004).iloc[120:],
        Symbol("GONE"): random_walk_bars(260, seed=3, drift=0.0002),
    }
    return Panel.from_bars(bars, min_participation=0.0)


def log_series(series: pd.Series) -> pd.Series:
    """Logs, kept as a Series. ``np.log`` on a Series is typed as an array."""
    values = series.dropna()
    return pd.Series(np.log(values.to_numpy(dtype=np.float64)), index=values.index)


def log_returns(series: pd.Series) -> np.ndarray:
    return np.diff(log_series(series).to_numpy(dtype=np.float64))


# -- what the null preserves ------------------------------------------------


def test_listing_windows_survive_permutation(panel: Panel):
    """A symbol that listed late must still list late, or the null is easier."""
    order = permutation_order(panel.n_bars, np.random.default_rng(0))
    permuted = permute_panel(panel, order)

    pd.testing.assert_frame_equal(panel.close.notna(), permuted.close.notna())
    assert permuted.close["LATE"].iloc[:120].isna().all()


def test_return_distribution_is_preserved_up_to_the_anchor(panel: Panel):
    """Exactly one return per symbol is traded for a zero — the documented cost.

    Any larger difference means the reconstruction is not distribution-
    preserving, and the permuted world is not the same market with the trend
    removed.
    """
    order = permutation_order(panel.n_bars, np.random.default_rng(3))
    permuted = permute_panel(panel, order)

    for symbol in panel.symbols:
        before = np.sort(np.round(log_returns(panel.close[symbol]), 12))
        after = np.sort(np.round(log_returns(permuted.close[symbol]), 12))
        assert len(before) == len(after)
        # Multiset difference of exactly one element in each direction.
        differing = np.setdiff1d(before, after).size
        assert differing <= 1, f"{symbol}: {differing} returns changed, expected at most 1"


def test_bar_geometry_stays_internally_consistent(panel: Panel):
    """High above the body, low below it. An ATR built on a broken bar is noise."""
    order = permutation_order(panel.n_bars, np.random.default_rng(5))
    permuted = permute_panel(panel, order)

    # Compare only where a bar exists: masking with ``df[live]`` writes NaN
    # into the dead cells, and ``NaN >= NaN`` is False, so the mask would fail
    # the assertion for the very bars it was meant to exclude.
    dead = permuted.close.isna()
    assert ((permuted.high >= permuted.close) | dead).all().all()
    assert ((permuted.high >= permuted.open) | dead).all().all()
    assert ((permuted.low <= permuted.close) | dead).all().all()
    assert ((permuted.low <= permuted.open) | dead).all().all()


def test_the_first_price_is_the_real_one(panel: Panel):
    """Prices are anchored, so levels stay comparable to the real market."""
    order = permutation_order(panel.n_bars, np.random.default_rng(7))
    permuted = permute_panel(panel, order)

    for symbol in panel.symbols:
        real = panel.close[symbol].dropna()
        fake = permuted.close[symbol].dropna()
        assert fake.iloc[0] == pytest.approx(real.iloc[0])


def test_the_benchmark_moves_with_the_universe(panel: Panel):
    """Shuffling the benchmark independently is a weaker, wrong null.

    The regime filter reads the benchmark; decoupling it from the symbols it
    gates would test something nobody trades.
    """
    order = permutation_order(panel.n_bars, np.random.default_rng(11))
    permuted = permute_panel(panel, order)
    benchmark = permute_series(panel.close["FULL"], order)

    pd.testing.assert_series_equal(
        benchmark.dropna(), permuted.close["FULL"].dropna(), check_names=False
    )


# -- what the null destroys -------------------------------------------------


def test_trend_is_destroyed(panel: Panel):
    """The point of the exercise.

    A trending series has positive autocorrelation in trailing momentum; the
    permuted one should not. Averaged over several permutations, because a
    single draw is itself noisy.
    """

    def momentum_autocorrelation(closes: pd.Series) -> float:
        returns = log_series(closes).diff()
        return abs(float(returns.rolling(20).sum().shift(1).corr(returns)))

    observed = momentum_autocorrelation(panel.close["FULL"])

    rng = np.random.default_rng(13)
    scores = []
    for _ in range(8):
        permuted = permute_panel(panel, permutation_order(panel.n_bars, rng))
        scores.append(momentum_autocorrelation(permuted.close["FULL"]))

    assert float(np.mean(scores)) < max(observed, 0.05), (
        "permuted panels retained as much serial structure as the real one"
    )


def test_drift_leaks_into_a_ranker_unless_it_is_neutralised(panel: Panel):
    """The defect that made the first real run's p-value uninterpretable.

    Shuffling preserves each symbol's mean return, so inside a permuted panel —
    where no timing structure exists at all — trailing momentum still ranks the
    long-run winners first. The null gets to peek at the future; the strategy
    does not.
    """

    # Needs a real cross-section: a rank correlation over the three-symbol
    # fixture takes four possible values and measures nothing.
    wide = Panel.from_bars(
        {
            Symbol(f"S{k:02d}"): random_walk_bars(600, seed=300 + k, drift=0.0002 * (k - 20))
            for k in range(40)
        },
        min_participation=0.0,
    )

    def drift_versus_momentum(p: Panel) -> float:
        closes = p.close
        ratio = closes.iloc[-1] / closes.iloc[0]
        whole_period = pd.Series(np.log(ratio.to_numpy(dtype=np.float64)), index=ratio.index)
        whole_period = whole_period.dropna()
        trailing = (closes / closes.shift(200) - 1.0).iloc[-1].dropna()
        shared = whole_period.index.intersection(trailing.index)
        return float(
            pd.Series(trailing[shared]).corr(pd.Series(whole_period[shared]), method="spearman")
        )

    rng = np.random.default_rng(21)
    leaky, level = [], []
    for _ in range(10):
        order = permutation_order(wide.n_bars, rng)
        leaky.append(drift_versus_momentum(permute_panel(wide, order)))
        level.append(drift_versus_momentum(permute_panel(wide, order, neutralise_drift=True)))

    assert float(np.mean(leaky)) > 0.2, (
        "the fixture does not reproduce the leak, so it cannot show the fix"
    )
    assert float(np.mean(level)) < float(np.mean(leaky)) / 2, (
        "neutralising drift did not reduce the ranker's ability to recover "
        "long-run winners from a panel with no timing structure"
    )


def test_neutralising_drift_equalises_symbol_returns_without_flattening_the_market(panel: Panel):
    """Every symbol gets the pooled drift — not zero drift.

    Zero would make the null beatable by being long anything, which tests
    nothing. The market must still rise.
    """
    order = permutation_order(panel.n_bars, np.random.default_rng(23))
    permuted = permute_panel(panel, order, neutralise_drift=True)

    means = [float(np.mean(log_returns(permuted.close[s]))) for s in panel.symbols]
    assert np.std(means) < 1e-3, "symbols still differ in drift"
    assert np.mean(means) > 0, "the market stopped rising; the null is now trivial"


def test_neutralising_drift_leaves_volatility_alone(panel: Panel):
    """Only the mean is moved. Changing the variance would change the ATR."""
    order = permutation_order(panel.n_bars, np.random.default_rng(29))
    plain = permute_panel(panel, order)
    level = permute_panel(panel, order, neutralise_drift=True)

    for symbol in panel.symbols:
        before = float(np.std(log_returns(plain.close[symbol])))
        after = float(np.std(log_returns(level.close[symbol])))
        # Not exact, and the residual is the documented anchor artefact: the
        # zero substituted on the first valid bar is not shifted with the rest,
        # so the set's variance moves by O(1/K). Tolerance is set above that and
        # far below any change that would matter to an ATR.
        assert after == pytest.approx(before, rel=1e-3)


# -- the statistic ----------------------------------------------------------


def test_p_value_uses_the_plus_one_correction():
    result = PermutationResult(observed=1.0, samples=[0.0] * 99)
    # Nothing beat it, yet the p-value is 1/100 rather than 0: a finite sample
    # cannot support a claim of impossibility.
    assert result.p_value == pytest.approx(0.01)
    assert result.n_better == 0


def test_p_value_of_a_result_inside_the_noise_is_large():
    result = PermutationResult(observed=0.0, samples=list(np.linspace(-1, 1, 101)))
    assert result.p_value > 0.4
    assert not result.significant_at(0.05)


def test_no_samples_means_no_evidence():
    assert PermutationResult(observed=99.0).p_value == 1.0


def test_a_failing_draw_is_dropped_not_fatal():
    def flaky(i: int) -> float:
        if i % 3 == 0:
            raise RuntimeError("bad synthetic panel")
        return 0.0

    result = permutation_test(1.0, flaky, n_permutations=9)
    assert result.n == 6, "surviving draws should still be counted"
    assert result.p_value == pytest.approx(1 / 7)


def test_permutation_count_must_be_positive():
    with pytest.raises(ValueError, match="n_permutations"):
        permutation_test(1.0, lambda _: 0.0, n_permutations=0)


# -- end to end -------------------------------------------------------------


def test_panel_test_runs_the_statistic_on_real_and_permuted_data(panel: Panel):
    seen: list[int] = []

    def statistic(p: Panel, benchmark: pd.Series | None) -> float:
        seen.append(p.n_bars)
        assert benchmark is not None
        # Total drift: large on the real trending panel, near zero on permuted
        # ones only by luck, so this asserts plumbing rather than significance.
        closes = p.close["FULL"].dropna()
        return float(np.log(closes.iloc[-1] / closes.iloc[0]))

    result = panel_permutation_test(
        panel, statistic, benchmark=panel.close["FULL"], n_permutations=5, seed=0
    )

    assert len(seen) == 6, "one real run plus five permutations"
    assert all(bars == panel.n_bars for bars in seen)
    assert result.n == 5


def test_the_same_seed_gives_the_same_answer(panel: Panel):
    def statistic(p: Panel, _: pd.Series | None) -> float:
        closes = p.close["FULL"].dropna()
        return float(np.log(closes.iloc[-1] / closes.iloc[0]))

    first = panel_permutation_test(panel, statistic, n_permutations=4, seed=42)
    second = panel_permutation_test(panel, statistic, n_permutations=4, seed=42)
    assert first.samples == second.samples
