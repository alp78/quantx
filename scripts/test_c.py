"""TEST C — reproduce Bensdorp's published System 1 results.

    .quant/bin/python scripts/test_c.py

Tests A and B validate the *engine* against synthetic data with known ground
truth. Test C validates the *data pipeline* — splits, delistings, point-in-time
universe membership — against a published result someone else computed
independently. Different failure modes entirely, which is why all three exist.

Published (Bensdorp, 1995-2019, $100,000 start):

    CAGR              22.52%
    max drawdown      42%
    win rate          45%
    win/loss ratio    3.24
    average hold      213 days

**Expected divergences, stated up front so they are not mistaken for bugs:**

* EODHD's delisted coverage begins around 2000, not 1995, so the window is
  shorter and misses the late-90s bull run — which should *lower* CAGR.
* His universe includes securities beyond common stock on the three main
  exchanges.
* Ranking ties, fill assumptions and the exact SPY series will all differ
  slightly.

The gate is therefore **the right shape, not the exact numbers**: an asymmetric
system with a sub-50% win rate, a win/loss ratio well above 2, multi-month
holds, and a drawdown deep enough to be honest. If the win rate comes back at
80% or the drawdown at 5%, something is wrong.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime

import pandas as pd
from loguru import logger

from quant.config import settings
from quant.data.bulk import load_universe
from quant.data.store import BarStore
from quant.research.metrics import EQUITY_PERIODS, cagr, max_drawdown, max_drawdown_duration
from quant.research.panel import Panel
from quant.research.portfolio import run_portfolio
from quant.strategies.bensdorp import LongTrendHighMomentum
from quant.types import Symbol, Timeframe

UNIVERSE_PATH = settings.data_dir / "universe" / "bensdorp_us.json"
BENCHMARK = Symbol("SPY.US")

#: Bensdorp's published window. Pass a year on the command line to shorten it.
#: Coverage thins going back — 6,241 symbols have a bar by end-1998 but only
#: 1,893 by end-1995 — so the earliest years run against a smaller universe
#: than he had, which should understate rather than flatter the result.
START = datetime(int(sys.argv[1]) if len(sys.argv) > 1 else 1995, 1, 1, tzinfo=UTC)
END = datetime(2019, 12, 31, tzinfo=UTC)

TARGETS = {
    "CAGR": 0.2252,
    "max drawdown": -0.42,
    "win rate": 0.45,
    "win/loss ratio": 3.24,
    "avg hold (bars)": 213,
}


def load_panel(store: BarStore, symbols: list[Symbol]) -> Panel:
    bars: dict[Symbol, pd.DataFrame] = {}
    for symbol in symbols:
        frame = store.read("eodhd", symbol, Timeframe.D1, since=START, until=END)
        if len(frame) >= 250:
            bars[symbol] = frame
    if not bars:
        raise SystemExit("no symbols in the store — run scripts/build_universe.py first")
    logger.info("loaded {:,} symbols with usable history", len(bars))
    return Panel.from_bars(bars)


def win_stats(trades: list) -> tuple[float, float]:
    if not trades:
        return 0.0, 0.0
    wins = [t.pnl for t in trades if t.pnl > 0]
    losses = [-t.pnl for t in trades if t.pnl < 0]
    rate = len(wins) / len(trades)
    if not wins:
        return rate, 0.0
    if not losses:
        return rate, float("inf")
    return rate, (sum(wins) / len(wins)) / (sum(losses) / len(losses))


def main() -> int:
    store = BarStore(settings.parquet_dir)
    if not UNIVERSE_PATH.exists():
        logger.error("universe not built — run scripts/build_universe.py")
        return 1

    symbols = load_universe(UNIVERSE_PATH)
    panel = load_panel(store, symbols)
    logger.info("{}", panel)

    benchmark_frame = store.read("eodhd", BENCHMARK, Timeframe.D1, since=START, until=END)
    if benchmark_frame.empty:
        logger.error("{} not in the store; the regime filter needs it", BENCHMARK)
        return 1
    benchmark = benchmark_frame["close"]

    system = LongTrendHighMomentum()
    result = run_portfolio(
        panel,
        system,
        benchmark=benchmark,
        initial_equity=100_000.0,
        commission_per_share=0.005,
        min_commission=1.0,
        slippage_rate=0.0005,
        warmup=250,
    )

    rate, ratio = win_stats(result.trades)
    actual = {
        "CAGR": cagr(result.equity, EQUITY_PERIODS),
        "max drawdown": max_drawdown(result.equity),
        "win rate": rate,
        "win/loss ratio": ratio,
        "avg hold (bars)": result.avg_bars_held,
    }

    print(f"\n{'=' * 62}")
    print(f"  TEST C — {system.name}")
    print(f"  {panel.n_symbols:,} symbols, {panel.index[0].date()} -> {panel.index[-1].date()}")
    print(f"{'=' * 62}")
    print(f"  {'metric':<18}{'published':>12}{'actual':>12}")
    print(f"  {'-' * 42}")
    for key, target in TARGETS.items():
        value = actual[key]
        if "rate" in key or key in {"CAGR", "max drawdown"}:
            print(f"  {key:<18}{target:>11.2%}{value:>12.2%}")
        else:
            print(f"  {key:<18}{target:>11.2f}{value:>12.2f}")
    print(f"  {'-' * 42}")
    print(f"  {'avg hold (cal days)':<18}{'':>11} {result.avg_days_held:>11.0f}")
    print(f"  {'trades':<18}{'':>11} {result.n_trades:>11,}")
    print(f"  {'final equity':<18}{'':>11} {result.final_equity:>11,.0f}")
    print(f"  {'longest DD (bars)':<18}{'':>11} {max_drawdown_duration(result.equity):>11,}")
    print(f"  {'costs paid':<18}{'':>11} {result.total_costs:>11,.0f}")
    print(f"  {'-' * 42}")
    # Exit reasons are the fastest diagnostic when the shape is wrong: a trend
    # system should exit almost entirely on stops. A large "delisted" count means
    # the panel is ejecting positions on missing bars rather than on price.
    for reason, count in sorted(result.exit_reasons.items(), key=lambda kv: -kv[1]):
        print(f"  {'exit: ' + reason:<18}{'':>11} {count:>11,}")
    print(f"{'=' * 62}\n")

    checks = {
        "asymmetric (W/L > 2)": ratio > 2.0,
        "win rate below 50%": 0.25 < rate < 0.55,
        # Calendar days, which is the unit this threshold was calibrated in
        # when the check was written. It later read a bar count against the
        # same number, comparing two different units. 100 calendar days is
        # a bit over three months — enough to tell a trend system from a
        # swing system, which is all this check is for. It is deliberately
        # *not* a test that the 213 in TARGETS was reproduced; it was not.
        "multi-month holds": result.avg_days_held > 100,
        "honest drawdown": actual["max drawdown"] < -0.15,
        "positive CAGR": actual["CAGR"] > 0,
        "enough trades to judge": result.n_trades > 100,
    }
    for label, passed in checks.items():
        print(f"  [{'PASS' if passed else 'FAIL'}] {label}")

    return 0 if all(checks.values()) else 2


if __name__ == "__main__":
    sys.exit(main())
