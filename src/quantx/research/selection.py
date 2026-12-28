"""Parameter selection and multiple-testing correction.

Two ideas here, both aimed at the same failure: picking a parameter set that
looked good by luck.

**Plateaus, not peaks** (standing rule 9). The single best-scoring parameter set
is usually the luckiest, not the best. A set whose *neighbours* also score well
describes a real effect; an isolated spike describes noise you have curve-fitted
to.

The neighbourhood statistic has to be **robust**, and the obvious choice is
wrong. Scoring a neighbourhood by its *mean* lets a single lucky spike inflate
every set adjacent to it — the spike's neighbours inherit its score and one of
them wins, which is the very failure the technique exists to prevent. The median
is immune to that, and to a single unlucky dip in the other direction.

**Deflated Sharpe.** Try enough parameter sets and one will look excellent by
chance alone. The expected maximum Sharpe from N independent random strategies
grows roughly with sqrt(log N) — so a sweep of 200 combinations should be
expected to throw up a Sharpe near 0.8 from pure noise. Comparing your best
result against that expectation is the difference between a finding and an
artefact.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product
from typing import Any, Literal

import numpy as np
from scipy import stats

__all__ = [
    "ParamScore",
    "deflated_sharpe",
    "expand_grid",
    "expected_max_sharpe",
    "select_best",
    "select_plateau",
    "trial_sharpe_variance",
]

Params = dict[str, Any]

_STATISTICS = {"median": np.median, "min": np.min, "mean": np.mean}


def expand_grid(grid: dict[str, Sequence[Any]]) -> list[Params]:
    """Cartesian product of a parameter grid, as a list of kwargs dicts."""
    if not grid:
        return [{}]
    keys = list(grid)
    return [dict(zip(keys, values, strict=True)) for values in product(*(grid[k] for k in keys))]


@dataclass(frozen=True, slots=True)
class ParamScore:
    params: Params
    score: float

    def __str__(self) -> str:
        rendered = ", ".join(f"{k}={v}" for k, v in self.params.items())
        return f"{rendered}: {self.score:.4f}"


def trial_sharpe_variance(scores: Sequence[float]) -> float:
    """Cross-sectional variance of a sweep's Sharpe ratios.

    Feed this to :func:`expected_max_sharpe` and :func:`deflated_sharpe` so the
    benchmark reflects how much *your* trials actually varied.
    """
    finite = [s for s in scores if np.isfinite(s)]
    if len(finite) < 2:
        return 1.0
    return float(np.var(finite, ddof=1))


def _distance(a: Params, b: Params, scales: dict[str, float]) -> float:
    """Normalised distance between two parameter sets.

    Each dimension is divided by its own range so a lookback of 5..200 does not
    dominate a threshold of 0.5..2.0.
    """
    total = 0.0
    for key, scale in scales.items():
        left, right = a.get(key), b.get(key)
        if not (isinstance(left, int | float) and isinstance(right, int | float)):
            if left != right:
                total += 1.0
            continue
        total += ((float(left) - float(right)) / scale) ** 2
    return float(np.sqrt(total))


def _scales(scored: Sequence[ParamScore]) -> dict[str, float]:
    scales: dict[str, float] = {}
    for key in scored[0].params:
        values = [
            float(s.params[key]) for s in scored if isinstance(s.params.get(key), int | float)
        ]
        if values:
            spread = max(values) - min(values)
            scales[key] = spread if spread > 0 else 1.0
        else:
            scales[key] = 1.0
    return scales


def select_plateau(
    scored: Sequence[ParamScore],
    *,
    radius: float = 0.25,
    min_neighbours: int = 2,
    statistic: Literal["median", "min", "mean"] = "median",
) -> ParamScore:
    """Pick the parameter set sitting on the best-scoring *plateau*.

    Each candidate is rescored by the ``statistic`` of itself and every
    neighbour within ``radius`` in normalised parameter space. A lucky spike is
    dragged down by its mediocre neighbours; a genuine region is not.

    ``statistic`` choices, in increasing conservatism:

    ``median``  default. Robust to one anomalous neighbour in either direction.
    ``min``     strictest — demands that *every* nearby set works. Safest, but a
                single bad point at a grid edge can veto a real plateau.
    ``mean``    **do not use.** Provided only so the test suite can demonstrate
                that it lets a spike contaminate its neighbours and win.

    Candidates with fewer than ``min_neighbours`` neighbours are skipped — an
    isolated point at the edge of the grid has no plateau to speak of. If that
    excludes everything, falls back to the raw best.
    """
    if not scored:
        raise ValueError("no candidates to select from")
    if len(scored) == 1:
        return scored[0]

    scales = _scales(scored)
    best: ParamScore | None = None
    best_plateau = -np.inf

    for candidate in scored:
        neighbours = [
            other for other in scored if _distance(candidate.params, other.params, scales) <= radius
        ]
        if len(neighbours) - 1 < min_neighbours:
            continue
        values = [n.score for n in neighbours]
        plateau = float(_STATISTICS[statistic](values))
        if plateau > best_plateau:
            best_plateau = plateau
            best = candidate

    return best if best is not None else select_best(scored)


def select_best(scored: Sequence[ParamScore]) -> ParamScore:
    """Highest raw score. **The naive choice — prefer :func:`select_plateau`.**

    Kept so tests can demonstrate the difference between the two.
    """
    if not scored:
        raise ValueError("no candidates to select from")
    return max(scored, key=lambda s: s.score)


def expected_max_sharpe(n_trials: int, *, sharpe_variance: float = 1.0) -> float:
    """Expected maximum Sharpe across ``n_trials`` strategies with no real edge.

    The benchmark your best sweep result has to beat before it means anything.
    Standard extreme-value approximation for the maximum of N normals.

    ⚠️ **``sharpe_variance`` is not optional in practice.** It is the *observed
    cross-sectional variance of the Sharpe ratios your sweep produced*, and the
    result scales with its square root. The default of 1.0 assumes trial Sharpes
    are distributed with unit standard deviation, which is far wider than a real
    parameter sweep — it yields ~2.53 for 100 trials, a benchmark essentially
    nothing beats. Pass :func:`trial_sharpe_variance` of your actual scores.
    """
    if n_trials < 1:
        raise ValueError(f"n_trials must be >= 1, got {n_trials}")
    if n_trials == 1:
        return 0.0

    euler = 0.5772156649015329
    n = float(n_trials)
    quantile = (1.0 - euler) * stats.norm.ppf(1.0 - 1.0 / n) + euler * stats.norm.ppf(
        1.0 - 1.0 / (n * np.e)
    )
    return float(np.sqrt(sharpe_variance) * quantile)


def deflated_sharpe(
    observed_sharpe: float,
    *,
    n_trials: int,
    n_observations: int,
    skew: float = 0.0,
    kurtosis: float = 3.0,
    sharpe_variance: float = 1.0,
) -> float:
    """Probability the observed Sharpe reflects a real edge rather than selection.

    Returns a value in [0, 1]. Below ~0.95 the result is not distinguishable
    from the best of ``n_trials`` coin flips.

    Note it saturates: a high Sharpe over a long sample returns exactly 1.0, so
    do not use the raw value to rank two already-strong results against each
    other. It answers "is this distinguishable from noise", not "which is better".

    ``skew`` and ``kurtosis`` are of the *return* distribution — negative skew
    and fat tails both make a given Sharpe less impressive, which is exactly the
    profile of most trading strategies.
    """
    if n_observations < 2:
        raise ValueError(f"need at least 2 observations, got {n_observations}")

    benchmark = expected_max_sharpe(n_trials, sharpe_variance=sharpe_variance)
    excess = observed_sharpe - benchmark

    # Standard error of the Sharpe estimator under non-normal returns.
    variance = 1.0 - skew * observed_sharpe + ((kurtosis - 1.0) / 4.0) * observed_sharpe**2
    if variance <= 0:
        return 0.0

    statistic = excess * np.sqrt(n_observations - 1) / np.sqrt(variance)
    return float(stats.norm.cdf(statistic))
