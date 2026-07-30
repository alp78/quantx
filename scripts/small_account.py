"""Does this system still work with $200 in it?

    .quant/bin/python scripts/small_account.py
    .quant/bin/python scripts/small_account.py --save
    .quant/bin/python scripts/small_account.py --equity 1000

Every backtest in this project so far has run at $100,000 with whole-share lots
and Interactive Brokers' commission schedule, because those are Bensdorp's
stated assumptions and reproducing his numbers required them. **None of that
describes the account being traded.**

Three things change together at $200, and they do not change independently:

1. **Lot size.** Ten slots of a $200 book is $20 a position. Whole-share sizing
   floors every candidate above $20 a share to zero, so the system places no
   orders at all. Fractional lots are not an optimisation here, they are the
   difference between trading and not.

2. **Commission.** Bensdorp assumes $0.005 a share with a **$1 minimum**. On a
   $20 position that minimum is 5% each way — a 10% round trip before the
   market moves. Carrying that assumption to a small account would show the
   strategy destroying the account, and it would be an artefact of the wrong
   venue: Alpaca charges nothing on equities.

3. **Slippage matters more.** Costs scale with turnover, not with account size,
   so the same percentage slippage bites the same. What changes is that there
   is no commission left to dominate it, so slippage becomes the whole cost
   model — which is why it is swept here rather than assumed.

The comparison this prints is therefore *not* like-for-like, and it should not
be read as "the small account does better/worse". It is two different venues.
The question it answers is narrower and more useful: **at $200 on Alpaca's cost
structure, is there anything left?**
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from loguru import logger

from quant.config import settings
from quant.data.bulk import load_universe
from quant.data.store import BarStore
from quant.research.metrics import EQUITY_PERIODS, cagr, max_drawdown, sharpe
from quant.research.panel import Panel
from quant.research.portfolio import PortfolioResult, run_portfolio
from quant.research.runs import RunStore
from quant.research.tax import assess_safe_harbour
from quant.run_cycle import FRACTIONAL_LOT, TRADED_SYSTEM
from quant.strategies.bensdorp import LongTrendHighMomentum, LongTrendLowVolatility
from quant.strategies.targets import StopPolicy
from quant.types import Symbol, Timeframe

BUILDERS = {"1": LongTrendHighMomentum, "4": LongTrendLowVolatility}
UNIVERSE_PATH = settings.data_dir / "universe" / "bensdorp_us.json"
BENCHMARK = Symbol("SPY.US")
WARMUP = 250

#: Alpaca charges no commission on US equities. Regulatory fees on sales are
#: billed monthly rather than per fill, and at this size they are pennies a
#: year — modelling them as zero is closer to the truth than inventing a
#: per-trade number.
ALPACA_COMMISSION_PER_SHARE = 0.0
ALPACA_MIN_COMMISSION = 0.0

#: Bensdorp's stated assumption: Interactive Brokers' tiered schedule.
IBKR_COMMISSION_PER_SHARE = 0.005
IBKR_MIN_COMMISSION = 1.0

#: Slippage is the entire cost model once commission is zero, so it is swept
#: rather than assumed. 5bp is the project's existing figure; 10bp is a fair
#: guess for retail marketable orders; 25bp is what thin names cost.
SLIPPAGE_SWEEP = (0.0005, 0.0010, 0.0025)


@dataclass(frozen=True, slots=True)
class Scenario:
    label: str
    equity: float
    lot_size: float
    commission_per_share: float
    min_commission: float
    slippage_rate: float


def measure(result: PortfolioResult) -> dict[str, float]:
    drawdown = max_drawdown(result.equity)
    grown = cagr(result.equity, EQUITY_PERIODS)
    harbour = assess_safe_harbour(result.trades, result.equity)
    return {
        "cagr": grown,
        "max_drawdown": drawdown,
        "mar": grown / abs(drawdown) if drawdown < 0 else 0.0,
        "sharpe": sharpe(result.returns, EQUITY_PERIODS),
        "volatility": float(result.equity.pct_change().dropna().std() * np.sqrt(EQUITY_PERIODS)),
        "final_equity": result.final_equity,
        "n_trades": float(result.n_trades),
        "total_costs": result.total_costs,
        "cost_share_of_final": (
            result.total_costs / result.final_equity if result.final_equity > 0 else 0.0
        ),
        "turnover_worst": harbour.worst_turnover,
        "held_to_term": harbour.held_to_term,
    }


def run(panel: Panel, benchmark: pd.Series, system: str, scenario: Scenario) -> PortfolioResult:
    return run_portfolio(
        panel,
        BUILDERS[system](),
        benchmark=benchmark,
        initial_equity=scenario.equity,
        commission_per_share=scenario.commission_per_share,
        min_commission=scenario.min_commission,
        slippage_rate=scenario.slippage_rate,
        warmup=WARMUP,
        lot_size=scenario.lot_size,
        stop_policy=StopPolicy.EVALUATED,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--system", choices=sorted(BUILDERS), default=TRADED_SYSTEM)
    parser.add_argument("--equity", type=float, default=200.0)
    parser.add_argument("--start", type=int, default=1995)
    parser.add_argument("--save", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    start = datetime(args.start, 1, 1, tzinfo=UTC)
    end = datetime(2019, 12, 31, tzinfo=UTC)

    store = BarStore(settings.parquet_dir)
    bars: dict[Symbol, pd.DataFrame] = {}
    for symbol in load_universe(UNIVERSE_PATH):
        frame = store.read("eodhd", symbol, Timeframe.D1, since=start, until=end)
        if len(frame) >= WARMUP:
            bars[symbol] = frame
    if not bars:
        raise SystemExit("no symbols in the store — run scripts/build_universe.py first")

    panel = Panel.from_bars(bars)
    logger.info("{}", panel)
    benchmark = store.read("eodhd", BENCHMARK, Timeframe.D1, since=start, until=end)["close"]

    scenarios = [
        Scenario(
            label="$100k, whole shares, IBKR costs",
            equity=100_000.0,
            lot_size=1.0,
            commission_per_share=IBKR_COMMISSION_PER_SHARE,
            min_commission=IBKR_MIN_COMMISSION,
            slippage_rate=0.0005,
        )
    ]
    scenarios += [
        Scenario(
            label=f"${args.equity:,.0f}, fractional, Alpaca, {bps * 10_000:.0f}bp slip",
            equity=args.equity,
            lot_size=FRACTIONAL_LOT,
            commission_per_share=ALPACA_COMMISSION_PER_SHARE,
            min_commission=ALPACA_MIN_COMMISSION,
            slippage_rate=bps,
        )
        for bps in SLIPPAGE_SWEEP
    ]

    runs = RunStore(settings.state_dir / "runs")
    rows: list[tuple[Scenario, dict[str, float]]] = []
    for scenario in scenarios:
        logger.info("running {}", scenario.label)
        result = run(panel, benchmark, args.system, scenario)
        metrics = measure(result)
        rows.append((scenario, metrics))
        if args.save:
            runs.save(
                "small_account",
                f"System {args.system} — {scenario.label}",
                {
                    "system": args.system,
                    "equity": scenario.equity,
                    "lot_size": scenario.lot_size,
                    "commission_per_share": scenario.commission_per_share,
                    "min_commission": scenario.min_commission,
                    "slippage_rate": scenario.slippage_rate,
                    "start": args.start,
                    "end": end.year,
                    "symbols": panel.n_symbols,
                },
                metrics,
                equity=result.equity,
                trades=result.trades,
            )

    report(rows, args)
    return 0


def report(rows: list[tuple[Scenario, dict[str, float]]], args: argparse.Namespace) -> None:
    print(f"\n{'=' * 86}")
    print(f"  SYSTEM {args.system} AT A SMALL ACCOUNT SIZE")
    print(f"{'=' * 86}")
    print(f"  {'scenario':<40}{'CAGR':>9}{'maxDD':>9}{'MAR':>7}{'Sharpe':>8}{'costs%':>9}")
    print(f"  {'-' * 82}")
    for scenario, m in rows:
        print(
            f"  {scenario.label:<40}{m['cagr']:>8.2%}{m['max_drawdown']:>9.2%}"
            f"{m['mar']:>7.2f}{m['sharpe']:>8.2f}{m['cost_share_of_final']:>8.1%}"
        )
    print(f"  {'-' * 82}")
    for scenario, m in rows:
        print(
            f"  {scenario.label:<40}{m['n_trades']:>8,.0f} trades, "
            f"final {m['final_equity']:>12,.2f}, costs {m['total_costs']:>10,.2f}"
        )
    print(f"{'=' * 86}")
    print(
        "\n  The first row is a different venue, not a baseline to beat: IBKR's $1\n"
        "  minimum commission is 5% of a $20 position each way, and carrying it to\n"
        "  a small account would show a ruin that is an artefact of the wrong fee\n"
        "  schedule. The question here is only whether anything survives at $200 on\n"
        "  Alpaca's costs, and how hard it leans on the slippage assumption.\n"
    )


if __name__ == "__main__":
    sys.exit(main())
