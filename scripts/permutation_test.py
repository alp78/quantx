"""Is there anything here at all?

    .quant/bin/python scripts/permutation_test.py --symbols 400 --permutations 100
    .quant/bin/python scripts/permutation_test.py --system 4 --statistic sharpe

Runs the whole pipeline on the real panel, then on panels whose returns have
been shuffled — same distributions, same listing windows, same cross-sectional
co-movement, no trend. If the real result is not clearly outside that
distribution, the system has not demonstrated an edge.

See :mod:`quant.research.permutation` for what the null preserves and destroys,
and why permuting every symbol on one shared calendar is the correct null for a
cross-sectional trend system.

**This is expensive.** Each permutation is a full backtest, so the full
13,886-symbol universe is not the place to start. ``--symbols`` takes a
deterministic random subsample; the observed and permuted runs use the *same*
subsample, so the comparison is valid even though the subsample is not the
production universe. Start at a few hundred symbols and a hundred permutations,
and scale up once the shape is clear.

A p-value here is a floor on plausibility, not a green light. Passing means the
result is not obviously noise; it says nothing about whether the edge survives
costs, capacity, or the next decade.
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from loguru import logger

from quant.config import settings
from quant.data.bulk import load_universe
from quant.data.store import BarStore
from quant.research.metrics import EQUITY_PERIODS, cagr, sharpe
from quant.research.panel import Panel
from quant.research.permutation import PermutationResult, panel_permutation_test
from quant.research.portfolio import run_portfolio
from quant.research.runs import RunStore
from quant.strategies.bensdorp import LongTrendHighMomentum, LongTrendLowVolatility
from quant.strategies.targets import StopPolicy
from quant.types import Symbol, Timeframe

UNIVERSE_PATH = settings.data_dir / "universe" / "bensdorp_us.json"
BENCHMARK = Symbol("SPY.US")
END = datetime(2019, 12, 31, tzinfo=UTC)
WARMUP = 250
INITIAL_EQUITY = 100_000.0

BUILDERS = {"1": LongTrendHighMomentum, "4": LongTrendLowVolatility}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--system", choices=sorted(BUILDERS), default="1")
    parser.add_argument("--permutations", type=int, default=100)
    parser.add_argument(
        "--symbols",
        type=int,
        default=400,
        help="deterministic random subsample of the universe. 0 uses all of it, which takes hours.",
    )
    parser.add_argument("--start", type=int, default=1995)
    parser.add_argument("--statistic", choices=("cagr", "sharpe"), default="cagr")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument(
        "--stop-policy",
        choices=[s.value for s in StopPolicy],
        default=StopPolicy.RESTING.value,
        help="must match the policy you intend to trade. A test run under a "
        "policy you will not use measures a different system.",
    )
    parser.add_argument(
        "--neutralise-drift",
        action="store_true",
        help="give every symbol the pooled mean return in the null. Without it "
        "the permuted panel keeps each symbol's whole-period drift, which a "
        "cross-sectional ranker can still select on — a look-ahead advantage "
        "the null gets and the strategy does not.",
    )
    parser.add_argument(
        "--alpha", type=float, default=0.05, help="significance level for the exit code"
    )
    parser.add_argument(
        "--save",
        action="store_true",
        help="record the result in the run store. A twenty-minute test that "
        "exists only in a scrollback buffer has to be re-run to be re-read.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    start = datetime(args.start, 1, 1, tzinfo=UTC)

    store = BarStore(settings.parquet_dir)
    if not UNIVERSE_PATH.exists():
        logger.error("universe not built — run scripts/build_universe.py")
        return 1

    universe = load_universe(UNIVERSE_PATH)
    if args.symbols > 0 and args.symbols < len(universe):
        picker = np.random.default_rng(args.seed)
        chosen = picker.choice(len(universe), size=args.symbols, replace=False)
        universe = [universe[int(i)] for i in sorted(chosen)]
        logger.info("subsampled {} symbols with seed {}", len(universe), args.seed)

    bars: dict[Symbol, pd.DataFrame] = {}
    for symbol in universe:
        frame = store.read("eodhd", symbol, Timeframe.D1, since=start, until=END)
        if len(frame) >= 250:
            bars[symbol] = frame
    if not bars:
        raise SystemExit("no symbols in the store — run scripts/build_universe.py first")

    panel = Panel.from_bars(bars)
    logger.info("{}", panel)

    frame = store.read("eodhd", BENCHMARK, Timeframe.D1, since=start, until=END)
    if frame.empty:
        logger.error("{} not in the store; the regime filter needs it", BENCHMARK)
        return 1

    build = BUILDERS[args.system]

    def statistic(p: Panel, benchmark: pd.Series | None) -> float:
        result = run_portfolio(
            p,
            build(),
            benchmark=benchmark,
            initial_equity=INITIAL_EQUITY,
            warmup=WARMUP,
            stop_policy=StopPolicy(args.stop_policy),
        )
        if args.statistic == "sharpe":
            return sharpe(result.returns, EQUITY_PERIODS)
        return cagr(result.equity, EQUITY_PERIODS)

    outcome = panel_permutation_test(
        panel,
        statistic,
        benchmark=frame["close"],
        n_permutations=args.permutations,
        seed=args.seed,
        neutralise_drift=args.neutralise_drift,
    )

    if args.save:
        save_run(outcome, panel, args)
    return report(outcome, panel, args)


def save_run(outcome: PermutationResult, panel: Panel, args: argparse.Namespace) -> None:
    """Record the test alongside the code it was run against.

    ``n_permutations`` is a parameter rather than a metric on purpose: a
    40-permutation run and a 200-permutation run of the same system are
    different experiments, because the second can report a p-value the first
    cannot represent. Merging them under one id would let a coarse early result
    overwrite a finer later one.
    """
    samples = np.asarray(outcome.samples, dtype=np.float64)
    RunStore(settings.state_dir / "runs").save(
        "permutation",
        f"System {args.system} {args.statistic} — "
        f"{'drift-neutral' if args.neutralise_drift else 'drift-preserving'}, {args.stop_policy}",
        {
            "system": args.system,
            "statistic": args.statistic,
            "neutralise_drift": bool(args.neutralise_drift),
            "stop_policy": args.stop_policy,
            "permutations": args.permutations,
            "symbols_requested": args.symbols,
            "seed": args.seed,
            "start": args.start,
            "end": END.year,
        },
        {
            "observed": outcome.observed,
            "p_value": outcome.p_value,
            "percentile": outcome.percentile,
            "n_better": outcome.n_better,
            "n_permutations": outcome.n,
            "symbols": panel.n_symbols,
            "bars": panel.n_bars,
            "null_median": float(np.median(samples)) if samples.size else 0.0,
            "null_mean": float(samples.mean()) if samples.size else 0.0,
            "null_p95": float(np.percentile(samples, 95)) if samples.size else 0.0,
            "null_max": float(samples.max()) if samples.size else 0.0,
        },
    )


def report(outcome: PermutationResult, panel: Panel, args: argparse.Namespace) -> int:
    samples = np.asarray(outcome.samples, dtype=np.float64)
    print(f"\n{'=' * 62}")
    null = "drift-neutral" if args.neutralise_drift else "drift-preserving"
    print(f"  PERMUTATION TEST — System {args.system}, {args.statistic}, {null} null")
    print(f"  stop policy: {args.stop_policy}")
    print(f"{'=' * 62}")
    print(f"  symbols            {panel.n_symbols:>12,}")
    print(f"  bars               {panel.n_bars:>12,}")
    print(f"  permutations       {outcome.n:>12,}")
    print(f"  {'-' * 42}")
    print(f"  observed           {outcome.observed:>12.4f}")
    if outcome.n:
        print(f"  null median        {float(np.median(samples)):>12.4f}")
        print(f"  null mean          {float(samples.mean()):>12.4f}")
        print(f"  null 95th pct      {float(np.percentile(samples, 95)):>12.4f}")
        print(f"  null max           {float(samples.max()):>12.4f}")
    print(f"  {'-' * 42}")
    print(f"  percentile         {outcome.percentile:>11.1f}%")
    print(f"  beat or matched    {outcome.n_better:>12,}")
    print(f"  p-value            {outcome.p_value:>12.4f}")
    print(f"{'=' * 62}")

    passed = outcome.significant_at(args.alpha)
    print(f"\n  [{'PASS' if passed else 'FAIL'}] p <= {args.alpha}")
    if not passed:
        print(
            "\n  The real result sits inside the noise distribution. Either there is"
            "\n  no edge, or the subsample is too small to show one — rerun with more"
            "\n  symbols before concluding anything.\n"
        )
    elif outcome.n < 1000:
        print(
            f"\n  {outcome.n} permutations bounds the smallest reportable p-value at"
            f"\n  {1 / (1 + outcome.n):.4f}. Run 1,000+ before quoting a smaller one.\n"
        )
    return 0 if passed else 2


if __name__ == "__main__":
    sys.exit(main())
