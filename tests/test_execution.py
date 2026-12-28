"""Journal, reconciliation and cycle behaviour.

The subprocess gate in ``test_recovery.py`` proves the whole thing survives a
kill. These are the unit-level properties it rests on, tested where a failure is
readable rather than as a position that came out wrong.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from quantx.config import settings
from quantx.execution.broker import OrderRejectedError
from quantx.execution.cycle import TradingCycle, target_to_orders
from quantx.execution.ids import client_order_id
from quantx.execution.journal import OrderJournal
from quantx.execution.paper import PaperBroker
from quantx.execution.reconcile import VenueMismatchError, reconcile
from quantx.execution.state import OrderState
from quantx.notify.telegram import TelegramNotifier, format_digest
from quantx.risk.kill_switch import KillSwitch, TradingState
from quantx.run_cycle import load_targets, main, notify
from quantx.strategies.targets import PositionState
from quantx.types import ClientOrderId, Fill, Order, OrderId, OrderSide, Position, Symbol

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


@pytest.fixture
def journal(tmp_path: Path) -> OrderJournal:
    return OrderJournal(tmp_path / "orders.sqlite")


@pytest.fixture
def broker() -> PaperBroker:
    paper = PaperBroker(cash=Decimal("100000"), fee_rate=Decimal("0"), slippage_rate=Decimal("0"))
    for symbol in ("AAA", "BBB", "CCC"):
        paper.set_price(Symbol(symbol), Decimal("100"))
    return paper


def an_order(symbol: str = "AAA", side: OrderSide = OrderSide.BUY, quantity: str = "10") -> Order:
    return Order(
        symbol=Symbol(symbol),
        side=side,
        quantity=Decimal(quantity),
        client_order_id=client_order_id("manual", "outside", Symbol(symbol), side),
    )


class RestingBroker:
    """A venue that acknowledges an order and fills it later, on request.

    The paper broker fills inside ``submit``, so it cannot express the state a
    daily-bar system is in for eighteen hours out of every twenty-four: order
    accepted, nothing filled, no position. Every defect around resting orders
    hides in that gap, so the tests for them need a venue that has one.
    """

    def __init__(self, cash: Decimal = Decimal("100000")) -> None:
        self._cash = cash
        self._positions: dict[Symbol, Position] = {}
        self._resting: dict[ClientOrderId, tuple[Order, OrderId]] = {}
        self._fills: list[Fill] = []
        self.cancelled: list[OrderId] = []
        self._seq = 0

    name = "resting"

    def get_positions(self) -> dict[Symbol, Position]:
        return dict(self._positions)

    def get_cash(self) -> Decimal:
        return self._cash

    def get_equity(self) -> Decimal:
        return self._cash + sum(
            (p.quantity * Decimal(100) for p in self._positions.values()), Decimal(0)
        )

    def get_fills(self, since: datetime) -> list[Fill]:
        return [f for f in self._fills if f.timestamp >= since]

    def get_order_id(self, client_order_id: ClientOrderId) -> OrderId | None:
        entry = self._resting.get(client_order_id)
        return None if entry is None else entry[1]

    def submit(self, order: Order) -> OrderId:
        self._seq += 1
        order_id = OrderId(f"rest-{self._seq:04d}")
        self._resting[order.client_order_id] = (order, order_id)
        return order_id

    def cancel(self, order_id: OrderId) -> None:
        self.cancelled.append(order_id)

    def settle(self, price: Decimal = Decimal(100)) -> None:
        """Fill everything resting, as the next open would."""
        for order, order_id in self._resting.values():
            signed = order.quantity * order.side.sign
            held = self._positions.get(order.symbol)
            quantity = (held.quantity if held else Decimal(0)) + signed
            self._cash -= signed * price
            if quantity == 0:
                self._positions.pop(order.symbol, None)
            else:
                self._positions[order.symbol] = Position(
                    symbol=order.symbol, quantity=quantity, avg_price=price
                )
            self._fills.append(
                Fill(
                    order_id=order_id,
                    client_order_id=order.client_order_id,
                    symbol=order.symbol,
                    side=order.side,
                    quantity=order.quantity,
                    price=price,
                    fee=Decimal(0),
                    timestamp=datetime.now(UTC),
                )
            )


def cycle_for(journal: OrderJournal, broker: PaperBroker, **kw: object) -> TradingCycle:
    return TradingCycle(
        journal=journal,
        broker=broker,
        kill_switch=kw.pop("kill_switch", KillSwitch()),  # type: ignore[arg-type]
        system="sys",
        **kw,  # type: ignore[arg-type]
    )


# -- journal ----------------------------------------------------------------


def test_intent_round_trips(journal: OrderJournal):
    order = an_order()
    journal.record_intent(order, "C1", venue="paper", reason="because")
    stored = journal.get(order.client_order_id)
    assert stored is not None
    assert stored.state is OrderState.INTENT
    assert stored.quantity == Decimal(10)
    assert stored.reason == "because"


def test_recording_the_same_intent_twice_is_a_no_op(journal: OrderJournal):
    """What makes a replayed cycle harmless."""
    order = an_order()
    first = journal.record_intent(order, "C1", venue="paper")
    second = journal.record_intent(order, "C1", venue="paper")
    assert first.created_at == second.created_at
    assert len(journal.unresolved()) == 1


def test_reusing_an_id_for_different_terms_is_loud(journal: OrderJournal):
    """Silent acceptance here would mean the idempotency key means nothing."""
    journal.record_intent(an_order(quantity="10"), "C1", venue="paper")
    with pytest.raises(ValueError, match="already journalled"):
        journal.record_intent(an_order(quantity="99"), "C1", venue="paper")


def test_only_non_terminal_orders_need_reconciling(journal: OrderJournal):
    for symbol, state in (
        ("AAA", OrderState.FILLED),
        ("BBB", OrderState.REJECTED),
        ("CCC", OrderState.SUBMITTED),
    ):
        order = an_order(symbol)
        journal.record_intent(order, "C1", venue="paper")
        journal.update(order.client_order_id, state)

    assert [r.symbol for r in journal.unresolved()] == [Symbol("CCC")]


def test_a_fill_is_applied_once_however_often_it_is_seen(journal: OrderJournal):
    """The bug the recovery gate found: venues re-report fills every query, and
    incrementing on each one drove filled quantity past the ordered quantity."""
    order = an_order(quantity="10")
    journal.record_intent(order, "C1", venue="paper")
    journal.update(order.client_order_id, OrderState.SUBMITTED)

    fill = Fill(
        order_id=OrderId("x1"),
        client_order_id=order.client_order_id,
        symbol=order.symbol,
        side=order.side,
        quantity=Decimal(10),
        price=Decimal(100),
        fee=Decimal(0),
        timestamp=datetime(2026, 7, 31, tzinfo=UTC),
    )

    assert journal.record_fill(fill) is True
    assert journal.record_fill(fill) is False
    assert journal.record_fill(fill) is False

    stored = journal.get(order.client_order_id)
    assert stored is not None
    assert stored.filled_quantity == Decimal(10)
    assert stored.state is OrderState.FILLED


def test_partial_fills_accumulate_to_a_weighted_average(journal: OrderJournal):
    order = an_order(quantity="10")
    journal.record_intent(order, "C1", venue="paper")
    for k, (quantity, price) in enumerate([("4", "100"), ("6", "110")]):
        journal.record_fill(
            Fill(
                order_id=OrderId("x1"),
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                side=order.side,
                quantity=Decimal(quantity),
                price=Decimal(price),
                fee=Decimal(0),
                timestamp=datetime(2026, 7, 31, tzinfo=UTC) + timedelta(seconds=k),
            )
        )
    stored = journal.get(order.client_order_id)
    assert stored is not None
    assert stored.filled_quantity == Decimal(10)
    assert stored.avg_fill_price == Decimal("106")
    assert stored.state is OrderState.FILLED


def test_a_partial_fill_stays_partial(journal: OrderJournal):
    order = an_order(quantity="10")
    journal.record_intent(order, "C1", venue="paper")
    journal.record_fill(
        Fill(
            order_id=OrderId("x1"),
            client_order_id=order.client_order_id,
            symbol=order.symbol,
            side=order.side,
            quantity=Decimal(3),
            price=Decimal(100),
            fee=Decimal(0),
            timestamp=datetime(2026, 7, 31, tzinfo=UTC),
        )
    )
    stored = journal.get(order.client_order_id)
    assert stored is not None
    assert stored.state is OrderState.PARTIAL
    assert stored.remaining == Decimal(7)


def test_a_fill_for_an_unknown_order_is_rejected(journal: OrderJournal):
    with pytest.raises(KeyError, match="unjournalled"):
        journal.record_fill(
            Fill(
                order_id=OrderId("x"),
                client_order_id=ClientOrderId("never-seen"),
                symbol=Symbol("AAA"),
                side=OrderSide.BUY,
                quantity=Decimal(1),
                price=Decimal(1),
                fee=Decimal(0),
                timestamp=datetime(2026, 7, 31, tzinfo=UTC),
            )
        )


# -- reconciliation ---------------------------------------------------------


def test_an_intent_the_venue_never_saw_is_marked_never_sent(
    journal: OrderJournal, broker: PaperBroker
):
    journal.record_intent(an_order(), "C1", venue="paper")
    report = reconcile(journal, broker)
    assert len(report.never_sent) == 1
    assert not report.adopted


def test_an_intent_the_venue_did_take_is_adopted(journal: OrderJournal, broker: PaperBroker):
    """The expensive case: the order exists and this process did not know."""
    order = an_order()
    journal.record_intent(order, "C1", venue="paper")
    broker.submit(order)  # the venue has it; the journal still says INTENT

    report = reconcile(journal, broker)
    assert report.adopted == [order.client_order_id]

    stored = journal.get(order.client_order_id)
    assert stored is not None
    assert stored.state is OrderState.SUBMITTED
    assert stored.broker_order_id is not None


def test_an_old_intent_is_cancelled_rather_than_left_to_fire_late(
    journal: OrderJournal, broker: PaperBroker
):
    """A signal from two days ago is not a reason to trade today."""
    journal.record_intent(an_order(), "C1", venue="paper")
    later = datetime.now(UTC) + timedelta(days=3)

    report = reconcile(journal, broker, now=later)
    assert len(report.stale) == 1
    assert not report.ok, "a stale intent must not report as clean"


def test_reconciling_against_the_wrong_venue_is_refused(journal: OrderJournal, broker: PaperBroker):
    """The one that cost ten live orders.

    ``quantx status`` defaults to the paper broker, opens the shared
    journal, and calls ``reconcile``, which writes. Pointed at a journal full of
    live Alpaca orders it asked the paper broker about each one, got "no", and
    rewrote all ten from SUBMITTED to INTENT as "confirmed absent at the venue".
    Left thirty-six hours they would have gone stale and been placed again —
    duplicating positions the venue already held.
    """
    order = an_order()
    journal.record_intent(order, "C1", venue="alpaca-paper")
    journal.update(order.client_order_id, OrderState.SUBMITTED, broker_order_id=OrderId("v-1"))

    with pytest.raises(VenueMismatchError, match="alpaca-paper"):
        reconcile(journal, broker)  # broker.name == "paper"

    stored = journal.get(order.client_order_id)
    assert stored is not None
    assert stored.state is OrderState.SUBMITTED, "the live order must be untouched"


def test_a_row_written_before_venues_were_recorded_is_adopted(
    journal: OrderJournal, broker: PaperBroker
):
    """Migration must not make an existing journal unopenable."""
    order = an_order()
    journal.record_intent(order, "C1", venue="")

    reconcile(journal, broker)

    stored = journal.get(order.client_order_id)
    assert stored is not None
    assert stored.venue == "paper"


def test_position_drift_is_reported_not_corrected(journal: OrderJournal, broker: PaperBroker):
    """Something moved the account that this process did not do."""
    broker.submit(an_order("AAA", OrderSide.BUY, "5"))  # never journalled

    report = reconcile(journal, broker)
    assert Symbol("AAA") in report.drift
    assert not report.ok
    # The position is untouched: reporting is the whole response.
    assert broker.get_positions()[Symbol("AAA")].quantity == Decimal(5)


# -- targets to orders ------------------------------------------------------


def test_targets_become_the_difference_from_what_is_held():
    orders = target_to_orders(
        {Symbol("AAA"): Decimal(10), Symbol("BBB"): Decimal(5)},
        {Symbol("AAA"): Decimal(4), Symbol("CCC"): Decimal(7)},
    )
    assert orders == [
        (Symbol("AAA"), OrderSide.BUY, Decimal(6)),
        (Symbol("BBB"), OrderSide.BUY, Decimal(5)),
        (Symbol("CCC"), OrderSide.SELL, Decimal(7)),
    ]


def test_reaching_the_target_produces_no_order():
    assert target_to_orders({Symbol("AAA"): Decimal(10)}, {Symbol("AAA"): Decimal(10)}) == []


def test_rounding_never_pushes_the_position_further_out():
    """A sub-lot difference must round to nothing, not to one lot."""
    orders = target_to_orders(
        {Symbol("AAA"): Decimal("10.4")}, {Symbol("AAA"): Decimal(10)}, lot_size=Decimal(1)
    )
    assert orders == []


def test_fractional_lots_are_supported():
    orders = target_to_orders(
        {Symbol("BTC/USDT"): Decimal("0.0035")}, {}, lot_size=Decimal("0.001")
    )
    assert orders == [(Symbol("BTC/USDT"), OrderSide.BUY, Decimal("0.003"))]


# -- the cycle --------------------------------------------------------------


def test_a_cycle_moves_the_account_to_the_target(journal: OrderJournal, broker: PaperBroker):
    report = cycle_for(journal, broker).run("C1", {Symbol("AAA"): Decimal(10)})
    assert len(report.submitted) == 1
    assert report.ok
    assert broker.get_positions()[Symbol("AAA")].quantity == Decimal(10)


def test_the_kill_switch_blocks_new_entries_but_still_allows_exits(
    journal: OrderJournal, broker: PaperBroker
):
    """The distinction that matters when a limit trips: you must always be able
    to get out, and never be able to get further in."""
    broker.submit(an_order("AAA", OrderSide.BUY, "10"))

    # A drawdown deep enough to stop new entries but not to flatten.
    switch = KillSwitch(reduce_at=0.05, halt_entries_at=0.10, flatten_at=0.90)
    cycle = cycle_for(journal, broker, kill_switch=switch)
    report = cycle.run(
        "C1",
        {Symbol("AAA"): Decimal(0), Symbol("BBB"): Decimal(5)},
        peak_equity=broker.get_equity() * Decimal(4),
    )

    by_symbol = {d.symbol: d for d in report.decisions}
    assert by_symbol[Symbol("AAA")].fired, "an exit was blocked"
    assert not by_symbol[Symbol("BBB")].fired, "an entry was allowed while halted"
    assert "kill switch" in by_symbol[Symbol("BBB")].skipped_because


def test_flatten_closes_everything_regardless_of_the_target(
    journal: OrderJournal, broker: PaperBroker
):
    broker.submit(an_order("AAA", OrderSide.BUY, "10"))
    switch = KillSwitch(reduce_at=0.01, halt_entries_at=0.02, flatten_at=0.03)

    cycle = cycle_for(journal, broker, kill_switch=switch)
    cycle.run(
        "C1",
        {Symbol("AAA"): Decimal(50)},  # asks to buy more; must be overridden
        peak_equity=broker.get_equity() * Decimal(10),
    )
    assert Symbol("AAA") not in broker.get_positions()


def test_flatten_pulls_resting_orders_instead_of_leaving_them_to_fill(journal: OrderJournal):
    """``cycle.py`` promised this in its docstring and never did it.

    "A flatten decision has to be able to cancel entries wholesale" — but
    ``Broker.cancel`` was called from nowhere, and FLATTEN only zeroed the
    targets of positions the venue already showed. A daily-bar system submits
    after the close, so for eighteen hours a day the entire book is resting
    orders and no positions at all: the switch would sell nothing, cancel
    nothing, and the buys would fill at the next open into an account it had
    just ordered closed.
    """
    venue = RestingBroker()
    cycle = TradingCycle(
        journal=journal,
        broker=venue,  # type: ignore[arg-type]
        kill_switch=KillSwitch(reduce_at=0.50, halt_entries_at=0.60, flatten_at=0.70),
        system="sys",
    )
    first = cycle.run("C1", {Symbol("AAA"): Decimal(10)})
    assert first.submitted
    assert not venue.get_positions(), "resting, not filled"

    # Now the drawdown trips while those orders are still unfilled.
    cycle.kill_switch = KillSwitch(reduce_at=0.01, halt_entries_at=0.02, flatten_at=0.03)
    report = cycle.run("C2", {}, peak_equity=venue.get_equity() * Decimal(10))

    assert venue.cancelled == [OrderId("rest-0001")], "the resting buy was left to fill"
    assert report.cancelled, "the cancellation should be reported"
    stored = journal.get(first.submitted[0])
    assert stored is not None
    assert stored.state is OrderState.CANCELLED


def test_a_flatten_stays_latched_until_a_human_clears_it(journal: OrderJournal):
    """The kill switch was a one-way door with no key.

    Flattening turns the book into cash at about ``1 - flatten_at`` of peak.
    Cash does not recover and the peak does not fall, so the drawdown is frozen
    above the threshold: every later cycle flattens an empty book, trades
    nothing, and exits 0. Stopped permanently, reporting success.
    """
    venue = RestingBroker()
    tight = KillSwitch(reduce_at=0.01, halt_entries_at=0.02, flatten_at=0.03)
    cycle = TradingCycle(
        journal=journal,
        broker=venue,  # type: ignore[arg-type]
        kill_switch=tight,
        system="sys",
    )

    tripped = cycle.run("C1", {}, peak_equity=venue.get_equity() * Decimal(10))
    assert tripped.kill_switch.state is TradingState.FLATTEN
    assert journal.active_halt() is not None

    # Equity is fine again, but the halt is what governs now.
    later = cycle.run("C2", {Symbol("AAA"): Decimal(10)})
    assert later.halted, "a cleared drawdown must not silently un-halt the system"
    assert not later.submitted, "a halted system must not open a position"
    assert not later.ok, "a halted cycle that exits 0 is the bug being fixed"

    journal.reset_peak(venue.get_equity())
    assert journal.clear_halt("reviewed: normal losing streak")
    assert journal.active_halt() is None

    resumed = cycle.run("C3", {Symbol("AAA"): Decimal(10)})
    assert resumed.submitted, "the system must be able to trade again"
    assert resumed.ok


def test_clearing_a_halt_without_moving_the_peak_would_re_trip(journal: OrderJournal):
    """Which is why `quantx rearm` does both, and why reset_peak exists at all."""
    venue = RestingBroker()
    journal.record_equity(venue.get_equity() * Decimal(10))  # the old peak

    assert journal.peak_equity() == venue.get_equity() * Decimal(10)
    journal.reset_peak(venue.get_equity())
    assert journal.peak_equity() == venue.get_equity()
    assert len(journal.equity_history()) == 2, "history is kept, only the window moves"


def test_every_decision_is_recorded_including_the_ones_that_did_not_fire(
    journal: OrderJournal, broker: PaperBroker
):
    """The line that answers "why didn't it trade?" the next morning."""
    switch = KillSwitch(reduce_at=0.05, halt_entries_at=0.10, flatten_at=0.90)
    report = cycle_for(journal, broker, kill_switch=switch).run(
        "C1",
        {Symbol("AAA"): Decimal(5)},
        peak_equity=broker.get_equity() * Decimal(4),
    )
    assert len(report.decisions) == 1
    decision = report.decisions[0]
    assert not decision.fired
    assert decision.skipped_because
    assert "vs held" in decision.reason


def test_a_rejection_is_terminal_and_a_timeout_is_not(journal: OrderJournal, broker: PaperBroker):
    """The two failure modes must not be conflated: one will never exist at the
    venue, the other may already."""

    class Rejecting:
        def __getattr__(self, item: str) -> object:
            return getattr(broker, item)

        @property
        def name(self) -> str:
            return "rejecting"

        def submit(self, order: Order) -> OrderId:
            raise OrderRejectedError("no")

    class Timing:
        def __getattr__(self, item: str) -> object:
            return getattr(broker, item)

        @property
        def name(self) -> str:
            return "timing"

        def submit(self, order: Order) -> OrderId:
            raise TimeoutError("no answer")

    rejected = cycle_for(journal, Rejecting()).run("C1", {Symbol("AAA"): Decimal(5)})  # type: ignore[arg-type]
    key = next(iter(rejected.failed))
    record = journal.get(key)
    assert record is not None
    assert record.state is OrderState.REJECTED
    assert record.state.is_terminal

    timed = cycle_for(journal, Timing()).run("C2", {Symbol("BBB"): Decimal(5)})  # type: ignore[arg-type]
    key = next(iter(timed.failed))
    record = journal.get(key)
    assert record is not None
    assert record.state is OrderState.UNKNOWN
    assert record.state.needs_reconciliation


def test_the_paper_broker_survives_a_restart(tmp_path: Path):
    """Two months of paper trading are worthless if a restart forgets them."""
    path = tmp_path / "broker.json"
    first = PaperBroker(cash=Decimal("1000"), fee_rate=Decimal("0"), state_path=path)
    first.set_price(Symbol("AAA"), Decimal("100"))
    first.submit(an_order("AAA", OrderSide.BUY, "5"))

    second = PaperBroker(state_path=path)
    assert second.get_positions()[Symbol("AAA")].quantity == Decimal(5)
    assert second.get_cash() == first.get_cash()
    assert len(second.get_fills(EPOCH)) == 1


# -- entry point and digest -------------------------------------------------


def test_targets_are_parsed_without_going_through_a_float(tmp_path: Path):
    """A target that picks up float rounding on the way in is a wrong order."""
    path = tmp_path / "t.json"
    path.write_text('{"AAA": "0.1", "BBB": 3}')
    targets = load_targets(path)
    assert targets[Symbol("AAA")] == Decimal("0.1")
    assert targets[Symbol("AAA")] * 3 == Decimal("0.3")  # exact, unlike float
    assert targets[Symbol("BBB")] == Decimal(3)
    assert load_targets(None) == {}


def test_the_entry_point_runs_a_cycle_and_is_replayable(tmp_path: Path):
    PaperBroker(cash=Decimal("50000"), state_path=tmp_path / "paper" / "broker.json").set_price(
        Symbol("AAA"), Decimal("100")
    )
    targets = tmp_path / "t.json"
    targets.write_text('{"AAA": "5"}')

    argv = ["--state-dir", str(tmp_path), "--targets", str(targets), "--cycle-id", "T1"]
    assert main(argv) == 0
    assert main(argv) == 0, "a replayed cycle must be a clean no-op"

    venue = PaperBroker(state_path=tmp_path / "paper" / "broker.json")
    assert len(venue.get_fills(EPOCH)) == 1
    assert venue.get_positions()[Symbol("AAA")].quantity == Decimal(5)


def test_dry_run_writes_nothing(tmp_path: Path):
    PaperBroker(cash=Decimal("50000"), state_path=tmp_path / "paper" / "broker.json").set_price(
        Symbol("AAA"), Decimal("100")
    )
    targets = tmp_path / "t.json"
    targets.write_text('{"AAA": "5"}')

    assert main(["--state-dir", str(tmp_path), "--targets", str(targets), "--dry-run"]) == 0
    assert not OrderJournal(tmp_path / "orders.sqlite").unresolved()
    assert not PaperBroker(state_path=tmp_path / "paper" / "broker.json").get_positions()


def test_the_digest_leads_with_the_verdict(journal: OrderJournal, broker: PaperBroker):
    clean = cycle_for(journal, broker).run("C1", {Symbol("AAA"): Decimal(5)})
    text = format_digest(clean, equity="10,000.00")
    assert text.splitlines()[0].startswith("✅ ok")
    assert "buy 5 AAA" in text

    switch = KillSwitch(reduce_at=0.01, halt_entries_at=0.02, flatten_at=0.90)
    tripped = cycle_for(journal, broker, kill_switch=switch).run(
        "C2", {Symbol("BBB"): Decimal(5)}, peak_equity=broker.get_equity() * Decimal(10)
    )
    assert format_digest(tripped).splitlines()[0].startswith("⚠️")


def test_the_digest_stays_under_the_telegram_limit(journal: OrderJournal, broker: PaperBroker):
    """An over-long message is rejected outright, so a bad day would send
    nothing at all — exactly when a digest matters most."""
    for k in range(200):
        broker.set_price(Symbol(f"S{k:03d}"), Decimal("100"))
    switch = KillSwitch(reduce_at=0.01, halt_entries_at=0.02, flatten_at=0.90)
    report = cycle_for(journal, broker, kill_switch=switch).run(
        "C1",
        {Symbol(f"S{k:03d}"): Decimal(5) for k in range(200)},
        # Deep enough to halt entries, not deep enough to flatten: flattening
        # would zero every target and leave nothing to put in the digest.
        peak_equity=broker.get_equity() * Decimal(4),
    )
    assert len(report.decisions) == 200
    assert len(format_digest(report)) <= 4000


def test_a_notifier_with_no_credentials_reports_failure_rather_than_raising():
    """Nothing in the notify path may raise into the trading path."""
    assert TelegramNotifier("", "").send("hello") is False


# -- bugs found by auditing the execution path ------------------------------


def test_the_kill_switch_trips_on_a_drawdown_from_a_previous_cycle(
    journal: OrderJournal, broker: PaperBroker
):
    """The most serious bug in the codebase: peak equity was not persisted.

    ``run`` took the peak as *current* equity, so the drawdown was identically
    zero and no threshold could ever be crossed. Measured on the real entry
    point: equity fell 10,000 -> 2,800, the switch reported NORMAL, and the
    system tried to buy more. Standing rule 4 says the kill switch is checked
    before every submission; it was checked and could not fire.
    """
    # A small account so the position actually dominates equity, as it would
    # at ten positions of ten percent each.
    small = PaperBroker(cash=Decimal("10000"), fee_rate=Decimal("0"), slippage_rate=Decimal("0"))
    small.set_price(Symbol("AAA"), Decimal("100"))

    switch = KillSwitch.from_max_drawdown(0.20)
    cycle = cycle_for(journal, small, kill_switch=switch)

    # Cycle one, at the peak.
    first = cycle.run("C1", {Symbol("AAA"): Decimal(90)})
    assert first.kill_switch.state is TradingState.NORMAL
    assert journal.peak_equity() is not None

    # The market takes the position down 90%.
    small.set_price(Symbol("AAA"), Decimal("10"))

    second = cycle.run("C2", {Symbol("AAA"): Decimal(200)})  # asks for more
    assert second.kill_switch.drawdown > 0.20
    assert second.kill_switch.state is TradingState.FLATTEN
    assert not small.get_positions(), "the switch tripped but nothing was closed"


def test_peak_equity_survives_a_new_journal_object(tmp_path: Path):
    """A restart must not reset the peak, or every restart clears the switch."""
    path = tmp_path / "orders.sqlite"
    OrderJournal(path).record_equity(Decimal("10000"))
    assert OrderJournal(path).peak_equity() == Decimal("10000")


def test_peak_equity_is_the_maximum_not_the_latest(tmp_path: Path):
    journal = OrderJournal(tmp_path / "orders.sqlite")
    for value in ("100", "250", "180"):
        journal.record_equity(Decimal(value), at=datetime(2026, 7, int(value[0]) + 1, tzinfo=UTC))
    assert journal.peak_equity() == Decimal("250")
    assert journal.peak_equity(at_least=Decimal("900")) == Decimal("900")


@pytest.mark.parametrize("limit", [0.20, 0.10, 0.08, 0.05, 0.03, 1.0])
def test_a_kill_switch_can_be_built_from_any_configured_limit(limit: float):
    """Overriding ``flatten_at`` alone left the other two at their defaults, so
    any limit at or below 8% raised at construction — crashing the entry point
    for exactly the operator who chose a *tighter* limit than the default."""
    switch = KillSwitch.from_max_drawdown(limit)
    assert switch.reduce_at < switch.halt_entries_at < switch.flatten_at == limit
    assert switch.evaluate(100.0 * (1 - limit), 100.0).state is TradingState.FLATTEN


def test_a_nonsensical_limit_is_rejected():
    for bad in (0.0, -0.1, 1.5):
        with pytest.raises(ValueError, match="limit must be"):
            KillSwitch.from_max_drawdown(bad)


def test_fills_from_a_previous_day_are_still_collected(journal: OrderJournal, broker: PaperBroker):
    """The window defaulted to today's midnight UTC.

    A cycle runs after the close and can be restarted the next morning; with a
    midnight default it would never see its own fills, and those orders would
    sit in SUBMITTED forever while the position they created went unrecorded.
    """
    cycle = cycle_for(journal, broker)
    report = cycle.run("C1", {Symbol("AAA"): Decimal(5)})
    key = report.submitted[0]

    # Backdate the order and its fill to before midnight.
    yesterday = datetime.now(UTC) - timedelta(days=1)
    with journal._connect() as conn:
        conn.execute(
            "UPDATE orders SET created_at = ? WHERE client_order_id = ?",
            (yesterday.isoformat(), str(key)),
        )
    broker._fills = [
        Fill(
            order_id=OrderId("x"),
            client_order_id=key,
            symbol=Symbol("AAA"),
            side=OrderSide.BUY,
            quantity=Decimal(5),
            price=Decimal(100),
            fee=Decimal(0),
            timestamp=yesterday,
        )
    ]

    assert cycle.collect_fills() == 1, "yesterday's fill was outside the window"
    record = journal.get(key)
    assert record is not None
    assert record.state is OrderState.FILLED


def test_a_second_cycle_does_not_re_order_what_is_already_working(journal: OrderJournal):
    """Sizing compared targets against holdings and ignored orders in flight.

    A daily-bar system submits after the close, so the book is resting until
    the next open — over a weekend, three days. The next cycle derives new
    ``client_order_id``s from its own cycle id, so the per-order replay guard
    never sees them: it finds a flat account and sends the whole book again,
    arriving at double the intended size on every position.
    """
    venue = RestingBroker()
    cycle = TradingCycle(
        journal=journal,
        broker=venue,  # type: ignore[arg-type]
        kill_switch=KillSwitch(),
        system="sys",
    )

    first = cycle.run("C1", {Symbol("AAA"): Decimal(10)})
    assert len(first.submitted) == 1

    # Friday's orders are still resting; Saturday's cycle wants the same book.
    second = cycle.run("C2", {Symbol("AAA"): Decimal(10)})
    assert not second.submitted, "the position was ordered twice"

    venue.settle()
    assert venue.get_positions()[Symbol("AAA")].quantity == Decimal(10)


def test_a_target_above_what_is_working_orders_only_the_difference(journal: OrderJournal):
    """Not a blanket suppression: the remaining size is still wanted."""
    venue = RestingBroker()
    cycle = TradingCycle(
        journal=journal,
        broker=venue,  # type: ignore[arg-type]
        kill_switch=KillSwitch(),
        system="sys",
    )
    cycle.run("C1", {Symbol("AAA"): Decimal(10)})
    report = cycle.run("C2", {Symbol("AAA"): Decimal(15)})

    assert len(report.submitted) == 1
    record = journal.get(report.submitted[0])
    assert record is not None
    assert record.quantity == Decimal(5)


def test_a_cycle_after_an_overnight_fill_is_clean(journal: OrderJournal):
    """Fills were collected at the *end* of the cycle, one cycle too late.

    Submit after Thursday's close, fill at Friday's open, and Friday's cycle
    reconciled a journal with no fills on record against a venue holding the
    position — drift, ``ok`` false, exit code 1 and an errors digest on every
    single day an order filled. Collecting fills is part of asking the venue
    what is true, so it belongs before reconciliation, not after the cycle.
    """
    venue = RestingBroker()
    cycle = TradingCycle(
        journal=journal,
        broker=venue,  # type: ignore[arg-type]
        kill_switch=KillSwitch(),
        system="sys",
    )

    first = cycle.run("C1", {Symbol("AAA"): Decimal(5)})
    assert first.submitted, "the order should have been sent"
    assert not venue.get_positions(), "a resting order is not a position yet"

    venue.settle()  # the next open

    second = cycle.run("C2", {Symbol("AAA"): Decimal(5)})
    assert not second.reconciliation.drift, (
        f"the fill was on the venue and in the journal: {second.reconciliation.drift}"
    )
    assert second.ok


def test_an_accepted_baseline_clears_drift(journal: OrderJournal, broker: PaperBroker):
    """Drift used to be permanent: an unexplained position was reported every
    cycle forever, and after being closed it inverted and was reported forever
    after that. Permanent warnings are warnings nobody reads."""
    broker.submit(an_order("AAA", OrderSide.BUY, "5"))  # never journalled
    assert Symbol("AAA") in reconcile(journal, broker).drift

    journal.set_baseline({Symbol("AAA"): Decimal(5)})
    assert reconcile(journal, broker).ok


def test_the_baseline_does_not_double_count_the_journals_own_orders(
    journal: OrderJournal, broker: PaperBroker
):
    """Baselining the *whole* position rather than the residual would make the
    journal's own fills count twice, hiding real drift afterwards."""
    broker.submit(an_order("AAA", OrderSide.BUY, "5"))  # unexplained
    cycle_for(journal, broker).run("C1", {Symbol("AAA"): Decimal(8)})  # buys 3 more
    cycle_for(journal, broker).collect_fills()

    residual = {Symbol("AAA"): Decimal(8) - journal.net_quantity().get(Symbol("AAA"), Decimal(0))}
    journal.set_baseline({s: q for s, q in residual.items() if q != 0})
    assert reconcile(journal, broker).ok

    # A genuinely new unexplained position must still be caught.
    broker.submit(
        Order(
            symbol=Symbol("BBB"),
            side=OrderSide.BUY,
            quantity=Decimal(2),
            client_order_id=ClientOrderId("manual-bbb"),
        )
    )
    assert Symbol("BBB") in reconcile(journal, broker).drift


def test_a_stranded_fill_heals_on_the_next_report(journal: OrderJournal, tmp_path: Path):
    """Found by audit. A crash between the two writes stranded the fill forever.

    The INSERT into fills and the derived UPDATE of the order were separate
    autocommits. Dying between them left the fill stored while the order still
    read filled_quantity = 0 — and the retry's INSERT reported rowcount == 0,
    so the method returned before recomputing. The order stayed SUBMITTED with
    nothing filled, and reconciliation skips SUBMITTED orders carrying a venue
    id, so nothing else noticed either.
    """
    order = an_order(quantity="10")
    journal.record_intent(order, "C1", venue="paper")
    journal.update(order.client_order_id, OrderState.SUBMITTED, broker_order_id=OrderId("v1"))

    fill = Fill(
        order_id=OrderId("v1"),
        client_order_id=order.client_order_id,
        symbol=order.symbol,
        side=order.side,
        quantity=Decimal(10),
        price=Decimal(100),
        fee=Decimal(0),
        timestamp=datetime(2026, 7, 31, tzinfo=UTC),
    )

    # Reproduce the stranded state exactly: the fill row present under the key
    # record_fill derives, the order never updated. Writing a second fill row
    # under a made-up key would be a different bug (a double-count), not this
    # one.
    journal.record_fill(fill)
    with sqlite3.connect(journal.path) as conn:
        conn.execute(
            "UPDATE orders SET filled_quantity = '0', avg_fill_price = NULL, state = ? "
            "WHERE client_order_id = ?",
            (OrderState.SUBMITTED.value, str(order.client_order_id)),
        )
    stuck = journal.get(order.client_order_id)
    assert stuck is not None
    assert stuck.filled_quantity == Decimal(0)

    # Next cycle, the venue re-reports the same fill, as venues do.
    journal.record_fill(fill)

    healed = journal.get(order.client_order_id)
    assert healed is not None
    assert healed.state is OrderState.FILLED
    assert healed.filled_quantity == Decimal(10)


def test_save_positions_is_all_or_nothing(journal: OrderJournal, monkeypatch):
    """A crashed rewrite must not leave the book empty.

    DELETE auto-committed on its own, so dying before the INSERT wiped every
    trailing stop's high-water mark — and the next cycle would reset them all
    to their initial levels, giving back locked-in gains with no error.
    """
    calendar = [datetime(2026, 7, 30, tzinfo=UTC)]
    state = PositionState(
        symbol=Symbol("AAA"),
        units=1.0,
        entry_price=100.0,
        entry_bar=0,
        stop=90.0,
        high_water=120.0,
    )
    journal.save_positions({Symbol("AAA"): state}, calendar=calendar)

    def explode(*args, **kwargs):
        raise sqlite3.OperationalError("disk I/O error")

    # Fails while building the rows for executemany — i.e. after the DELETE has
    # run, which is precisely the window the transaction has to cover.
    monkeypatch.setattr("quantx.execution.journal._bar_time", explode)
    with pytest.raises(sqlite3.OperationalError):
        journal.save_positions({Symbol("BBB"): state}, calendar=calendar)
    monkeypatch.undo()

    survived = journal.positions(calendar=calendar)
    assert Symbol("AAA") in survived, "rollback did not restore the book"
    assert survived[Symbol("AAA")].high_water == 120.0


def test_no_test_can_reach_telegram(tmp_path: Path):
    """The guard in conftest, asserted rather than assumed.

    ``main`` reads the real ``.env`` through ``settings``, and several tests
    call it. Without the autouse fixture, configuring notifications would make
    pytest message the operator's phone several times a run with invented
    cycles — and the natural response to junk alerts is to mute the channel that
    also carries the real ones.
    """
    assert settings.telegram_bot_token is None, "conftest did not clear the token"
    assert settings.telegram_chat_id is None, "conftest did not clear the chat id"

    # And the choke point every caller goes through is a no-op without them.
    notify("this must not leave the machine")
    assert not TelegramNotifier("", "").send("nor this")
