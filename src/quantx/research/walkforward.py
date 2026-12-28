"""Walk-forward analysis.

The gap in every book in the collection. A single backtest over one period tells
you what parameters would have worked *in hindsight*. Walk-forward asks the only
question that matters: **would parameters chosen using data available at the
time have worked on data that came after?**

The loop, per fold:

1. Choose parameters on the training window only.
2. Apply them, unchanged, to the test window that follows.
3. Roll forward and repeat.
4. Stitch the test windows into one continuous out-of-sample equity curve.

Only step 4's curve is evidence. In-sample scores are diagnostics.

**Purging and embargo.** ``purge`` drops bars immediately before the test window
from training, so parameters are not fitted on data whose effects run straight
into the test period. Purging is what does the work here.

``embargo`` — the bars immediately *after* a test window — is a **no-op for
strictly forward folds, and that is correct**, not an omission. It exists to
stop a test label from resolving into training data that comes *after* it, which
can only happen when a training block follows a test block. In a forward
walk-forward every training window ends before its own test window and every
earlier test window is further back still, so the embargo zone can never
intersect a training range.

It stops being a no-op under combinatorial purged cross-validation, where held-
out blocks are interleaved with training blocks and a training block genuinely
can sit after a test block. That needs a training set expressed as an index
array rather than a contiguous range, because the exclusion is a *hole*. Until
those folds exist, passing an embargo that would bite raises rather than
quietly doing something else.

.. warning::

   An earlier implementation applied the embargo by pushing ``train_start``
   past the previous test window entirely. On a 3,000-bar history with
   ``train_size=500, test_size=100, purge=10, embargo=10`` that produced **12
   folds instead of 24** — half the out-of-sample record silently missing —
   and shrank every training window after the first from 500 bars to **80**.
   Parameters were being chosen on 80 bars while the caller had asked for 500,
   with no warning. Both failures are now errors or warnings.

**Warm-up is not leakage.** A 200-day moving average on the first test bar needs
200 prior bars, and using them is correct — that is genuinely past data the
strategy would have had. The harness feeds ``warmup`` bars of context before each
test window and scores only the test region itself.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from loguru import logger

from quantx.research.engine import BacktestResult, run_backtest
from quantx.research.metrics import CRYPTO_PERIODS, sharpe
from quantx.research.selection import Params, ParamScore, select_plateau

__all__ = [
    "Fold",
    "WalkForwardResult",
    "make_folds",
    "sharpe_objective",
    "walk_forward",
]

#: ``(bars, **params) -> target_weight``
StrategyFn = Callable[..., pd.Series]

#: ``BacktestResult -> score``, higher is better
Objective = Callable[[BacktestResult], float]

#: ``candidates -> chosen``
Selector = Callable[[Sequence[ParamScore]], ParamScore]


@dataclass(frozen=True, slots=True)
class Fold:
    """One train/test split, as half-open index ranges."""

    index: int
    train_start: int
    train_end: int
    test_start: int
    test_end: int

    @property
    def n_train(self) -> int:
        return self.train_end - self.train_start

    @property
    def n_test(self) -> int:
        return self.test_end - self.test_start

    def __str__(self) -> str:
        return (
            f"fold {self.index}: train [{self.train_start}:{self.train_end}] "
            f"test [{self.test_start}:{self.test_end}]"
        )


def make_folds(
    n_bars: int,
    *,
    train_size: int,
    test_size: int,
    step: int | None = None,
    purge: int = 0,
    embargo: int = 0,
    anchored: bool = False,
) -> list[Fold]:
    """Build rolling train/test folds.

    ``anchored=True`` grows the training window from bar 0 each time (an
    expanding window); the default rolls a fixed-width window forward, which
    adapts faster to regime change but fits on less data.
    """
    if train_size < 1 or test_size < 1:
        raise ValueError(f"train_size and test_size must be >= 1, got {train_size}, {test_size}")
    if purge < 0 or embargo < 0:
        raise ValueError("purge and embargo must be >= 0")

    stride = step if step is not None else test_size
    if stride < 1:
        raise ValueError(f"step must be >= 1, got {stride}")

    folds: list[Fold] = []
    test_start = train_size + purge

    while test_start + test_size <= n_bars:
        train_end = test_start - purge
        train_start = 0 if anchored else max(0, train_end - train_size)

        if embargo and folds:
            # The embargo zone is the run of bars immediately *after* a previous
            # test window. In a strictly forward walk-forward the training window
            # always ends before the current test window, and every previous test
            # window is further back still, so the zone cannot overlap training —
            # see the module docstring for why this is a no-op here and where it
            # stops being one.
            zone_start = folds[-1].test_end
            zone_end = zone_start + embargo
            if train_start < zone_end and train_end > zone_start:
                raise ValueError(
                    f"fold {len(folds)}: the embargo after the previous test window "
                    f"[{zone_start}:{zone_end}] falls inside the training window "
                    f"[{train_start}:{train_end}]. A contiguous training range cannot "
                    "express the hole this needs. Use CPCV folds instead of widening "
                    "the window."
                )

        if train_end - train_start < 1:
            raise ValueError(
                f"fold {len(folds)}: training window [{train_start}:{train_end}] is empty "
                f"with train_size={train_size}, purge={purge}, embargo={embargo}"
            )

        if train_end - train_start < train_size and not anchored and train_start > 0:
            # Silently training on less data than asked for is how a walk-forward
            # comes to choose parameters on 80 bars while its caller believes it
            # used 500.
            logger.warning(
                "fold {} trains on {} bars, not the {} requested",
                len(folds),
                train_end - train_start,
                train_size,
            )

        folds.append(
            Fold(
                index=len(folds),
                train_start=train_start,
                train_end=train_end,
                test_start=test_start,
                test_end=test_start + test_size,
            )
        )
        test_start += stride

    return folds


def sharpe_objective(periods_per_year: int = CRYPTO_PERIODS) -> Objective:
    """Score by annualised Sharpe. The usual default."""

    def score(result: BacktestResult) -> float:
        value = sharpe(result.returns, periods_per_year)
        return value if np.isfinite(value) else -np.inf

    return score


@dataclass(slots=True)
class WalkForwardResult:
    folds: list[Fold] = field(default_factory=list)
    chosen: list[Params] = field(default_factory=list)
    in_sample: list[float] = field(default_factory=list)
    out_of_sample: list[BacktestResult] = field(default_factory=list)
    equity: pd.Series = field(default_factory=lambda: pd.Series(dtype="float64"))
    initial_equity: float = 0.0

    @property
    def n_folds(self) -> int:
        return len(self.folds)

    @property
    def total_return(self) -> float:
        """Out-of-sample only. The only return figure here that is evidence."""
        if self.equity.empty or self.initial_equity <= 0:
            return 0.0
        return float(self.equity.iloc[-1]) / self.initial_equity - 1.0

    @property
    def oos_returns(self) -> list[float]:
        return [r.total_return for r in self.out_of_sample]

    @property
    def consistency(self) -> float:
        """Fraction of folds that were profitable out of sample.

        More informative than the aggregate. One huge fold can carry a strategy
        that lost money in every other period, and that is not robustness.
        """
        if not self.out_of_sample:
            return 0.0
        return sum(1 for r in self.oos_returns if r > 0) / len(self.oos_returns)

    @property
    def parameter_stability(self) -> float:
        """Fraction of folds that chose the single most common parameter set.

        Parameters thrashing between folds means the optimiser is fitting noise,
        even when out-of-sample returns look acceptable.
        """
        if not self.chosen:
            return 0.0
        keys = [tuple(sorted(p.items())) for p in self.chosen]
        return max(keys.count(k) for k in set(keys)) / len(keys)

    def __str__(self) -> str:
        return (
            f"{self.n_folds} folds | OOS {self.total_return:+.2%} | "
            f"consistency {self.consistency:.0%} | "
            f"param stability {self.parameter_stability:.0%}"
        )


def walk_forward(
    bars: pd.DataFrame,
    strategy: StrategyFn,
    candidates: Sequence[Params],
    *,
    train_size: int,
    test_size: int,
    step: int | None = None,
    purge: int = 0,
    embargo: int = 0,
    warmup: int = 0,
    anchored: bool = False,
    objective: Objective | None = None,
    selector: Selector = select_plateau,
    initial_equity: float = 10_000.0,
    commission_rate: float = 0.001,
    slippage_rate: float = 0.0005,
) -> WalkForwardResult:
    """Run walk-forward analysis and return the stitched out-of-sample curve."""
    if not candidates:
        raise ValueError("no candidate parameter sets")

    score_fn = objective or sharpe_objective()
    folds = make_folds(
        len(bars),
        train_size=train_size,
        test_size=test_size,
        step=step,
        purge=purge,
        embargo=embargo,
        anchored=anchored,
    )
    if not folds:
        raise ValueError(
            f"no folds fit in {len(bars)} bars with train_size={train_size}, "
            f"test_size={test_size}, purge={purge}"
        )

    result = WalkForwardResult(folds=folds, initial_equity=initial_equity)
    stitched: list[pd.Series] = []
    equity = initial_equity

    for fold in folds:
        train = bars.iloc[fold.train_start : fold.train_end]

        scored: list[ParamScore] = []
        for params in candidates:
            weights = strategy(train, **params)
            trial = run_backtest(
                train,
                weights,
                initial_equity=initial_equity,
                commission_rate=commission_rate,
                slippage_rate=slippage_rate,
            )
            scored.append(ParamScore(params=params, score=score_fn(trial)))

        best = selector(scored)

        # Feed warm-up context so indicators are defined on the first test bar,
        # then score only the test region.
        context_start = max(0, fold.test_start - warmup)
        window = bars.iloc[context_start : fold.test_end]
        weights = strategy(window, **best.params)

        test = window.iloc[fold.test_start - context_start :]
        test_weights = weights.iloc[fold.test_start - context_start :]

        oos = run_backtest(
            test,
            test_weights,
            initial_equity=equity,
            commission_rate=commission_rate,
            slippage_rate=slippage_rate,
        )

        result.chosen.append(best.params)
        result.in_sample.append(best.score)
        result.out_of_sample.append(oos)
        stitched.append(oos.equity)
        equity = oos.final_equity

        logger.debug("{} | chose {} | OOS {:+.2%}", fold, best.params, oos.total_return)

    result.equity = pd.concat(stitched)
    result.equity = result.equity[~result.equity.index.duplicated(keep="last")]
    result.equity.name = "equity"
    return result
