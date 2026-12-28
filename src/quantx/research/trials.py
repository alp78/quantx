"""How many times you looked, counted rather than remembered.

:func:`~quantx.research.selection.deflated_sharpe` needs ``n_trials``, and until
now that argument was supplied by hand. It is the one input nobody estimates
honestly: the count that matters includes the sweeps that went nowhere, the
variant tried and abandoned before lunch, and the backtest re-run after a
parameter was "obviously" wrong. Those are exactly the ones that do not come to
mind six months later, and every one of them omitted makes the surviving result
look better than it is.

So this counts them off disk. :class:`~quantx.research.runs.RunStore` already
records every experiment under a digest of its parameters, and already appends
to a per-run ``history.jsonl`` on each save. That is a trial ledger — it simply
was not being read as one.

**What counts as a trial.** One evaluation of one configuration against the
data. Concretely, a distinct ``(run_id, commit)`` pair:

* Different ``run_id`` means different parameters, which is plainly a new trial.
* The *same* parameters re-run at a **different commit** is also a new trial,
  and this is the part that is easy to argue away. Changing the ranker and
  re-running is another draw from the same distribution — the configuration was
  scored again, against the same data, and the better of the two numbers is the
  one that will get quoted. Selection does not care that you called it a bug fix.
* The same parameters re-run at the *same* commit is not a trial. It is the same
  experiment producing the same number, and counting it would penalise a
  re-run after a crash.

**What this cannot see.** A backtest run in a notebook and never saved is
invisible here, and so is a parameter dismissed by eye from a chart. The count
is therefore a **floor**, and :attr:`TrialCensus.n` should be read as "at least
this many". That is still strictly better than the number in your head, which is
a floor of one.

**Why the variance matters as much as the count.**
``expected_max_sharpe`` scales with the square root of ``sharpe_variance``, and
its own docstring warns that the 1.0 default is far wider than a real sweep —
wide enough to make the benchmark unbeatable and the whole exercise
self-defeating. Measured across the trials actually run, the number is real.
``docs/LANDSCAPE.md`` flags this as the outstanding gap; this closes it.
"""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from loguru import logger

from quantx.research.runs import RunRecord, RunStore
from quantx.research.selection import deflated_sharpe, expected_max_sharpe

__all__ = ["Trial", "TrialCensus", "census"]

#: The statistic trials are ranked and deflated on, unless told otherwise.
DEFAULT_STATISTIC = "sharpe"


@dataclass(frozen=True, slots=True)
class Trial:
    """One scored evaluation of one configuration."""

    run_id: str
    kind: str
    label: str
    commit: str
    score: float
    created_at: datetime
    reproducible: bool
    params: dict[str, Any]

    @property
    def key(self) -> tuple[str, str]:
        """What makes this a distinct look at the data. See the module docstring."""
        return (self.run_id, self.commit)


@dataclass(frozen=True, slots=True)
class TrialCensus:
    """The trials found, and what they do to a result's significance."""

    statistic: str
    trials: tuple[Trial, ...]
    unscored: int
    """Runs of the right kind that recorded no value for :attr:`statistic`.

    Reported rather than dropped quietly. A large number here means the census
    is counting a different population from the one you actually selected on,
    which would make :attr:`n` an undercount in a way no amount of arithmetic
    downstream can detect.
    """

    @property
    def n(self) -> int:
        """Distinct trials. A **floor** — see the module docstring."""
        return len(self.trials)

    @property
    def best(self) -> Trial | None:
        return max(self.trials, key=lambda t: t.score, default=None)

    @property
    def score_variance(self) -> float:
        """Cross-sectional variance of the trial scores.

        Zero when fewer than two trials exist, which makes ``expected_max``
        collapse to zero and the deflation a no-op — the honest answer when
        there is no sweep to measure the spread of.
        """
        if len(self.trials) < 2:
            return 0.0
        return statistics.variance([t.score for t in self.trials])

    @property
    def expected_max(self) -> float:
        """The score a *no-edge* strategy is expected to reach as the best of
        :attr:`n` attempts. What a real result has to clear to mean anything."""
        return expected_max_sharpe(max(self.n, 1), sharpe_variance=self.score_variance)

    def deflate(
        self,
        observed: float | None = None,
        *,
        n_observations: int,
        skew: float = 0.0,
        kurtosis: float = 3.0,
    ) -> float:
        """Probability the observed score is edge rather than selection.

        ``observed`` defaults to :attr:`best`, which is the number this is
        almost always asked about — the result you kept.

        ``skew`` and ``kurtosis`` are of the *return* distribution, and leaving
        them at the normal defaults flatters a trend system: negative skew and
        fat tails both make a given Sharpe less impressive, and that is the
        profile of every strategy in this repo.
        """
        if observed is None:
            top = self.best
            if top is None:
                return 0.0
            observed = top.score
        return deflated_sharpe(
            observed,
            n_trials=max(self.n, 1),
            n_observations=n_observations,
            skew=skew,
            kurtosis=kurtosis,
            sharpe_variance=self.score_variance,
        )


def _scored(record: RunRecord, statistic: str) -> Trial | None:
    value = record.metrics.get(statistic)
    if value is None:
        return None
    return Trial(
        run_id=record.run_id,
        kind=record.kind,
        label=record.label,
        commit=record.provenance.commit,
        score=float(value),
        created_at=record.created_at,
        reproducible=record.provenance.reproducible,
        params=dict(record.params),
    )


def _matches(record: RunRecord, system: str | None) -> bool:
    if system is None:
        return True
    return str(record.params.get("system", "")) == str(system)


def census(
    store: RunStore,
    *,
    kind: str | None = "backtest",
    statistic: str = DEFAULT_STATISTIC,
    system: str | None = None,
) -> TrialCensus:
    """Count the distinct looks at the data recorded in ``store``.

    ``kind`` defaults to backtests because those are what gets selected on. Pass
    ``None`` to count everything, which is the right call if a permutation or
    correlation run ever influenced a decision to keep a configuration.

    Reads ``history.jsonl`` as well as the current record, because the history
    is where the re-runs live — and a re-run under changed code is the trial
    most likely to be forgotten and least likely to be innocent.
    """
    seen: dict[tuple[str, str], Trial] = {}
    unscored = 0

    for record in store.records(kind=kind):
        if not _matches(record, system):
            continue
        # Oldest first, so the earliest evaluation of a given (run_id, commit)
        # is the one kept — the number that was actually acted on, before any
        # later re-run overwrote the current record with a tidier one.
        entries: Sequence[RunRecord] = store.history(record.run_id) or [record]
        for entry in entries:
            if not _matches(entry, system):
                continue
            trial = _scored(entry, statistic)
            if trial is None:
                unscored += 1
                continue
            seen.setdefault(trial.key, trial)

    if unscored:
        logger.warning(
            "trial census: {} run(s) recorded no {!r} — the count is a floor by that much more",
            unscored,
            statistic,
        )

    trials = tuple(sorted(seen.values(), key=lambda t: t.created_at))
    return TrialCensus(statistic=statistic, trials=trials, unscored=unscored)
