"""Monte Carlo permutation testing over the whole pipeline.

Walk-forward asks whether parameters chosen in the past worked in the future.
It cannot answer a different and more basic question: **is there anything here
at all, or does this pipeline manufacture returns?**

The test, after Timothy Masters: destroy the only structure the strategy claims
to exploit, leave everything else intact, and re-run the *entire* stack —
scrubbing, panel construction, ranking, sizing, stops, costs. If the real result
sits inside the distribution of results on structure-free data, the strategy has
shown nothing.

**Why this catches things walk-forward cannot.** A look-ahead bug leaks the same
way in training and in test, so both windows agree and the fold passes. It does
not survive here: permutation removes the future information the leak was
reading, so a pipeline whose edge came from the leak collapses to the null while
one with a real edge does not. Given that this project has already shipped a bug
where the ranker preferentially selected corrupt bars, that is not hypothetical.

**What is preserved and what is destroyed.**

Preserved — each symbol's return distribution, its bar geometry (the joint
distribution of return and high/low range, which is what an ATR system reads),
its listing and delisting window, its volume, and the *contemporaneous*
cross-sectional structure: one permutation of the calendar is shared by every
symbol and by the benchmark, so bars that moved together still move together.

Destroyed — serial correlation at every horizon. Trend, momentum, and every
moving average become noise.

Permuting each symbol independently would be the wrong null: it would also
destroy market-wide co-movement, making the permuted world *easier* than reality
and the test too generous.

**What survives that should not, and the flag for it.** Shuffling a symbol's
returns preserves their mean, so a symbol that tripled over twenty years still
triples in the permuted world. For a *cross-sectional* ranker that is not a
harmless detail: the expected trailing 200-day return of a shuffled series is
200 times the symbol's whole-period mean, so a momentum ranker inside a permuted
panel still preferentially selects the eventual long-run winners — using the
whole history, including its future. Measured on 271 real symbols, drift
predicts trailing ROC inside permuted panels at Spearman **+0.23**.

The null therefore gets a look-ahead advantage the strategy does not, which
biases the test toward rejecting a system that works. ``neutralise_drift=True``
removes it by giving every symbol the pooled mean return, leaving the market's
rise intact while making no symbol a better long-run bet than another.

So there are two questions here and they have different answers:

* ``neutralise_drift=False`` — *does the timing add anything beyond selecting
  high-drift names?* Strict, and unfair to a cross-sectional system.
* ``neutralise_drift=True`` — *does the system beat a market with no
  cross-sectional edge to find?* The fair test for a ranker.

Run both. A system that clears the first has an unusually strong result; one
that clears only the second is capturing cross-sectional dispersion, which is
real but is not what a trend rule claims to be doing.

**Cost.** Every permutation is a full backtest. The universe-scale run is
measured in hours, so ``scripts/permutation_test.py`` takes a symbol subsample
and a permutation count. 1,000 permutations is the conventional floor for a
p-value near 0.01; a few hundred is enough to see whether a result is anywhere
near the null, which is the usual question.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from loguru import logger

from quantx.research.panel import Panel

__all__ = [
    "PermutationResult",
    "panel_permutation_test",
    "permutation_order",
    "permutation_test",
    "permute_panel",
    "permute_series",
]

#: Below this a price is not a price, and its logarithm is not a return.
_MIN_PRICE = 1e-12


def permutation_order(n_bars: int, rng: np.random.Generator) -> np.ndarray:
    """A shuffled calendar, shared by every symbol in one permutation."""
    return rng.permutation(n_bars)


def _gather_scatter(valid: np.ndarray, order: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Index matrices that reorder each column's valid bars by ``order``.

    Ragged per column — symbols have different listing windows — but expressible
    without a Python loop. ``rank`` is each bar's position in the shuffled
    calendar; sorting valid bars by rank gives the source rows, sorting them by
    bar index gives the destination rows, and both have the same count per
    column by construction. Rows past that count address invalid bars in both
    matrices, so what they carry is discarded by the caller's mask.
    """
    n_bars = valid.shape[0]
    rank = np.empty(n_bars, dtype=np.int64)
    rank[order] = np.arange(n_bars)

    beyond = n_bars + 1  # sorts after every real position, so invalid bars trail
    by_rank = np.where(valid, rank[:, None], beyond)
    by_index = np.where(valid, np.arange(n_bars, dtype=np.int64)[:, None], beyond)
    return (
        np.argsort(by_rank, axis=0, kind="stable"),
        np.argsort(by_index, axis=0, kind="stable"),
    )


def _reorder(values: np.ndarray, src: np.ndarray, dst: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Move each column's valid entries from ``src`` order into ``dst`` order."""
    out = np.full(values.shape, np.nan, dtype=np.float64)
    np.put_along_axis(out, dst, np.take_along_axis(values, src, axis=0), axis=0)
    return np.where(valid, out, np.nan)


def _log_ratio(numerator: np.ndarray, close: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """``log(numerator / close)`` where both are real prices, else 0.

    Zero means "this bar's open/high/low sat exactly on its close", which is the
    only safe default: it keeps the rebuilt bar internally consistent rather
    than inventing a range the original did not have.
    """
    ok = valid & np.isfinite(numerator) & (numerator > _MIN_PRICE)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.log(np.where(ok, numerator, 1.0) / np.where(ok, close, 1.0))
    return np.where(ok, ratio, 0.0)


def _level_drift(returns: np.ndarray) -> np.ndarray:
    """Give every symbol the pooled mean return, keeping its variance.

    Shuffling a symbol's returns preserves their *mean*, and for a
    cross-sectional ranker that is a live information channel, not a harmless
    detail. The expected trailing 200-day return of a shuffled series is 200
    times the symbol's whole-period mean, so inside a permuted panel — where
    there is no timing structure at all — momentum ranking still preferentially
    picks the eventual long-run winners. Measured on 271 real symbols, a
    symbol's full-period drift predicts its trailing 200-day ROC inside permuted
    panels at Spearman **+0.23**.

    That is a look-ahead advantage the null enjoys and the real strategy does
    not, and it biases the test toward rejecting a system that works.

    Levelling to the *pooled* mean rather than to zero keeps the market's
    overall rise intact. A zero-drift null would be beatable by being long
    anything, which tests nothing; this one leaves the market going up while
    making no symbol a better long-run bet than any other.
    """
    finite = np.isfinite(returns)
    counts = finite.sum(axis=0)
    totals = np.where(finite, returns, 0.0).sum(axis=0)
    with np.errstate(invalid="ignore", divide="ignore"):
        per_symbol = np.where(counts > 0, totals / np.maximum(counts, 1), 0.0)
    pooled = totals.sum() / counts.sum() if counts.sum() else 0.0
    return np.where(finite, returns + (pooled - per_symbol), np.nan)


def permute_panel(panel: Panel, order: np.ndarray, *, neutralise_drift: bool = False) -> Panel:
    """Rebuild a panel whose returns are shuffled by ``order``.

    Prices are reconstructed from permuted log returns, anchored at each
    symbol's genuine first close, with each bar's open/high/low travelling as
    offsets from the close it belonged to. A bar therefore keeps its shape when
    it moves, which is what keeps ATR and range filters meaningful.

    ``adj_factor`` is deliberately **not** permuted. It encodes corporate
    actions, and shuffling it would invent splits that never happened; leaving
    it in place keeps :attr:`Panel.raw_close` on the same scale so nominal-price
    filters behave as they do on real data.

    .. note::

       One anchoring artefact, stated because it is real and small: the return
       landing on each symbol's first valid bar is discarded and replaced by
       zero, so one of that symbol's returns is dropped per permutation. Over a
       multi-thousand-bar history the distortion is of order ``1/K``.
    """
    close = panel.close.to_numpy(dtype=np.float64)
    valid = np.isfinite(close) & (close > _MIN_PRICE)
    src, dst = _gather_scatter(valid, order)

    # Log return at each valid bar against the previous valid bar. Invalid bars
    # carry NaN so a gap never contributes a return.
    logc = np.where(valid, np.log(np.where(valid, close, 1.0)), np.nan)
    ordered = np.take_along_axis(logc, dst, axis=0)
    steps = np.diff(ordered, axis=0, prepend=np.nan)
    returns = np.full(close.shape, np.nan, dtype=np.float64)
    np.put_along_axis(returns, dst, steps, axis=0)

    if neutralise_drift:
        returns = _level_drift(returns)

    geometry = {
        "open": _log_ratio(panel.open.to_numpy(dtype=np.float64), close, valid),
        "high": _log_ratio(panel.high.to_numpy(dtype=np.float64), close, valid),
        "low": _log_ratio(panel.low.to_numpy(dtype=np.float64), close, valid),
    }

    shuffled = _reorder(np.nan_to_num(returns, nan=0.0), src, dst, valid)
    # Discard whatever landed on the first valid bar: that bar is the anchor and
    # its price is the real one, not a compounded one.
    np.put_along_axis(shuffled, dst[:1], 0.0, axis=0)

    anchor = np.take_along_axis(close, dst[:1], axis=0)
    walk = np.nancumsum(np.nan_to_num(shuffled, nan=0.0), axis=0)
    new_close = np.where(valid, anchor * np.exp(walk), np.nan)

    fields = {"close": new_close}
    for name, offset in geometry.items():
        fields[name] = new_close * np.exp(_reorder(offset, src, dst, valid))
    fields["volume"] = _reorder(panel.volume.to_numpy(dtype=np.float64), src, dst, valid)

    index, columns = panel.close.index, panel.close.columns
    return Panel(
        open=pd.DataFrame(fields["open"], index=index, columns=columns),
        high=pd.DataFrame(fields["high"], index=index, columns=columns),
        low=pd.DataFrame(fields["low"], index=index, columns=columns),
        close=pd.DataFrame(fields["close"], index=index, columns=columns),
        volume=pd.DataFrame(fields["volume"], index=index, columns=columns),
        adj_factor=panel.adj_factor,
    )


def permute_series(series: pd.Series, order: np.ndarray) -> pd.Series:
    """Permute one price series with the same calendar shuffle as the panel.

    The benchmark has to move with the universe. Shuffling it independently
    would decouple the regime filter from the market it filters, which is a
    different — and much weaker — null hypothesis.
    """
    frame = series.to_frame(name="value").astype(float)
    single = Panel(
        open=frame,
        high=frame,
        low=frame,
        close=frame,
        volume=pd.DataFrame(1.0, index=frame.index, columns=frame.columns),
    )
    permuted = permute_panel(single, order)
    return pd.Series(
        permuted.close.to_numpy(dtype=np.float64)[:, 0], index=series.index, name=series.name
    )


@dataclass(slots=True)
class PermutationResult:
    """What the real pipeline scored, against what noise scores."""

    observed: float
    samples: list[float] = field(default_factory=list)

    @property
    def n(self) -> int:
        return len(self.samples)

    @property
    def n_better(self) -> int:
        """Permutations that matched or beat the real result."""
        return sum(1 for s in self.samples if s >= self.observed)

    @property
    def p_value(self) -> float:
        """``(1 + better) / (1 + n)``.

        The added one is not a fudge. A permutation test estimates a tail
        probability from a finite sample, and the unadjusted ratio can return
        exactly zero — a claim of impossibility that ``n`` draws cannot support.
        The correction keeps the test valid at its stated size.
        """
        if not self.samples:
            return 1.0
        return (1 + self.n_better) / (1 + self.n)

    @property
    def percentile(self) -> float:
        """Where the real result sits in the null distribution, 0-100."""
        if not self.samples:
            return 0.0
        return 100.0 * sum(1 for s in self.samples if s < self.observed) / self.n

    def significant_at(self, alpha: float = 0.05) -> bool:
        return self.p_value <= alpha

    def __str__(self) -> str:
        if not self.samples:
            return f"observed {self.observed:.4f}, no permutations run"
        array = np.asarray(self.samples, dtype=np.float64)
        return (
            f"observed {self.observed:.4f} vs null median {np.median(array):.4f} "
            f"(p95 {np.percentile(array, 95):.4f}, max {array.max():.4f}) — "
            f"p = {self.p_value:.4f} over {self.n} permutations"
        )


def permutation_test(
    observed: float,
    sample: Callable[[int], float],
    *,
    n_permutations: int = 200,
) -> PermutationResult:
    """Compare ``observed`` against ``n_permutations`` draws from ``sample``.

    ``sample`` receives the permutation number and returns the statistic on
    structure-free data. A draw that raises is dropped with a warning rather
    than aborting the run — one pathological synthetic panel out of hundreds
    should not cost the whole test — but a run that loses many draws is not
    reporting the p-value it claims, so the count is logged.
    """
    if n_permutations < 1:
        raise ValueError(f"n_permutations must be positive, got {n_permutations}")

    result = PermutationResult(observed=observed)
    for i in range(n_permutations):
        try:
            result.samples.append(sample(i))
        except Exception as exc:  # one bad draw must not end the test
            logger.warning("permutation {} failed and was dropped: {}", i, exc)

    if result.n < n_permutations:
        logger.warning(
            "{} of {} permutations completed — p-value is over {} draws, not {}",
            result.n,
            n_permutations,
            result.n,
            n_permutations,
        )
    return result


def panel_permutation_test(
    panel: Panel,
    statistic: Callable[[Panel, pd.Series | None], float],
    *,
    benchmark: pd.Series | None = None,
    n_permutations: int = 200,
    seed: int = 0,
    neutralise_drift: bool = False,
) -> PermutationResult:
    """Run ``statistic`` on the real panel, then on permuted copies of it.

    ``statistic`` must run the whole pipeline — that is the point of the test.
    Anything it computes outside the permuted data is invisible to the null and
    weakens the result accordingly.
    """
    observed = statistic(panel, benchmark)
    logger.info("observed statistic {:.4f}; running {} permutations", observed, n_permutations)

    rng = np.random.default_rng(seed)

    def sample(i: int) -> float:
        order = permutation_order(panel.n_bars, rng)
        value = statistic(
            permute_panel(panel, order, neutralise_drift=neutralise_drift),
            None if benchmark is None else permute_series(benchmark, order),
        )
        logger.debug("permutation {}: {:.4f}", i, value)
        return value

    return permutation_test(observed, sample, n_permutations=n_permutations)
