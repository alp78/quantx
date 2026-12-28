"""Entry point the systemd timer invokes.

    quantx cycle                                     # today's cycle
    quantx cycle --targets t.json                    # explicit targets
    quantx cycle --dry-run                           # decide, do not send

One cycle, then exit. See :mod:`quantx.execution.cycle` for why the ordering
inside a cycle is what it is, and ``docs/RUNBOOK.md`` for what to do when this
reports a problem.

**Targets come from a strategy when one is named, and from a file otherwise.**
``--strategy 1`` loads the universe, runs the system over it, and turns the
result into target quantities via :class:`~quantx.execution.plan.SystemPlanner` —
the same decision code the backtest calls, gated by ``tests/test_parity.py``.
Per-position stop state lives in the journal, because a trailing stop is a
high-water mark and a process that restarts without it silently resets every
stop to its initial level.

``--targets`` remains for driving the execution path by hand, which is what
rehearsals and the recovery drills in ``docs/RUNBOOK.md`` use.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Protocol

import pandas as pd
from loguru import logger

from quantx.config import settings
from quantx.data.bulk import load_universe
from quantx.data.store import BarStore
from quantx.execution.alpaca import MAX_FRACTIONAL_DECIMALS, AlpacaBroker
from quantx.execution.broker import Broker
from quantx.execution.cycle import TradingCycle, target_to_orders
from quantx.execution.ids import client_order_id
from quantx.execution.journal import OrderJournal
from quantx.execution.paper import PaperBroker
from quantx.execution.plan import Plan, SystemPlanner, rules_for
from quantx.notify.telegram import TelegramNotifier, format_digest
from quantx.ops.metrics import (
    CycleMetrics,
    ExitReasonRow,
    MetricsStore,
    ShortfallRow,
    positions_from_state,
    record,
)
from quantx.ops.trades import closed_trades
from quantx.picks import PickBook
from quantx.research.panel import Panel
from quantx.research.portfolio import PortfolioStrategy
from quantx.risk.kill_switch import KillSwitch
from quantx.strategies.bensdorp import LongTrendHighMomentum, LongTrendLowVolatility
from quantx.strategies.picks import UserPicks
from quantx.strategies.targets import PositionState, StopPolicy
from quantx.types import OrderSide, Symbol, Timeframe

__all__ = [
    "FRACTIONAL_LOT",
    "FRACTIONAL_LOT_DECIMAL",
    "LIVE_HISTORY_YEARS",
    "MAX_BAR_AGE",
    "PICKS",
    "STRATEGIES",
    "TRADED_SYSTEM",
    "build_parser",
    "check_decisions_survive",
    "check_freshness",
    "last_closed_session",
    "load_targets",
    "main",
    "plan_targets",
    "reconcile_stop_state",
    "save_stop_state",
    "scale_opening_targets",
    "venue_lot_size",
]

STRATEGIES: dict[str, type[LongTrendHighMomentum] | type[LongTrendLowVolatility]] = {
    "1": LongTrendHighMomentum,
    "4": LongTrendLowVolatility,
}

#: ``--strategy picks``: trade the stocks a person picked, not a ranking of the
#: market. Not in ``STRATEGIES`` because it is not a system with rules of its
#: own to instantiate — its candidates come from ``state/picks.json``, which
#: only a person writes to. See :mod:`quantx.strategies.picks`.
PICKS = "picks"

#: Bars a pick needs before it can be traded. Far below ``WARMUP``: picks use
#: no indicator, so a company listed last month is as tradable as any other.
PICK_MIN_BARS = 2

#: The system this project actually trades.
#:
#: Both systems clear a drift-neutral permutation null under ``EVALUATED``
#: (p <= 0.005, 0 of 200 permutations for each), so the choice is not about
#: statistical significance. It is about what survives outside the window that
#: produced the headline numbers: from 2001 System 1 returns 10.34% CAGR at
#: MAR 0.26, against System 4's 11.22% at MAR 0.63 — and System 4's post-2000
#: MAR is *better* than its full-history 0.58, while System 1's collapses from
#: 0.48. Every blend of the two scores below System 4 alone on MAR in both
#: periods: volatility diversifies between them, drawdown does not, because
#: both are long-only equity and fall together.
TRADED_SYSTEM = "4"

#: Refuse to trade on a panel whose last bar is older than this.
#:
#: A trend system fed a stale bar does not error — it silently trades
#: yesterday's signal at today's price, and keeps doing so for as long as the
#: feed stays broken. Four days covers a long weekend plus a holiday; anything
#: beyond that is an outage, and RUNBOOK section 5 says the correct response to
#: an outage is to do nothing.
MAX_BAR_AGE = timedelta(days=4)

#: Smallest fraction of a share to plan, matching Alpaca's nine decimal places.
#:
#: This is what makes a $200 account behave like the backtest. Across ten slots
#: each position is about $20, so whole-share sizing floors every candidate
#: above $20 a share to zero units and the system places no orders at all —
#: silently, every night. Measured: at $200 with whole shares, no entry; with
#: this, 0.222 units of a $90 stock.
FRACTIONAL_LOT = 1e-9

#: The same increment as a ``Decimal``, for the execution layer.
#:
#: It has to be the same number in both places. Sizing planned 0.222 units and
#: ``target_to_orders`` then floored it to a whole share, so ten planned entries
#: became zero orders — the identical failure as whole-share sizing, one layer
#: down, and just as silent. Deriving both from ``MAX_FRACTIONAL_DECIMALS``
#: means the venue's precision is stated once.
FRACTIONAL_LOT_DECIMAL = Decimal(1).scaleb(-MAX_FRACTIONAL_DECIMALS)


def venue_lot_size(venue: str) -> Decimal:
    """Smallest increment the venue will accept.

    Whole shares for anything that cannot do better. Getting this wrong in the
    conservative direction costs trades rather than risking oversized ones,
    which is the right way round — but at $200 it costs *every* trade.
    """
    return FRACTIONAL_LOT_DECIMAL if venue == "alpaca" else Decimal(1)


WARMUP = 250
BENCHMARK = Symbol("SPY.US")
UNIVERSE_PATH = settings.data_dir / "universe" / "bensdorp_us.json"

#: Years of history to load for a live decision.
#:
#: The longest window any traded system looks back over is 200 bars
#: (``index_sma`` and ``trend_sma``), and ``WARMUP`` asks for 250. Three years
#: is roughly 756 trading days — three times the longest lookback, which is
#: margin for holidays, thin symbols and a later system with a deeper window.
#:
#: It used to load from 2005, and the cost was not small. Measured on the live
#: store: 16,077 symbols over 5,427 bars, **16.5 GB** peak and 2m46s, against
#: 6,569 symbols over 646 bars, **1.28 GB** and well under a minute, for
#: byte-identical targets. Nearly ten thousand of those symbols delisted years
#: ago and cannot be candidates — every indicator reads NaN on the final bar —
#: so they were carried purely as memory.
#:
#: The difference between the two panels is only symbols that delisted *before*
#: the window, and a symbol with no recent bar is filtered out of the ranking
#: anyway. ``tests/test_parity.py`` pins that: truncating a panel to anything
#: at or beyond the longest lookback must not move a decision.
#:
#: Research is unaffected — backtests set their own window and want all of it.
LIVE_HISTORY_YEARS = 3


def load_targets(path: Path | None) -> dict[Symbol, Decimal]:
    """``{"AAPL.US": "12"}`` -> target quantities.

    Quantities are parsed from strings so a target can never pick up a float's
    rounding on the way in.
    """
    if path is None:
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    return {Symbol(k): Decimal(str(v)) for k, v in payload.items()}


def load_panel(
    store: BarStore,
    start: datetime,
    *,
    symbols: Sequence[Symbol] | None = None,
    min_bars: int = WARMUP,
) -> tuple[Panel, pd.Series]:
    """The universe and the benchmark, as of now.

    ``symbols`` replaces the stored universe with a short list — a person's
    picks and whatever is still held — so that trading five chosen stocks does
    not need the history of twenty thousand.
    """
    bars: dict[Symbol, pd.DataFrame] = {}
    for symbol in load_universe(UNIVERSE_PATH) if symbols is None else symbols:
        frame = store.read("eodhd", symbol, Timeframe.D1, since=start)
        if len(frame) >= min_bars:
            bars[symbol] = frame
        elif symbols is not None:
            logger.warning("{} has no usable price history in the store; skipped", symbol)
    if not bars:
        if symbols is not None:
            raise SystemExit(
                "none of your picks has prices in the store — add them again with "
                "quantx picks add, which downloads their history"
            )
        raise SystemExit("no symbols in the store — run quantx universe first")

    benchmark = store.read("eodhd", BENCHMARK, Timeframe.D1, since=start)
    if benchmark.empty:
        raise SystemExit(f"{BENCHMARK} is not in the store; the regime filter needs it")
    return Panel.from_bars(bars), benchmark["close"]


def last_closed_session(broker: Broker, *, now: datetime) -> date | None:
    """Ask the venue when trading last finished, if it can say.

    Optional capability, probed rather than required, so the paper broker and
    the tests are unaffected — the same shape as ``asset()``.
    """
    ask = getattr(broker, "last_closed_session", None)
    if ask is None:
        return None
    try:
        return ask(now=now)
    except Exception as exc:
        logger.warning("venue could not give a session calendar: {}", exc)
        return None


def check_freshness(
    panel: Panel,
    *,
    now: datetime,
    max_age: timedelta = MAX_BAR_AGE,
    session: date | None = None,
) -> None:
    """Refuse to decide on stale bars.

    The failure this prevents is silent: a strategy handed a stale bar computes
    a perfectly well-formed signal from it and trades on the answer. Nothing
    raises, nothing looks wrong, and the position is taken on last week's
    prices.

    **Counted in sessions when the venue can say, and in days otherwise.** Days
    alone cannot tell "yesterday's bar because today is a holiday", which is
    correct, from "yesterday's bar because the vendor had not published when the
    cycle ran", which trades a day-old signal at today's prices. Both are one
    day old, and only the second is wrong — so the coarse check accepts it.

    That is not hypothetical. The timers are pinned to UTC while the US close
    is not: on EST the close lands at 21:00 UTC, and the refresh used to run at
    21:40, likely too early for a complete session. This is the check that would
    have caught it rather than trading on it.
    """
    last = panel.index[-1].to_pydatetime()
    age = now - last

    if session is not None and last.date() < session:
        raise SystemExit(
            f"last bar is {last:%Y-%m-%d} but the venue's most recent closed "
            f"session was {session:%Y-%m-%d}. The bars are behind the market, "
            "which usually means the refresh ran before the vendor published — "
            "run quantx bars and try again. Refusing to trade a "
            "stale signal at today's prices (RUNBOOK section 5)."
        )

    if age > max_age:
        raise SystemExit(
            f"last bar is {last:%Y-%m-%d}, {age.days} days old (limit {max_age.days}). "
            "Refusing to trade on stale data — rebuild the store, and treat this "
            "as an outage until it is fixed (RUNBOOK section 5)."
        )

    if session is None:
        logger.info(
            "last bar {:%Y-%m-%d}, {} day(s) old (venue calendar unavailable)", last, age.days
        )
    else:
        logger.info("last bar {:%Y-%m-%d}, current as of session {:%Y-%m-%d}", last, session)


def _lot_sizer(broker: Broker) -> Callable[[Symbol], float] | None:
    """Ask the venue what increment each symbol trades in.

    Returns ``None`` for a broker that cannot answer, which leaves the planner
    on ``rules.lot_size``. The paper broker is that case.

    A symbol the venue will not open returns ``0.0``, which the planner reads
    as "skip and keep the slot" rather than "size it to zero".
    """
    asset = getattr(broker, "asset", None)
    if asset is None:
        return None

    def lot_size(symbol: Symbol) -> float:
        info = asset(symbol)
        if not info.can_open:
            return 0.0
        return FRACTIONAL_LOT if info.fractionable else 1.0

    return lot_size


class _EquitySource(Protocol):
    """The slice of a broker this needs. Narrow on purpose: a function that
    only reads equity and positions should not require the ability to trade."""

    def get_equity(self) -> Decimal: ...
    def get_positions(self) -> Mapping[Symbol, Any]: ...


class _PeakSource(Protocol):
    def peak_equity(self, *, at_least: Decimal | None = None) -> Decimal | None: ...


def scale_opening_targets(
    targets: dict[Symbol, Decimal],
    broker: _EquitySource,
    switch: KillSwitch,
    journal: _PeakSource,
) -> dict[Symbol, Decimal]:
    """Shrink new and increased positions when the kill switch says REDUCED.

    Only the opening side is scaled. Cutting a target *below* what is already
    held would turn a risk brake into a forced sale — the switch is meant to
    stop the book growing during a drawdown, not to liquidate into one. That is
    what the FLATTEN tier is for, and it is a different decision.

    Returns ``targets`` unchanged at full size, so the common path allocates
    nothing and the multiplier cannot drift away from 1.0 by accident.
    """
    equity = broker.get_equity()
    peak = journal.peak_equity(at_least=equity)
    if peak is None or peak <= 0:
        return targets

    verdict = switch.evaluate(float(equity), float(peak))
    multiplier = verdict.size_multiplier
    if multiplier >= 1.0:
        return targets

    held = {s: p.quantity for s, p in broker.get_positions().items()}
    scaled: dict[Symbol, Decimal] = {}
    for symbol, target in targets.items():
        current = held.get(symbol, Decimal(0))
        scaled[symbol] = (
            max(current, target * Decimal(str(multiplier))) if target > current else target
        )
    logger.warning(
        "kill switch {}: sizing new entries at {:.0%} ({})",
        verdict.state.name,
        multiplier,
        verdict.reason,
    )
    return scaled


def check_decisions_survive(plan: Plan, orders: Sequence[object]) -> None:
    """Refuse a cycle that decided to act and is about to do nothing.

    Three defects in one day shared this shape, and none of them raised:

    * an empty target book read as "sell everything";
    * whole-share sizing on a $200 account floored every candidate to zero;
    * ``target_to_orders`` floored the fractions the sizer had just planned.

    Each reported success. The third is the one this catches directly — a plan
    with entries that produces no orders is a contradiction between two layers,
    and it looks exactly like a day with no setups.

    Deliberately *not* raised when the plan itself is empty: a genuinely quiet
    day is allowed, and the planner's funnel warning covers explaining it.
    """
    if plan.does_nothing or orders:
        return
    raise SystemExit(
        f"planned {len(plan.entries)} entry(ies) and {len(plan.exits)} exit(s) but "
        "produced no orders. The decision and execution layers disagree — most "
        "likely the venue lot size does not match what sizing assumed. "
        f"Sizing said: {plan.funnel}"
    )


def reconcile_stop_state(
    journal: OrderJournal, broker: Broker, *, calendar: Sequence[datetime]
) -> dict[Symbol, PositionState]:
    """Recorded stop state, checked against what the venue actually holds.

    The two can disagree in three ways, and they are not the same problem:

    * **The venue holds something with no stop state.** Dangerous, and the only
      one worth stopping for: the position is real, the money is at risk, and
      nothing knows where its stop is. A manual trade or a restart against the
      wrong journal does this.
    * **Stop state with no position, but an order still live.** Entirely
      normal. A daily-bar system submits after the close and the fill arrives at
      the next open; between the two, state exists for a position that does not
      yet. State is deliberately saved for these — losing it is how a trailing
      stop silently resets to its initial level.
    * **Stop state with no position, no live order, and no fills to explain
      one.** The order was rejected or expired and never became a position. The
      state is stale and is simply dropped.
    * **Stop state with no position, but the journal's own fills say there
      should be one.** The venue and the journal disagree about money. Refuse:
      dropping the state here would let a bad or empty positions response look
      like a flat account and re-enter the whole book on top of positions that
      are really there.

    Comparing the two sets for equality treated all four as fatal, so a single
    unfilled order refused the whole cycle — every cycle, until someone
    reconciled by hand. Which is the same shape as the bug that made saving
    state for live orders necessary in the first place.
    """
    held = journal.positions(calendar=calendar)
    venue = {s for s, p in broker.get_positions().items() if p.quantity != 0}
    live = {record.symbol for record in journal.unresolved()}
    filled = set(journal.net_quantity())

    unmanaged = venue - set(held)
    if unmanaged:
        raise SystemExit(
            f"the venue holds {sorted(map(str, unmanaged))} with no stop state on "
            "record. Those positions are unmanaged — nothing knows where their "
            "stops are. Reconcile by hand before trading (RUNBOOK section 4)."
        )

    vanished = (set(held) & filled) - venue
    if vanished:
        raise SystemExit(
            f"the journal's fills say {sorted(map(str, vanished))} should be held "
            "but the venue reports no position. Something closed them, or the "
            "venue answered wrongly — and re-entering on top of positions that "
            "are really there is the expensive way to find out which. Reconcile "
            "by hand (RUNBOOK section 4)."
        )

    stale = set(held) - venue - live - filled
    for symbol in sorted(stale, key=str):
        logger.warning(
            "dropping stop state for {}: no position at the venue, no live order, "
            "and no fill on record. The entry was rejected or expired.",
            symbol,
        )
        del held[symbol]

    pending = set(held) - venue
    if pending:
        logger.info(
            "{} position(s) still awaiting a fill: {}",
            len(pending),
            ", ".join(sorted(map(str, pending))),
        )
    return held


def save_stop_state(
    journal: OrderJournal,
    broker: Broker,
    planned: Mapping[Symbol, PositionState],
    *,
    calendar: Sequence[datetime],
) -> None:
    """Persist the stop state for everything the account is actually exposed to.

    Written after the fills are in, not before: a *rejected* order must not
    leave stop state behind for a position the venue never opened.

    But "not filled yet" is not "rejected". Submitting outside market hours —
    which is exactly when a daily-bar system runs — leaves every order accepted
    and unfilled until the next open. Keying only on venue positions saved
    nothing at all, and the next cycle then found nine venue positions against
    an empty stop book and refused to trade. Observed on the first live
    submission: nine orders, zero state.
    """
    positions = {s: p for s, p in broker.get_positions().items() if p.quantity != 0}
    held = set(positions)
    live = {record.symbol for record in journal.unresolved()}
    keep = held | live

    book: dict[Symbol, PositionState] = {}
    corrected = 0
    for symbol, state in planned.items():
        if symbol not in keep:
            continue
        venue = positions.get(symbol)
        if venue is not None and venue.avg_price > 0:
            # The plan sized against last night's close; the fill happened at
            # this morning's open, and those are different numbers — measured
            # on the first real fills, by up to 7%. The backtest's `_fill_entry`
            # records the *realised* price for exactly this reason, so recording
            # the planned one here is a parity break, and a silent one.
            #
            # `high_water` is the field that bites: it anchors the trailing
            # stop, so a planned value leaves every trailing floor set against a
            # price that never traded. `max` because a position that has already
            # run up must never have its high-water mark pulled back down.
            #
            # Not applied to symbols with no venue position: those are orders
            # still resting, where the planned price is the only estimate there
            # is, and the correction lands on the cycle after they fill.
            fill = float(venue.avg_price)
            if state.entry_price != fill or state.high_water < fill:
                corrected += 1
            book[symbol] = replace(state, entry_price=fill, high_water=max(state.high_water, fill))
            continue
        book[symbol] = state

    journal.save_positions(book, calendar=calendar)
    logger.info(
        "saved stop state for {} symbol(s) ({} held, {} order(s) still live, "
        "{} re-anchored to the realised fill)",
        len(book),
        len(held),
        len(live),
        corrected,
    )


def open_metrics(args: argparse.Namespace) -> MetricsStore | None:
    """The observability database, in its own file — never the journal's.

    Failing to open it must not stop a cycle, so even the constructor is
    guarded: a full disk or a read-only state directory should degrade the
    charts, not the trading.
    """
    if args.no_metrics:
        return None
    try:
        return MetricsStore(args.state_dir / "metrics.sqlite")
    except (OSError, sqlite3.Error) as exc:
        logger.warning("metrics disabled: {}", exc)
        return None


def record_metrics(
    store: MetricsStore | None,
    *,
    cycle_id: str,
    started: datetime,
    args: argparse.Namespace,
    report: Any,
    plan: Plan | None,
    panel: Panel | None,
    journal: OrderJournal,
    broker: Broker,
    calendar: Sequence[datetime],
) -> None:
    """Write everything this run observed to the metrics database.

    Called after the cycle has committed and the digest has been decided, and
    every write is wrapped by :func:`~quantx.ops.metrics.record`, which swallows.
    The ordering is the contract: **trading first, reporting second, and
    reporting can never take trading down with it.**
    """
    if store is None:
        return
    at = datetime.now(UTC)
    positions = broker.get_positions()
    book = journal.positions(calendar=calendar) if calendar else {}
    # Marked at the decision bar's close, **not** at `Position.avg_price` —
    # that field is the venue's average *entry*, so using it would make every
    # unrealised P/L read as zero and every stop look equidistant forever. The
    # close is also the price this system actually decides on, so a mark taken
    # anywhere else would disagree with the stop it is being compared to.
    prices = _marks(panel, book)

    record(
        store,
        "cycle",
        lambda: store.record_cycle(
            CycleMetrics(
                cycle_id=cycle_id,
                observed_at=at,
                venue=broker.name,
                system=getattr(args, "system", ""),
                equity=broker.get_equity(),
                cash=broker.get_cash(),
                peak_equity=journal.peak_equity(),
                drawdown=report.kill_switch.drawdown,
                state=report.kill_switch.state.name,
                n_positions=len(positions),
                n_targets=len(plan.targets) if plan else 0,
                n_exits=len(plan.exits) if plan else 0,
                n_entries=len(plan.entries) if plan else 0,
                n_submitted=len(report.submitted),
                n_failed=len(report.failed),
                n_cancelled=len(report.cancelled),
                panel_symbols=panel.n_symbols if panel else 0,
                panel_bars=panel.n_bars if panel else 0,
                panel_last_bar=f"{panel.index[-1]:%Y-%m-%d}" if panel is not None else None,
                duration_ms=int((at - started).total_seconds() * 1000),
                outcome="ok" if report.ok else "problem",
                halted=report.halted,
            )
        ),
    )

    record(
        store,
        "positions",
        lambda: store.record_positions(cycle_id, at, positions_from_state(book, prices)),
    )

    if plan is not None:
        record(store, "funnel", lambda: store.record_funnel(cycle_id, at, plan.funnel))
        # The planned price per entry, keyed by the same deterministic id the
        # order carries. `reference_price` is the close the size was computed
        # from, which is the only honest baseline for what execution cost.
        intents = [
            ShortfallRow(
                client_order_id=str(
                    client_order_id(cycle_id, args.system, entry.symbol, OrderSide.BUY)
                ),
                cycle_id=cycle_id,
                symbol=entry.symbol,
                side=OrderSide.BUY.value,
                quantity=Decimal(str(entry.units)),
                planned_price=Decimal(str(entry.reference_price)),
                planned_at=at,
            )
            for entry in plan.entries
            if entry.reference_price > 0
        ]
        record(store, "intents", lambda: store.record_intents(intents))

        # Why each position was decided out. `Exit.reason` has always existed
        # and has always been thrown away after the order was placed, which is
        # what made a closed trade a bare P&L number afterwards.
        reasons = [
            ExitReasonRow(
                client_order_id=str(
                    client_order_id(cycle_id, args.system, exit_.symbol, OrderSide.SELL)
                ),
                cycle_id=cycle_id,
                symbol=exit_.symbol,
                reason=exit_.reason,
                decided_at=at,
                price=None if exit_.price is None else Decimal(str(exit_.price)),
            )
            for exit_ in plan.exits
        ]
        record(store, "exits", lambda: store.record_exits(reasons))

    # Stitch fills onto whatever intents are still open — including intents
    # recorded days ago, which is the normal case for a system that submits
    # after the close and fills at the next open.
    fills = {
        str(r.client_order_id): (r.avg_fill_price, r.updated_at)
        for r in journal.filled()
        if r.avg_fill_price is not None and r.avg_fill_price > 0
    }
    record(store, "shortfall", lambda: _log_settled(store.settle_fills(fills)))

    def _trades() -> None:
        matched = closed_trades(args.state_dir / "orders.sqlite")
        # One lookup for every closing order rather than one per trade: a single
        # sell can close several FIFO lots, so the ids repeat.
        reasons = store.exit_reasons([t.exit_order_id for t in matched if t.exit_order_id])
        rows = []
        for trade in matched:
            mfe, mae = store.excursions(trade.symbol, trade.entry_at, trade.exit_at)
            rows.append(
                trade.as_row(mfe=mfe, mae=mae, exit_reason=reasons.get(trade.exit_order_id))
            )
        if rows:
            store.record_trades(rows)

    record(store, "trades", _trades)


def _marks(panel: Panel | None, book: Mapping[Symbol, PositionState]) -> dict[Symbol, Decimal]:
    """Last close per held symbol, as a mark.

    A symbol absent from the panel — delisted, or filtered out of the universe
    since entry — yields no mark rather than a stale one. The row is still
    written; the missing price is itself worth seeing.
    """
    if panel is None or panel.n_bars == 0:
        return {}
    last = panel.close.iloc[-1]
    marks: dict[Symbol, Decimal] = {}
    for symbol in book:
        if symbol not in last.index:
            continue
        value = last[symbol]
        if pd.isna(value) or value <= 0:
            continue
        marks[symbol] = Decimal(str(value))
    return marks


def _mark_simulator(broker: Broker, panel: Panel) -> None:
    """Give a simulated venue tonight's closes to fill at.

    A real venue has prices of its own. The built-in simulator has only what it
    is told, and the cycle used to tell it nothing: ``--venue paper`` with a
    strategy raised ``no price set`` on its first order, so the mode offered as
    the safe way to start could not place a single simulated trade. Probed
    rather than required, like every other optional capability of a broker.
    """
    mark = getattr(broker, "set_prices", None)
    if mark is None or panel.n_bars == 0:
        return
    last = panel.close.iloc[-1]
    mark(
        {
            Symbol(str(symbol)): Decimal(str(value))
            for symbol, value in last.items()
            if pd.notna(value) and value > 0
        }
    )


def _log_settled(count: int) -> None:
    if count:
        logger.info("metrics: {} order(s) settled against their planned price", count)


def plan_targets(
    strategy: PortfolioStrategy,
    panel: Panel,
    benchmark: pd.Series,
    journal: OrderJournal,
    broker: Broker,
    *,
    stop_policy: StopPolicy,
    lot_size: float = FRACTIONAL_LOT,
    also_exit: Sequence[Symbol] = (),
) -> Plan:
    """Run the system over the latest bar and return the whole plan.

    The plan rather than just its targets, because the caller has to be able to
    check that the decisions survived translation into orders — see
    :func:`check_decisions_survive`.
    """
    strategy.prepare(panel, benchmark)
    calendar = list(panel.index)
    held = reconcile_stop_state(journal, broker, calendar=calendar)

    planner = SystemPlanner(
        strategy=strategy,
        rules=rules_for(strategy, lot_size=lot_size),
        stop_policy=stop_policy,
        lot_size_for=_lot_sizer(broker),
    )
    plan = planner.plan(
        panel,
        panel.n_bars - 1,
        held,
        equity=float(broker.get_equity()),
        cash=float(broker.get_cash()),
        also_exit=also_exit,
    )
    logger.info("planned {}", plan)
    return plan


def build_broker(venue: str, state_dir: Path) -> Broker:
    if venue == "paper":
        return PaperBroker(state_path=state_dir / "paper" / "broker.json")
    if venue == "alpaca":
        if settings.alpaca_api_key is None or settings.alpaca_secret_key is None:
            raise SystemExit(
                "ALPACA_API_KEY and ALPACA_SECRET_KEY are not set. Put them in "
                ".env, which is gitignored — never in code or a committed file."
            )
        return AlpacaBroker(
            settings.alpaca_api_key.get_secret_value(),
            settings.alpaca_secret_key.get_secret_value(),
            # Two independent switches have to agree before a real order can be
            # sent: --venue alpaca and ALPACA_PAPER=false. One typo is not
            # enough.
            paper=settings.alpaca_paper,
        )
    raise SystemExit(f"venue {venue!r} is not wired up")


def build_parser() -> argparse.ArgumentParser:
    """The command line, separately from running it, so defaults are testable."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--venue", choices=("paper", "alpaca"), default="paper")
    parser.add_argument("--state-dir", type=Path, default=settings.state_dir)
    parser.add_argument("--targets", type=Path, default=None)
    parser.add_argument(
        "--strategy",
        choices=[*sorted(STRATEGIES), PICKS],
        default=None,
        help="compute targets from this system instead of reading --targets. "
        "Uses the same decision code as the backtest; see quantx.execution.plan. "
        f"System {TRADED_SYSTEM} is the rule-based system this project trades — see "
        f"docs/LANDSCAPE.md. '{PICKS}' trades the stocks you chose with quantx picks, "
        "under the same sizing, stops and kill switch.",
    )
    parser.add_argument(
        "--stop-policy",
        choices=[p.value for p in StopPolicy],
        default=StopPolicy.EVALUATED.value,
        help="EVALUATED checks stops at the close, which is what Alpaca forces "
        "on a fractional position and is also the better policy when measured. "
        "RESTING assumes the venue holds the stop; a backtest run under a policy "
        "the venue cannot honour reports drawdowns that are fiction.",
    )
    parser.add_argument(
        "--start",
        type=int,
        default=None,
        help=f"first year of history to load. Defaults to {LIVE_HISTORY_YEARS} years "
        "back, which is three times the longest lookback any traded system uses. "
        "A fixed year here silently grows the panel every January; loading from "
        "2005 cost 16.5 GB and 2m46s for decisions identical to 1.28 GB of it.",
    )
    parser.add_argument("--system", default="system4")
    parser.add_argument(
        "--cycle-id",
        default=None,
        help="defaults to today's date. Re-running the same id is safe and "
        "sends nothing twice — that is the recovery path, not a workaround.",
    )
    parser.add_argument(
        "--peak-equity",
        type=Decimal,
        default=None,
        help="seed the drawdown peak. Only needed on a fresh journal: the peak "
        "normally comes from recorded equity history and survives restarts. "
        "Starting a rebuilt journal mid-drawdown without this leaves the kill "
        "switch blind until a new peak is set.",
    )
    parser.add_argument("--dry-run", action="store_true", help="decide but do not send")
    parser.add_argument(
        "--no-metrics",
        action="store_true",
        help="skip the observability write to state/metrics.sqlite. Trading is "
        "identical either way; this exists so a rehearsal against a scratch "
        "state directory does not leave a half-populated history behind.",
    )
    return parser


def notify(text: str) -> None:
    """Best-effort digest. Never raises, and never blocks trading.

    A notifier that can throw is a notifier that can leave a position open, so
    this swallows everything — including a missing configuration, which is the
    normal state during development.
    """
    token = settings.telegram_bot_token
    if token is None or not settings.telegram_chat_id:
        return
    TelegramNotifier(token.get_secret_value(), settings.telegram_chat_id).send(text)


def main(argv: list[str] | None = None) -> int:
    """Run one cycle, and say something either way.

    The digest used to be sent from the end of the happy path only. Every way
    this exits early — stale bars, a venue mismatch, an unmanaged position, a
    crash — sent nothing at all, which inverted the whole point: the nights that
    needed a human were exactly the nights that were silent, and the nights that
    needed nothing sent a cheerful tick.
    """
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except SystemExit as exc:
        # The deliberate refusals: stale data, state that does not reconcile.
        # Correct behaviour, and still the thing most worth being told about.
        notify(f"⚠️ cycle did not run\n\n{exc}")
        raise
    except BaseException as exc:
        notify(f"⚠️ cycle crashed\n\n{type(exc).__name__}: {exc}")
        raise


def _retire_picks(picks: PickBook, exits: Mapping[Symbol, str], *, today: date) -> None:
    """Close the picks tonight's plan is selling, and write that down first."""
    retired = picks.settle(exits, today=today)
    if retired:
        picks.save()
    for pick in retired:
        logger.info("pick {} retired — {}", pick.symbol, pick.closed_reason)


def _run(args: argparse.Namespace) -> int:  # noqa: PLR0912, PLR0915 — one cycle, in order
    if args.strategy and args.targets:
        raise SystemExit("--strategy and --targets are alternatives; pass one")
    if not args.strategy and not args.targets:
        # Neither used to mean "no targets", and no targets means every held
        # position is a sell. The systemd unit invoked this with no arguments,
        # so the deployed timer would have liquidated the whole book on every
        # tick. An empty book is a valid *instruction* — pass a --targets file
        # containing {} — but it must never be what a missing argument means.
        raise SystemExit(
            f"pass --strategy (this project trades {TRADED_SYSTEM}) or --targets. "
            "Neither would mean an empty target book, which liquidates every "
            "position; if that is what you want, say so with an explicit "
            "--targets file containing {}."
        )

    # The journal's system label has to name the system that actually decided,
    # or a book built by System 1 is recorded under system4 and the audit trail
    # says something untrue about where a position came from.
    if args.strategy:
        args.system = PICKS if args.strategy == PICKS else f"system{args.strategy}"

    now = datetime.now(UTC)
    cycle_id = args.cycle_id or f"{now:%Y%m%d}"

    broker = build_broker(args.venue, args.state_dir)
    journal = OrderJournal(args.state_dir / "orders.sqlite")
    switch = KillSwitch.from_max_drawdown(settings.kill_switch_max_drawdown_pct / 100.0)

    metrics = open_metrics(args)
    lot = venue_lot_size(args.venue)
    cycle = TradingCycle(
        journal=journal,
        broker=broker,
        kill_switch=switch,
        system=args.system,
        lot_size=lot,
    )

    # Reconcile before deciding anything, not just before submitting. The
    # planner compares recorded stop state against venue positions, and until
    # yesterday's fills are folded in, that comparison is against a book the
    # journal does not know it owns — it refuses to trade, or plans on top of
    # positions it thinks are absent.
    reconciliation = cycle.observe()

    # A latched flatten skips the strategy entirely. Planning first would run
    # the whole system to build a book that is about to be discarded, and — the
    # reason this matters — `plan_targets` can exit on a state mismatch, which
    # would stop a halted account from being flattened at all.
    halted = journal.active_halt()
    if halted is not None:
        logger.error(
            "halted since {:%Y-%m-%d} ({}) — flattening only. Clear it with "
            "quantx rearm once you have decided to start again.",
            halted.halted_at,
            halted.reason,
        )

    # An empty book *is* the instruction while halted, and it is stated here so
    # the dry run shows the same thing the real cycle would do. The cycle
    # enforces this again for itself; a dry run that reported the targets file
    # while the cycle liquidated would be the more dangerous kind of wrong.
    targets = {} if halted is not None else load_targets(args.targets)
    plan: Plan | None = None
    panel: Panel | None = None
    planned_state: dict[Symbol, PositionState] | None = None
    calendar: list[datetime] = []

    # The stocks a person chose, when that is what is being traded. Loaded
    # here and nowhere earlier: nothing above this line may depend on them.
    picks = PickBook(args.state_dir / "picks.json") if args.strategy == PICKS else None
    wanted = picks.symbols_to_load(broker.get_positions()) if picks is not None else None
    if picks is not None and halted is not None and not args.dry_run:
        # The kill switch is closing everything. Picks that survived it would
        # all be bought back the night someone re-arms, at the bottom of the
        # drawdown that tripped it and without anyone having chosen them again.
        _retire_picks(picks, dict.fromkeys(wanted or (), "kill switch"), today=now.date())

    if picks is not None and halted is None and not wanted:
        logger.info(
            "no picks and nothing held — nothing to do. `quantx recommend` proposes "
            "stocks and `quantx picks add` chooses them."
        )
    elif args.strategy and halted is None:
        start_year = args.start if args.start is not None else now.year - LIVE_HISTORY_YEARS
        panel, benchmark = load_panel(
            BarStore(settings.parquet_dir),
            datetime(start_year, 1, 1, tzinfo=UTC),
            symbols=wanted,
            min_bars=WARMUP if picks is None else PICK_MIN_BARS,
        )
        logger.info("{}", panel)
        check_freshness(panel, now=now, session=last_closed_session(broker, now=now))
        _mark_simulator(broker, panel)
        calendar = list(panel.index)
        plan = plan_targets(
            STRATEGIES[args.strategy]() if picks is None else UserPicks(picks=picks.active()),
            panel,
            benchmark,
            journal,
            broker,
            stop_policy=StopPolicy(args.stop_policy),
            lot_size=float(lot),
            also_exit=() if picks is None else picks.selling(),
        )
        targets, planned_state = plan.targets, plan.positions

        # Apply the kill switch's size multiplier to the *opening* side of the
        # book. Found by audit: `size_multiplier` was read nowhere outside its
        # own definition and one unit test, so the REDUCED tier reduced
        # nothing — a drawdown between the reduce and halt thresholds traded at
        # full size, and the tier existed only in the documentation.
        #
        # Scaling here rather than inside the planner keeps the decision layer
        # pure and keeps backtest/live parity intact: risk policy is the
        # cycle's concern, not the strategy's.
        targets = scale_opening_targets(targets, broker, switch, journal)

    if args.dry_run:
        # Decide, then stop before anything is journalled. Useful for "what
        # would it do tonight", and safe because nothing is written.
        #
        # Against what is *committed*, not merely held, or the dry run reports
        # ten buys that the real cycle would not send because they are already
        # working at the venue.
        planned = target_to_orders(targets, cycle.committed(), lot_size=lot)
        if plan is not None:
            check_decisions_survive(plan, planned)
        for symbol, side, quantity in planned:
            logger.info("would {} {} {}", side.value, quantity, symbol)
        logger.info("dry run: {} order(s), reconciliation {}", len(planned), reconciliation)
        return 0 if reconciliation.ok and halted is None else 1

    if plan is not None:
        check_decisions_survive(plan, target_to_orders(targets, cycle.committed(), lot_size=lot))

    if picks is not None and plan is not None:
        # Before the orders go, and on disk: see PickBook.settle for why the
        # other order could buy back tomorrow what is being sold tonight.
        _retire_picks(picks, {e.symbol: e.reason for e in plan.exits}, today=now.date())

    report = cycle.run(
        cycle_id, targets, peak_equity=args.peak_equity, reconciliation=reconciliation
    )
    # Again after submitting: an order sent during market hours can fill at
    # once, and the stop state saved below keys off what is held.
    cycle.collect_fills()

    if planned_state is not None:
        save_stop_state(journal, broker, planned_state, calendar=calendar)

    # Last, and deliberately after the stop state is durable: this is the only
    # step whose failure is allowed to be invisible.
    record_metrics(
        metrics,
        cycle_id=cycle_id,
        started=now,
        args=args,
        report=report,
        plan=plan,
        panel=panel,
        journal=journal,
        broker=broker,
        calendar=calendar,
    )

    notify(format_digest(report, equity=f"{broker.get_equity():,.2f}"))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
