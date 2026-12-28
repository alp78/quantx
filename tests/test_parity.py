"""The replay gate: live decisions must reproduce the backtest exactly.

This is the month-4 phase gate — *does live signal generation match a backtest
replay of the same day?* — and it is the reason
:mod:`quantx.strategies.targets` exists.

The test drives the **real live path**: :class:`SystemPlanner` produces targets,
:class:`TradingCycle` journals and submits them, :class:`PaperBroker` fills them,
and the fills are collected back into position state. Nothing is stubbed except
the venue. It then compares the resulting round trips against
:func:`run_portfolio` over the same bars, trade for trade.

**Why this is a gate and not a unit test.** The two paths cannot agree by
accident: they agree because they call the same functions. If someone later
"fixes" a stop in the backtest without touching the live planner — the exact
failure this architecture exists to prevent — this test goes red immediately,
with the diverging trade named.

**The replay convention.** A cycle decides at bar *i*'s close and its orders
fill at bar *i+1*'s open, so the loop marks the broker at the close to plan,
then advances it to the next open to fill. That is the real sequence, not a
convenience: sizing against open prices the process has not seen yet is exactly
the look-ahead the contract forbids.

Costs are zero on both sides. Cost modelling is tested elsewhere; mixing it in
here would turn an exact equality into an approximate one and hide small
divergences in the decisions themselves.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantx.execution.cycle import TradingCycle
from quantx.execution.journal import OrderJournal
from quantx.execution.paper import PaperBroker
from quantx.execution.plan import SystemPlanner, quotes_at, rules_for
from quantx.execution.state import OrderState
from quantx.research.panel import Panel
from quantx.research.portfolio import run_portfolio
from quantx.research.synthetic import random_walk_bars
from quantx.risk.kill_switch import KillSwitch
from quantx.run_cycle import (
    LIVE_HISTORY_YEARS,
    TRADED_SYSTEM,
    build_parser,
    check_freshness,
    last_closed_session,
    main,
    reconcile_stop_state,
    save_stop_state,
)
from quantx.run_cycle import WARMUP as WARMUP_LIVE
from quantx.strategies.bensdorp import LongTrendLowVolatility, atr_frame
from quantx.strategies.targets import PositionState, StopPolicy
from quantx.types import ClientOrderId, Fill, Order, OrderId, OrderSide, Symbol

WARMUP = 60
INITIAL_CASH = 100_000.0


@dataclass(slots=True)
class TrendRanker:
    """A small cross-sectional system, enough to enter, trail and stop out."""

    lookback: int = 40
    max_positions: int = 3
    risk_fraction: float = 0.02
    max_position_fraction: float = 0.25
    stop_atr_multiple: float = 3.0
    _trailing: float = 0.15
    _rank: pd.DataFrame | None = field(default=None)
    _atr: pd.DataFrame | None = field(default=None)

    @property
    def name(self) -> str:
        return "parity trend"

    @property
    def trailing_stop_pct(self) -> float:
        return self._trailing

    def prepare(self, panel: Panel, benchmark: pd.Series | None) -> None:
        self._rank = panel.close / panel.close.shift(self.lookback) - 1.0
        self._atr = atr_frame(panel, 20)

    def ranked_candidates(self, i: int) -> list[Symbol]:
        assert self._rank is not None
        scores = self._rank.iloc[i].dropna()
        return [Symbol(s) for s in scores[scores > 0].sort_values(ascending=False).index]

    def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
        assert self._atr is not None
        atr = float(self._atr.to_numpy()[i, self._atr.columns.get_loc(symbol)])
        if not np.isfinite(atr) or atr <= 0:
            return float("nan")
        return fill_price - self.stop_atr_multiple * atr


@pytest.fixture
def panel() -> Panel:
    """Trending walks, so there are entries, ratchets and stop-outs to compare."""
    return Panel.from_bars(
        {
            Symbol(f"S{k}"): random_walk_bars(240, seed=90 + k, drift=0.0006 * (k - 2))
            for k in range(6)
        }
    )


@dataclass(slots=True)
class _RoundTrip:
    symbol: Symbol
    entry_bar: int
    exit_bar: int
    units: float


def _replay(panel: Panel, strategy: TrendRanker, tmp_path: Path) -> list[_RoundTrip]:
    """Drive the live path bar by bar and record the round trips it produced."""
    broker = PaperBroker(
        cash=Decimal(str(INITIAL_CASH)),
        fee_rate=Decimal(0),
        slippage_rate=Decimal(0),
        state_path=tmp_path / "paper.json",
    )
    journal = OrderJournal(tmp_path / "orders.sqlite")
    cycle = TradingCycle(
        journal=journal,
        broker=broker,
        # Wide enough never to fire: this gate is about decision parity, and the
        # kill switch is deliberately *not* part of the backtest.
        kill_switch=KillSwitch.from_max_drawdown(0.99),
        system="parity",
    )
    planner = SystemPlanner(
        strategy=strategy,
        rules=rules_for(strategy),
        stop_policy=StopPolicy.EVALUATED,
    )
    strategy.prepare(panel, None)

    symbols = panel.symbols
    positions: dict[Symbol, PositionState] = {}
    opened: dict[Symbol, tuple[int, float]] = {}
    trips: list[_RoundTrip] = []

    def mark(bar: int, field_name: str) -> None:
        quotes = quotes_at(panel, bar, symbols)
        for symbol, quote in quotes.items():
            price = getattr(quote, field_name)
            if price > 0:
                broker.set_price(symbol, Decimal(str(price)))

    for i in range(WARMUP, panel.n_bars - 1):
        # Decide on this bar's close, marked at this bar's close.
        mark(i, "close")
        plan = planner.plan(
            panel,
            i,
            positions,
            equity=float(broker.get_equity()),
            cash=float(broker.get_cash()),
        )

        # Fill at the next bar's open. The process could not have known it.
        mark(i + 1, "open")
        cycle.run(f"bar-{i:04d}", dict(plan.targets))
        cycle.collect_fills()

        held = broker.get_positions()
        for symbol, state in plan.positions.items():
            if symbol in held and symbol not in opened:
                fill = float(held[symbol].avg_price)
                # The plan sized against the close; the fill happened at the
                # open. Real state uses the real price, which is the whole
                # reason `entry_price` is journalled rather than recomputed.
                positions[symbol] = PositionState(
                    symbol=symbol,
                    units=float(held[symbol].quantity),
                    entry_price=fill,
                    entry_bar=i + 1,
                    stop=state.stop,
                    high_water=max(state.high_water, fill),
                )
                opened[symbol] = (i + 1, float(held[symbol].quantity))
            elif symbol in held:
                positions[symbol] = state

        for symbol in list(opened):
            if symbol not in held:
                entry_bar, units = opened.pop(symbol)
                positions.pop(symbol, None)
                trips.append(_RoundTrip(symbol, entry_bar, i + 1, units))

    return trips


def test_live_replay_reproduces_the_backtest(panel: Panel, tmp_path: Path):
    """The gate. Same bars, same rules, same trades."""
    backtest = run_portfolio(
        panel,
        TrendRanker(),
        initial_equity=INITIAL_CASH,
        commission_rate=0.0,
        commission_per_share=0.0,
        min_commission=0.0,
        slippage_rate=0.0,
        warmup=WARMUP,
        stop_policy=StopPolicy.EVALUATED,
    )
    live = _replay(panel, TrendRanker(), tmp_path)

    assert backtest.n_trades > 0, "the fixture produced no trades, so it gates nothing"

    expected = [
        (str(t.symbol), t.entry_bar, t.exit_bar, round(t.units, 9)) for t in backtest.trades
    ]
    actual = [(str(t.symbol), t.entry_bar, t.exit_bar, round(t.units, 9)) for t in live]

    assert actual == expected, (
        "the live path and the backtest disagree.\n"
        f"  backtest: {expected}\n"
        f"  live:     {actual}\n"
        "Both call quantx.strategies.targets, so a divergence means one of them "
        "grew logic of its own."
    )


def test_position_state_survives_a_restart(panel: Panel, tmp_path: Path):
    """A trailing stop is history. Reconstructing it from today's price loses it."""
    strategy = TrendRanker()
    strategy.prepare(panel, None)
    planner = SystemPlanner(strategy=strategy, rules=rules_for(strategy))

    symbol = panel.symbols[0]
    quotes = quotes_at(panel, WARMUP, [symbol])
    entry = quotes[symbol].close
    state = {
        symbol: PositionState(
            symbol=symbol,
            units=10.0,
            entry_price=entry,
            entry_bar=WARMUP - 20,
            stop=entry * 0.5,
            high_water=entry * 2.0,  # a peak well above anything the panel shows now
        )
    }

    plan = planner.plan(panel, WARMUP, state, equity=INITIAL_CASH, cash=INITIAL_CASH)
    carried = plan.positions[symbol]

    assert carried.high_water >= entry * 2.0, "the high-water mark was recomputed, not carried"
    assert carried.stop >= entry * 2.0 * (1 - strategy.trailing_stop_pct), (
        "the trailing stop reset to its initial level — a restart would hand back "
        "gains that had already been locked in"
    )


def test_position_state_round_trips_through_the_journal(panel: Panel, tmp_path: Path):
    """Exactly, including the float. A stop that drifts moves an exit by a bar."""
    journal = OrderJournal(tmp_path / "orders.sqlite")
    symbol = panel.symbols[0]
    original = {
        symbol: PositionState(
            symbol=symbol,
            units=903.0,
            entry_price=110.62212345678901,
            entry_bar=101,
            stop=97.13456789012345,
            high_water=124.98765432109876,
        )
    }

    calendar = list(panel.index)
    journal.save_positions(original, calendar=calendar)
    assert journal.positions(calendar=calendar) == original

    # The book is written whole, so a closed position leaves nothing behind to
    # be re-adopted on the next restart.
    journal.save_positions({}, calendar=calendar)
    assert journal.positions(calendar=calendar) == {}


def test_a_closed_position_gets_an_explicit_zero_target(panel: Panel):
    """Omitting an exit from the targets would leave the position untouched."""
    strategy = TrendRanker()
    strategy.prepare(panel, None)
    planner = SystemPlanner(
        strategy=strategy, rules=rules_for(strategy), stop_policy=StopPolicy.EVALUATED
    )

    symbol = panel.symbols[0]
    quote = quotes_at(panel, WARMUP, [symbol])[symbol]
    state = {
        symbol: PositionState(
            symbol=symbol,
            units=10.0,
            entry_price=quote.close,
            entry_bar=WARMUP - 5,
            stop=quote.close * 1.5,  # already breached, so it must exit
            high_water=quote.close,
        )
    }

    plan = planner.plan(panel, WARMUP, state, equity=INITIAL_CASH, cash=INITIAL_CASH)

    assert [e.symbol for e in plan.exits] == [symbol]
    assert plan.targets[symbol] == Decimal(0)
    assert symbol not in plan.positions


def test_planner_never_commits_more_cash_than_it_has(panel: Panel):
    """Entries planned in one bar compete for one balance."""
    strategy = TrendRanker()
    strategy.prepare(panel, None)
    planner = SystemPlanner(strategy=strategy, rules=rules_for(strategy))

    cash = 5_000.0
    plan = planner.plan(panel, WARMUP, {}, equity=100_000.0, cash=cash)

    committed = sum(e.units * e.reference_price for e in plan.entries)
    assert committed <= cash, (
        f"planned {committed:,.2f} against {cash:,.2f} of cash — sizing each entry "
        "against the full balance plans a book that cannot be paid for"
    )


def test_orders_are_idempotent_across_a_replayed_cycle(panel: Panel, tmp_path: Path):
    """Re-running one cycle must not double the position.

    The live driver above runs each bar once. This runs one bar twice, which is
    what a crash-and-restart looks like from the venue's side.
    """
    strategy = TrendRanker()
    strategy.prepare(panel, None)
    broker = PaperBroker(
        cash=Decimal(str(INITIAL_CASH)), fee_rate=Decimal(0), slippage_rate=Decimal(0)
    )
    journal = OrderJournal(tmp_path / "orders.sqlite")
    cycle = TradingCycle(
        journal=journal,
        broker=broker,
        kill_switch=KillSwitch.from_max_drawdown(0.99),
        system="parity",
    )
    planner = SystemPlanner(strategy=strategy, rules=rules_for(strategy))

    for symbol, quote in quotes_at(panel, WARMUP, panel.symbols).items():
        if quote.close > 0:
            broker.set_price(symbol, Decimal(str(quote.close)))

    plan = planner.plan(panel, WARMUP, {}, equity=INITIAL_CASH, cash=INITIAL_CASH)
    assert plan.entries, "the fixture produced no entries, so it gates nothing"

    first = cycle.run("bar-replayed", dict(plan.targets))
    after_first = {s: p.quantity for s, p in broker.get_positions().items()}

    second = cycle.run("bar-replayed", dict(plan.targets))
    after_second = {s: p.quantity for s, p in broker.get_positions().items()}

    assert after_second == after_first
    assert first.submitted, "nothing was sent on the first run"
    assert not second.submitted, "the replay sent orders again"

    fills = [f for f in broker.get_fills(broker._fills[0].timestamp) if f.side is OrderSide.BUY]
    assert len(fills) == len(first.submitted)


# -- the live entry point ---------------------------------------------------


def test_stale_bars_stop_the_cycle(panel: Panel):
    """The silent failure: a stale bar produces a well-formed wrong signal."""
    last = panel.index[-1].to_pydatetime()

    check_freshness(panel, now=last + timedelta(days=1))  # fresh enough, no raise

    with pytest.raises(SystemExit, match="stale"):
        check_freshness(panel, now=last + timedelta(days=30))


def test_a_bar_behind_the_last_closed_session_is_refused(panel: Panel):
    """The gap a four-day window cannot see.

    Counted in days, "yesterday's bar" is one day old whether today is a
    holiday — correct — or the vendor simply had not published when the cycle
    ran — a day-old signal traded at today's prices. Only the second is wrong,
    and the coarse check accepts both.

    Concretely: the timers are pinned to UTC and the US close is not. On EST
    the close lands at 21:00 UTC, and the refresh used to run at 21:40, which
    is probably too early for a complete session. This is the check that
    refuses rather than trades on it.
    """
    last = panel.index[-1].to_pydatetime()

    # A session closed after our newest bar: the store is behind the market.
    with pytest.raises(SystemExit, match=r"behind the market"):
        check_freshness(
            panel, now=last + timedelta(days=1), session=(last + timedelta(days=1)).date()
        )


def test_a_bar_from_the_last_closed_session_is_current(panel: Panel):
    """A holiday is not staleness. The bar *is* the most recent session."""
    last = panel.index[-1].to_pydatetime()

    # Three days later with no session since: a long weekend, and fine.
    check_freshness(panel, now=last + timedelta(days=3), session=last.date())


def test_without_a_venue_calendar_the_day_window_still_applies(panel: Panel):
    """The paper broker cannot answer, and must not therefore be unguarded."""
    last = panel.index[-1].to_pydatetime()

    check_freshness(panel, now=last + timedelta(days=1), session=None)
    with pytest.raises(SystemExit, match="stale"):
        check_freshness(panel, now=last + timedelta(days=30), session=None)


def test_a_broker_that_cannot_say_leaves_the_check_on_days():
    """Probed, not required — the same shape as `asset()`."""

    class Mute:
        pass

    class Angry:
        def last_closed_session(self, *, now):
            raise RuntimeError("venue calendar unavailable")

    now = datetime(2026, 7, 31, tzinfo=UTC)
    assert last_closed_session(Mute(), now=now) is None  # type: ignore[arg-type]
    assert last_closed_session(Angry(), now=now) is None  # type: ignore[arg-type]


def test_strategy_and_targets_are_alternatives(tmp_path: Path):
    """Both would mean two answers to one question, and one silently winning."""
    targets = tmp_path / "t.json"
    targets.write_text("{}")
    with pytest.raises(SystemExit, match="alternatives"):
        main(["--strategy", "1", "--targets", str(targets), "--state-dir", str(tmp_path)])


def test_neither_strategy_nor_targets_refuses_to_run(tmp_path: Path):
    """The defect this pins: no targets means sell everything.

    ``deploy/quantx.service`` invoked the entry point with no arguments, which
    produced an empty target book — and ``target_to_orders`` turns an empty
    book into a SELL for every position held. The deployed timer would have
    liquidated the account on every tick, silently and successfully.
    """
    with pytest.raises(SystemExit, match="liquidates every"):
        main(["--state-dir", str(tmp_path)])


def test_an_empty_book_can_still_be_asked_for_explicitly(tmp_path: Path):
    """Flattening is a legitimate instruction — it just has to be one."""
    targets = tmp_path / "flat.json"
    targets.write_text("{}")
    assert main(["--targets", str(targets), "--state-dir", str(tmp_path), "--dry-run"]) == 0


def test_the_default_stop_policy_is_one_the_venue_can_honour():
    """RESTING was the default, and Alpaca will not hold a stop on a fraction.

    A default the venue cannot honour means the backtest and the live system
    describe different systems, and the gap shows up as drawdowns the backtest
    never reported.
    """
    args = build_parser().parse_args(["--strategy", TRADED_SYSTEM])
    assert StopPolicy(args.stop_policy) is StopPolicy.EVALUATED


def _plan_on(panel: Panel, bars: int | None = None):
    """Plan the last bar, optionally seeing only the most recent ``bars``."""
    trimmed = (
        panel
        if bars is None
        else Panel(
            open=panel.open.iloc[-bars:],
            high=panel.high.iloc[-bars:],
            low=panel.low.iloc[-bars:],
            close=panel.close.iloc[-bars:],
            volume=panel.volume.iloc[-bars:],
        )
    )
    strategy = TrendRanker()
    strategy.prepare(trimmed, None)
    planner = SystemPlanner(
        strategy=strategy, rules=rules_for(strategy), stop_policy=StopPolicy.EVALUATED
    )
    return planner.plan(trimmed, trimmed.n_bars - 1, {}, equity=INITIAL_CASH, cash=INITIAL_CASH)


def test_history_beyond_the_longest_lookback_does_not_move_a_decision(panel: Panel):
    """Why the live cycle loads three years instead of twenty-one.

    Every indicator is a rolling window — the deepest any traded system uses is
    200 bars — so bars older than that cannot reach today's decision. Loading
    them anyway is pure memory: measured on the live store, 5,427 bars cost
    16.5 GB and 2m46s against 1.28 GB for 646 bars, for byte-identical targets.
    Nearly ten thousand of the extra symbols had delisted and read NaN on the
    final bar, so they could never have been candidates.

    This is the property that makes the truncation safe, tested rather than
    assumed: if a shorter window ever *does* change a decision, the constant is
    too small and this fails instead of quietly trading differently.
    """
    full = _plan_on(panel)
    # TrendRanker's deepest window is its 40-bar lookback; 120 is three times it,
    # the same ratio the live constant uses against a 200-bar system.
    short = _plan_on(panel, bars=120)

    assert short.targets == full.targets
    assert [e.symbol for e in short.entries] == [e.symbol for e in full.entries]
    assert [e.units for e in short.entries] == [e.units for e in full.entries]


def test_truncating_below_the_lookback_does_change_the_decision(panel: Panel):
    """The other half: the constant is not arbitrary, and too small is wrong.

    Without this a future "optimisation" could cut the window to a week, watch
    the test above still pass, and ship a system deciding on noise.
    """
    full = _plan_on(panel)
    starved = _plan_on(panel, bars=20)  # under the 40-bar lookback

    assert starved.targets != full.targets, (
        "a window shorter than the lookback produced the same plan, so this "
        "test is not measuring what it claims"
    )


def test_the_live_window_covers_the_deepest_traded_lookback():
    """Three years of sessions against the deepest window any system uses."""
    sessions = LIVE_HISTORY_YEARS * 252
    deepest = max(
        LongTrendLowVolatility().index_sma,
        LongTrendLowVolatility().trend_sma,
        LongTrendLowVolatility().atr_window,
        WARMUP_LIVE,
    )
    assert sessions >= 3 * deepest, (
        f"{LIVE_HISTORY_YEARS} years is {sessions} sessions, which is not three "
        f"times the deepest lookback ({deepest})"
    )


def test_stop_state_is_anchored_to_the_realised_fill(panel: Panel, tmp_path: Path):
    """The plan sizes on last night's close; the fill happens at this morning's
    open, and they are different numbers.

    The backtest's ``_fill_entry`` records the *realised* price for exactly this
    reason. The live path saved the planned one, so ``entry_price`` and
    ``high_water`` described a price that never traded — measured on the first
    real fills as up to 7% out, on all ten positions.

    ``high_water`` is the one that bites: it anchors the trailing stop, so every
    trailing floor was set against a fiction. On CW the floor sat at 543.53 when
    the fill said 581.93.
    """
    journal = OrderJournal(tmp_path / "orders.sqlite")
    broker = _priced_broker(panel)
    symbol = panel.symbols[0]

    planned_price = 100.0
    planned = {
        symbol: PositionState(
            symbol=symbol,
            units=10.0,
            entry_price=planned_price,
            entry_bar=WARMUP,
            stop=planned_price * 0.9,
            high_water=planned_price,
        )
    }

    # The venue filled 7% above where the plan sized.
    fill = 107.0
    broker.set_price(symbol, Decimal(str(fill)))
    broker.submit(
        Order(
            symbol=symbol,
            side=OrderSide.BUY,
            quantity=Decimal(10),
            client_order_id=ClientOrderId("filled-1"),
        )
    )

    save_stop_state(journal, broker, planned, calendar=list(panel.index))

    stored = journal.positions(calendar=list(panel.index))[symbol]
    assert stored.entry_price == fill, "entry price still describes the planned price"
    assert stored.high_water == fill, "the trailing stop is anchored to a price that never traded"
    assert stored.stop == planned_price * 0.9, "the planned stop must be kept, as the backtest does"


def test_a_run_up_position_never_has_its_high_water_pulled_back(panel: Panel, tmp_path: Path):
    """Re-anchoring runs every cycle, so it must be idempotent and one-way.

    Pulling the mark back to the entry on a position that has already risen
    would hand back gains the trailing stop had locked in — silently, which is
    the whole reason this state is journalled rather than recomputed.
    """
    journal = OrderJournal(tmp_path / "orders.sqlite")
    broker = _priced_broker(panel)
    symbol = panel.symbols[0]

    fill = 100.0
    broker.set_price(symbol, Decimal(str(fill)))
    broker.submit(
        Order(
            symbol=symbol,
            side=OrderSide.BUY,
            quantity=Decimal(10),
            client_order_id=ClientOrderId("filled-1"),
        )
    )

    risen = {
        symbol: PositionState(
            symbol=symbol,
            units=10.0,
            entry_price=fill,
            entry_bar=WARMUP,
            stop=95.0,
            high_water=140.0,  # the position ran up since entry
        )
    }
    save_stop_state(journal, broker, risen, calendar=list(panel.index))

    stored = journal.positions(calendar=list(panel.index))[symbol]
    assert stored.high_water == 140.0, "the high-water mark was pulled back to the entry"


def test_a_resting_order_keeps_its_planned_price(panel: Panel, tmp_path: Path):
    """Nothing has filled, so there is no realised price to anchor to.

    The planned value is the only estimate available, and the correction lands
    on the cycle after the fill.
    """
    journal = OrderJournal(tmp_path / "orders.sqlite")
    broker = _priced_broker(panel)
    symbol = panel.symbols[0]

    order = Order(
        symbol=symbol,
        side=OrderSide.BUY,
        quantity=Decimal(10),
        client_order_id=ClientOrderId("resting-1"),
    )
    journal.record_intent(order, "C1", venue="paper")
    journal.update(order.client_order_id, OrderState.SUBMITTED, broker_order_id=OrderId("v-1"))

    planned = {
        symbol: PositionState(
            symbol=symbol,
            units=10.0,
            entry_price=100.0,
            entry_bar=WARMUP,
            stop=90.0,
            high_water=100.0,
        )
    }
    save_stop_state(journal, broker, planned, calendar=list(panel.index))

    stored = journal.positions(calendar=list(panel.index))[symbol]
    assert stored.entry_price == 100.0
    assert stored.high_water == 100.0


def _stop_state(panel: Panel, symbol: Symbol) -> PositionState:
    entry = quotes_at(panel, WARMUP, [symbol])[symbol].close
    return PositionState(
        symbol=symbol,
        units=10.0,
        entry_price=entry,
        entry_bar=WARMUP,
        stop=entry * 0.5,
        high_water=entry,
    )


def _priced_broker(panel: Panel) -> PaperBroker:
    broker = PaperBroker(cash=Decimal("100000"), fee_rate=Decimal(0), slippage_rate=Decimal(0))
    for symbol, quote in quotes_at(panel, panel.n_bars - 1, panel.symbols).items():
        if quote.close > 0:
            broker.set_price(symbol, Decimal(str(quote.close)))
    return broker


def test_planning_refuses_a_position_with_no_stop_state(panel: Panel, tmp_path: Path):
    """The dangerous direction: real money, and nothing knows where its stop is."""
    journal = OrderJournal(tmp_path / "orders.sqlite")
    broker = _priced_broker(panel)
    symbol = panel.symbols[0]
    broker.submit(
        Order(
            symbol=symbol,
            side=OrderSide.BUY,
            quantity=Decimal(1),
            client_order_id=ClientOrderId("manual-1"),
        )
    )

    with pytest.raises(SystemExit, match="no stop state"):
        reconcile_stop_state(journal, broker, calendar=list(panel.index))


def test_planning_refuses_when_a_filled_position_vanished(panel: Panel, tmp_path: Path):
    """The journal's own fills say it is held and the venue says otherwise.

    Dropping the state here would let one bad positions response look like a
    flat account and re-enter the entire book on top of what is really there.
    """
    journal = OrderJournal(tmp_path / "orders.sqlite")
    broker = _priced_broker(panel)
    symbol = panel.symbols[0]
    journal.save_positions({symbol: _stop_state(panel, symbol)}, calendar=list(panel.index))

    order = Order(
        symbol=symbol,
        side=OrderSide.BUY,
        quantity=Decimal(10),
        client_order_id=ClientOrderId("q-1"),
    )
    journal.record_intent(order, "C1", venue="paper")
    journal.update(order.client_order_id, OrderState.SUBMITTED, broker_order_id=OrderId("v-1"))
    journal.record_fill(
        Fill(
            order_id=OrderId("v-1"),
            client_order_id=order.client_order_id,
            symbol=symbol,
            side=OrderSide.BUY,
            quantity=Decimal(10),
            price=Decimal(50),
            fee=Decimal(0),
            timestamp=datetime.now(UTC),
        )
    )

    with pytest.raises(SystemExit, match="should be held"):
        reconcile_stop_state(journal, broker, calendar=list(panel.index))


def test_stop_state_for_an_order_that_never_filled_is_dropped(panel: Panel, tmp_path: Path):
    """Not a fatal mismatch — an entry that was rejected or expired.

    The strict equality check called this fatal, so one unfilled order out of
    ten refused the whole cycle, every cycle, until someone reconciled by hand.
    """
    journal = OrderJournal(tmp_path / "orders.sqlite")
    broker = _priced_broker(panel)
    symbol = panel.symbols[0]
    journal.save_positions({symbol: _stop_state(panel, symbol)}, calendar=list(panel.index))

    held = reconcile_stop_state(journal, broker, calendar=list(panel.index))
    assert held == {}


def test_stop_state_for_a_resting_order_is_kept(panel: Panel, tmp_path: Path):
    """The eighteen-hours-a-day case: submitted after the close, not yet filled.

    Losing this state is how a trailing stop silently resets to its initial
    level, so it is saved deliberately — and must not then read as a mismatch.
    """
    journal = OrderJournal(tmp_path / "orders.sqlite")
    broker = _priced_broker(panel)
    symbol = panel.symbols[0]
    journal.save_positions({symbol: _stop_state(panel, symbol)}, calendar=list(panel.index))

    order = Order(
        symbol=symbol,
        side=OrderSide.BUY,
        quantity=Decimal(10),
        client_order_id=ClientOrderId("q-1"),
    )
    journal.record_intent(order, "C1", venue="paper")
    journal.update(order.client_order_id, OrderState.SUBMITTED, broker_order_id=OrderId("v-1"))

    held = reconcile_stop_state(journal, broker, calendar=list(panel.index))
    assert set(held) == {symbol}
