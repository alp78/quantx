"""Are Systems 1 and 4 actually two systems?

    .quant/bin/python scripts/correlation.py
    .quant/bin/python scripts/correlation.py 2000        # from a later start

Both are long-only US equity trend systems on the same universe with the same
regime filter. Budgeting risk between them assumes they are distinct bets. If
they are not, a 50/50 split is a 100% allocation to one bet paying two sets of
costs — and the max-drawdown limit chosen for one of them was chosen for a
number that does not mean what it appears to.

This measures it four ways, because a single correlation number hides the thing
that matters:

1. **Daily return correlation** — the conventional figure, and the noisiest.
2. **Monthly return correlation** — the horizon allocation decisions live at.
   Daily correlation is depressed by non-overlapping entry timing, which is not
   diversification; it is latency.
3. **Position overlap** — the fraction of position-days spent in a symbol the
   other system also holds. Two systems can show modest return correlation while
   holding the same book, if they enter and exit at different moments.
4. **Diversification ratio** — the volatility of an equal-weight blend against
   the weighted average of the two volatilities. This is the only one that
   answers the actual question. 1.00 means the blend is exactly as volatile as
   its parts and diversification bought nothing.

The verdict threshold is 0.7 on monthly correlation: above it, treat the two as
one cluster and allocate to the cluster, per the multi-strategy grouping
argument in ``docs/LANDSCAPE.md`` §5.4.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime

import numpy as np
import pandas as pd
from loguru import logger

from quant.config import settings
from quant.data.bulk import load_universe
from quant.data.store import BarStore
from quant.research.metrics import EQUITY_PERIODS, cagr, max_drawdown
from quant.research.panel import Panel
from quant.research.portfolio import PortfolioResult, run_portfolio
from quant.research.runs import RunStore
from quant.research.tax import SAFE_HARBOUR_TURNOVER, annual_turnover, assess_safe_harbour
from quant.strategies.bensdorp import LongTrendHighMomentum, LongTrendLowVolatility
from quant.strategies.targets import StopPolicy
from quant.types import Symbol, Timeframe

UNIVERSE_PATH = settings.data_dir / "universe" / "bensdorp_us.json"
BENCHMARK = Symbol("SPY.US")
END = datetime(2019, 12, 31, tzinfo=UTC)
WARMUP = 250
INITIAL_EQUITY = 100_000.0

#: Above this, the two systems are one cluster and should be budgeted as one.
CLUSTER_THRESHOLD = 0.7


def position_days(result: PortfolioResult) -> pd.Series:
    """Symbol held on each bar, one row per (bar, symbol) held.

    Built from trades rather than tracked in the engine so that this stays a
    read-only analysis of an existing result.
    """
    rows: list[tuple[int, str]] = []
    for trade in result.trades:
        rows.extend((bar, str(trade.symbol)) for bar in range(trade.entry_bar, trade.exit_bar))
    if not rows:
        return pd.Series(dtype=str)
    frame = pd.DataFrame(rows, columns=["bar", "symbol"])
    return frame.set_index("bar")["symbol"]


def overlap(a: PortfolioResult, b: PortfolioResult) -> float:
    """Fraction of A's position-days spent in a symbol B also held that day."""
    held_a, held_b = position_days(a), position_days(b)
    if held_a.empty or held_b.empty:
        return 0.0

    by_bar_b: dict[int, set[str]] = {}
    for bar, symbol in held_b.items():
        by_bar_b.setdefault(int(bar), set()).add(symbol)

    shared = sum(1 for bar, symbol in held_a.items() if symbol in by_bar_b.get(int(bar), ()))
    return shared / len(held_a)


def diversification_ratio(ret_a: pd.Series, ret_b: pd.Series) -> tuple[float, float, float, float]:
    """Volatilities of A, B, an equal-weight blend, and the ratio.

    The ratio is the weighted-average volatility over the blend's volatility.
    1.00 means the blend is exactly as volatile as its components and combining
    them achieved nothing; higher is genuine diversification.
    """
    blend = 0.5 * ret_a + 0.5 * ret_b
    vol_a = float(ret_a.std() * np.sqrt(EQUITY_PERIODS))
    vol_b = float(ret_b.std() * np.sqrt(EQUITY_PERIODS))
    vol_blend = float(blend.std() * np.sqrt(EQUITY_PERIODS))
    weighted = 0.5 * vol_a + 0.5 * vol_b
    ratio = weighted / vol_blend if vol_blend > 0 else 0.0
    return vol_a, vol_b, vol_blend, ratio


def equal_risk_weights(vol_a: float, vol_b: float) -> tuple[float, float]:
    """Weights giving each system the same contribution to portfolio variance.

    For **two** assets this is exactly inverse-volatility weighting, and the
    correlation drops out. Writing x = w_a*vol_a and y = w_b*vol_b, equal risk
    contribution requires x(x + y*rho) = y(y + x*rho), so x^2 = y^2 and
    w_a*vol_a = w_b*vol_b for any rho. That is a genuinely exact result here,
    not the usual inverse-vol approximation — it stops being exact at three
    assets.
    """
    if vol_a <= 0 or vol_b <= 0:
        return 0.5, 0.5
    inv_a, inv_b = 1.0 / vol_a, 1.0 / vol_b
    total = inv_a + inv_b
    return inv_a / total, inv_b / total


def print_turnover_table(one: PortfolioResult, four: PortfolioResult) -> None:
    """Per-year turnover, so a breach can be attributed rather than just counted.

    The aggregate says "outside the safe harbour" and stops. The table says
    *which years*, which is the difference between a permanent property of the
    system and an artefact of one regime.
    """
    t_one = annual_turnover(one.trades, one.equity)
    t_four = annual_turnover(four.trades, four.equity)
    years = sorted(set(t_one.index) | set(t_four.index))

    print(f"\n  annual turnover (limit {SAFE_HARBOUR_TURNOVER:.0f}x)")
    print(f"    {'year':<8}{'System 1':>12}{'System 4':>12}")
    for year in years:
        a = float(t_one.get(year, float("nan")))
        b = float(t_four.get(year, float("nan")))
        flag = " <-- breach" if max(a, b) > SAFE_HARBOUR_TURNOVER else ""
        print(f"    {year:<8}{a:>11.2f}x{b:>11.2f}x{flag}")


def to_monthly(equity: pd.Series) -> pd.Series:
    return equity.resample("ME").last().pct_change().dropna()


def main() -> int:
    policy = StopPolicy.EVALUATED if "--evaluated" in sys.argv[1:] else StopPolicy.RESTING
    save = "--save" in sys.argv[1:]
    years = [a for a in sys.argv[1:] if a.isdigit()]
    start = datetime(int(years[0]) if years else 1995, 1, 1, tzinfo=UTC)

    store = BarStore(settings.parquet_dir)
    if not UNIVERSE_PATH.exists():
        logger.error("universe not built — run scripts/build_universe.py")
        return 1

    bars: dict[Symbol, pd.DataFrame] = {}
    for symbol in load_universe(UNIVERSE_PATH):
        frame = store.read("eodhd", symbol, Timeframe.D1, since=start, until=END)
        if len(frame) >= 250:
            bars[symbol] = frame
    if not bars:
        raise SystemExit("no symbols in the store — run scripts/build_universe.py first")

    panel = Panel.from_bars(bars)
    logger.info("{} | stop policy {}", panel, policy.value)

    frame = store.read("eodhd", BENCHMARK, Timeframe.D1, since=start, until=END)
    if frame.empty:
        logger.error("{} not in the store; the regime filter needs it", BENCHMARK)
        return 1
    benchmark = frame["close"]

    results: dict[str, PortfolioResult] = {}
    for label, build in (("System 1", LongTrendHighMomentum), ("System 4", LongTrendLowVolatility)):
        logger.info("running {}", label)
        results[label] = run_portfolio(
            panel,
            build(),
            benchmark=benchmark,
            initial_equity=INITIAL_EQUITY,
            warmup=WARMUP,
            stop_policy=policy,
        )

    return report(
        results["System 1"], results["System 4"], save=save, policy=policy, start=start.year
    )


def report(
    one: PortfolioResult,
    four: PortfolioResult,
    *,
    save: bool = False,
    policy: StopPolicy = StopPolicy.RESTING,
    start: int = 1995,
) -> int:
    # Score only where both are live. The warmup region is flat for both and
    # would drag every correlation toward 1.0 on a shared run of zeros.
    live = slice(WARMUP, None)
    ret_1 = one.returns.iloc[live]
    ret_4 = four.returns.iloc[live]
    daily = float(ret_1.corr(ret_4))
    monthly = float(to_monthly(one.equity.iloc[live]).corr(to_monthly(four.equity.iloc[live])))
    vol_1, vol_4, vol_blend, ratio = diversification_ratio(ret_1, ret_4)

    print(f"\n{'=' * 62}")
    print("  ARE SYSTEMS 1 AND 4 TWO SYSTEMS?")
    print(f"{'=' * 62}")
    print(f"  {'':<22}{'System 1':>12}{'System 4':>12}{'50/50':>12}")
    print(f"  {'-' * 58}")
    blend_equity = (one.equity / one.equity.iloc[0] + four.equity / four.equity.iloc[0]) / 2
    print(
        f"  {'CAGR':<22}{cagr(one.equity, EQUITY_PERIODS):>11.2%}"
        f"{cagr(four.equity, EQUITY_PERIODS):>12.2%}{cagr(blend_equity, EQUITY_PERIODS):>12.2%}"
    )
    print(
        f"  {'max drawdown':<22}{max_drawdown(one.equity):>11.2%}"
        f"{max_drawdown(four.equity):>12.2%}{max_drawdown(blend_equity):>12.2%}"
    )
    print(f"  {'volatility':<22}{vol_1:>11.1%}{vol_4:>12.1%}{vol_blend:>12.1%}")
    mar = [
        cagr(e, EQUITY_PERIODS) / abs(max_drawdown(e)) if max_drawdown(e) < 0 else 0.0
        for e in (one.equity, four.equity, blend_equity)
    ]
    print(f"  {'MAR':<22}{mar[0]:>11.2f}{mar[1]:>12.2f}{mar[2]:>12.2f}")
    print(f"  {'trades':<22}{one.n_trades:>11,}{four.n_trades:>12,}{'':>12}")
    # Equal-risk rather than equal-capital. The 50/50 column above earns less
    # than System 1 alone at a similar MAR, which is an argument against that
    # particular blend, not against blending.
    w1, w4 = equal_risk_weights(vol_1, vol_4)
    norm_1 = one.equity / one.equity.iloc[0]
    norm_4 = four.equity / four.equity.iloc[0]
    risk_parity = w1 * norm_1 + w4 * norm_4
    rp_cagr = cagr(risk_parity, EQUITY_PERIODS)
    rp_dd = max_drawdown(risk_parity)
    rp_vol = float((w1 * ret_1 + w4 * ret_4).std() * np.sqrt(EQUITY_PERIODS))
    print(f"  {'-' * 58}")
    print(f"  equal-risk blend  {w1:.0%} System 1 / {w4:.0%} System 4")
    print(f"    {'CAGR':<20}{rp_cagr:>11.2%}")
    print(f"    {'max drawdown':<20}{rp_dd:>11.2%}")
    print(f"    {'volatility':<20}{rp_vol:>11.1%}")
    print(f"    {'MAR':<20}{(rp_cagr / abs(rp_dd) if rp_dd < 0 else 0.0):>11.2f}")
    print(f"  {'-' * 58}")
    harbours = {}
    for label, result in (("System 1", one), ("System 4", four)):
        harbour = assess_safe_harbour(result.trades, result.equity)
        harbours[label] = harbour
        print(f"  {label} safe harbour: {harbour}")

    print_turnover_table(one, four)
    print(f"  {'-' * 58}")
    print(f"  daily return correlation      {daily:>10.3f}")
    print(f"  monthly return correlation    {monthly:>10.3f}")
    print(f"  S1 position-days also in S4   {overlap(one, four):>10.1%}")
    print(f"  S4 position-days also in S1   {overlap(four, one):>10.1%}")
    print(f"  diversification ratio         {ratio:>10.3f}")
    print(f"{'=' * 62}")

    if save:
        RunStore(settings.state_dir / "runs").save(
            "correlation",
            f"System 1 vs System 4 — {policy.value}, from {start}",
            {"stop_policy": policy.value, "start": start, "end": END.year},
            {
                "daily_correlation": daily,
                "monthly_correlation": monthly,
                "diversification_ratio": ratio,
                "overlap_1_in_4": overlap(one, four),
                "overlap_4_in_1": overlap(four, one),
                "cagr_1": cagr(one.equity, EQUITY_PERIODS),
                "cagr_4": cagr(four.equity, EQUITY_PERIODS),
                "mar_1": mar[0],
                "mar_4": mar[1],
                "mar_5050": mar[2],
                "volatility_1": vol_1,
                "volatility_4": vol_4,
                "weight_1": w1,
                "weight_4": w4,
                "blend_cagr": rp_cagr,
                "blend_max_drawdown": rp_dd,
                "blend_volatility": rp_vol,
                "blend_mar": rp_cagr / abs(rp_dd) if rp_dd < 0 else 0.0,
                "turnover_worst_1": harbours["System 1"].worst_turnover,
                "turnover_worst_4": harbours["System 4"].worst_turnover,
                "held_to_term_1": harbours["System 1"].held_to_term,
                "held_to_term_4": harbours["System 4"].held_to_term,
            },
            equity=risk_parity,
        )

    if monthly >= CLUSTER_THRESHOLD:
        print(
            f"\n  VERDICT: one cluster. Monthly correlation {monthly:.2f} is at or above"
            f"\n  {CLUSTER_THRESHOLD}. Budget risk to the *cluster*, not to each system, and do"
            "\n  not count the pair as diversification. Real diversification needs a"
            "\n  short or mean-reversion system.\n"
        )
    else:
        print(
            f"\n  VERDICT: distinct enough to budget separately. Monthly correlation"
            f"\n  {monthly:.2f} is below {CLUSTER_THRESHOLD}, and the blend's volatility is"
            f"\n  {ratio:.2f}x lower than the weighted average of its parts.\n"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
