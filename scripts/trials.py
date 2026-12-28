"""How many times did we look, and does the best result survive it?

    .venv/bin/python scripts/trials.py
    .venv/bin/python scripts/trials.py --system 4 --years 24
    .venv/bin/python scripts/trials.py --kind '' --statistic cagr

Every backtest is a draw. Keep the best of N draws and the winner is flattered
by exactly the amount that N is large — that is selection, not edge, and it is
invisible from inside the result. ``deflated_sharpe`` corrects for it, but only
if it is told the true N, and the true N is the one number a researcher is
structurally unable to recall.

:mod:`quantx.research.trials` counts it off disk instead, out of the run store
that ``RunStore.save`` has been filling all along. Read the module docstring for
what counts as a trial and — importantly — what this still cannot see.

**The number to look at is the last one.** ``DSR`` is the probability that the
best stored result reflects a real edge rather than the best of N coin flips.
Below about 0.95 it is not distinguishable from noise, and the correct response
is to stop tuning, not to run one more sweep.
"""

from __future__ import annotations

import argparse
import sys

from quantx.config import settings
from quantx.research.metrics import EQUITY_PERIODS
from quantx.research.runs import RunStore
from quantx.research.trials import DEFAULT_STATISTIC, census

#: Below this, the result is not distinguishable from selection. López de Prado's
#: conventional threshold, and deliberately not softened.
CONFIDENT = 0.95

#: Return-distribution shape assumed when deflating.
#:
#: Not the normal defaults, because a trend system is not normal and pretending
#: it is makes every result look better than it is. Negative skew (many small
#: losses, few large gains — the profile a trailing stop produces) and fat tails
#: both widen the Sharpe estimator's standard error.
SKEW = -0.5
KURTOSIS = 6.0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--kind",
        default="backtest",
        help="run kind to count; empty string counts every kind",
    )
    parser.add_argument("--statistic", default=DEFAULT_STATISTIC, help="metric to rank on")
    parser.add_argument("--system", default=None, help="only runs whose params say this system")
    parser.add_argument(
        "--years",
        type=float,
        default=24.0,
        help="length of the evaluation window, for the significance test",
    )
    parser.add_argument(
        "--observed", type=float, default=None, help="score to deflate (default: best)"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    store = RunStore(settings.state_dir / "runs")
    found = census(
        store,
        kind=args.kind or None,
        statistic=args.statistic,
        system=args.system,
    )

    if not found.n:
        print(
            f"\n  No scored runs under {store.root}."
            f"\n  Nothing has been saved with a {args.statistic!r} metric, so there is no"
            "\n  trial count to correct for — and no stored result to correct.\n"
        )
        return 0

    print(f"\n  Trials counted from {store.root}  (a floor — see quantx.research.trials)\n")
    for trial in found.trials:
        flag = "" if trial.reproducible else "  [dirty tree — not reproducible]"
        print(f"    {trial.score:>7.4f}  {trial.commit[:8]}  {trial.label}{flag}")

    observations = int(args.years * EQUITY_PERIODS)
    probability = found.deflate(
        args.observed, n_observations=observations, skew=SKEW, kurtosis=KURTOSIS
    )
    best = found.best
    observed = args.observed if args.observed is not None else (best.score if best else 0.0)

    print(f"\n  trials (n)          {found.n}")
    if found.unscored:
        print(f"  unscored runs       {found.unscored}  (counted nowhere — the floor is lower)")
    print(f"  score variance      {found.score_variance:.4f}")
    print(f"  E[max | no edge]    {found.expected_max:.4f}   best of {found.n} with nothing there")
    print(f"  observed            {observed:.4f}")
    print(f"  DSR                 {probability:.4f}   over {observations:,} observations\n")

    if observed <= found.expected_max:
        print(
            "  VERDICT: the best stored result does not clear what pure noise reaches"
            f"\n  in {found.n} attempts. On this evidence there is nothing here — and running"
            "\n  more variants raises the bar rather than lowering it.\n"
        )
    elif probability < CONFIDENT:
        print(
            f"  VERDICT: not distinguishable from selection. DSR {probability:.3f} is below"
            f"\n  {CONFIDENT}. The result may still be real; this evidence does not show it."
            "\n  More trials will not help. A longer sample, or scripts/permutation_test.py,"
            "\n  is what would.\n"
        )
    else:
        print(
            f"  VERDICT: survives the trial count. DSR {probability:.3f} at n={found.n}."
            "\n  This says the result is not merely the best of the sweep. It says nothing"
            "\n  about costs, capacity, or whether the regime holds.\n"
        )
        if probability >= 0.9999:
            print(
                "  Note: DSR saturates. A strong score over a long sample returns exactly"
                f"\n  1.0, so at n={found.n} this is close to unearned — it means 'not yet"
                "\n  eroded by selection', not 'proven'. The number starts to bite in the"
                "\n  hundreds of trials, which is where an automated search would put it.\n"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
