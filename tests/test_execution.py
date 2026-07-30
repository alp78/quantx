"""Journal, reconciliation and cycle behaviour.

The subprocess gate in ``test_recovery.py`` proves the whole thing survives a
kill. These are the unit-level properties it rests on, tested where a failure is
readable rather than as a position that came out wrong.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from quant.execution.broker import OrderRejectedError
from quant.execution.cycle import TradingCycle, target_to_orders
from quant.execution.ids import client_order_id
from quant.execution.journal import OrderJournal
from quant.execution.paper import PaperBroker
from quant.execution.reconcile import reconcile
from quant.execution.state import OrderState
from quant.notify.telegram import TelegramNotifier, format_digest
from quant.risk.kill_switch import KillSwitch
from quant.run_cycle import load_targets, main
from quant.types import ClientOrderId, Fill, Order, OrderId, OrderSide, Symbol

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
        client_order_id=client_order_id("C1", "sys", Symbol(symbol), side),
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
    journal.record_intent(order, "C1", reason="because")
    stored = journal.get(order.client_order_id)
    assert stored is not None
    assert stored.state is OrderState.INTENT
    assert stored.quantity == Decimal(10)
    assert stored.reason == "because"


def test_recording_the_same_intent_twice_is_a_no_op(journal: OrderJournal):
    """What makes a replayed cycle harmless."""
    order = an_order()
    first = journal.record_intent(order, "C1")
    second = journal.record_intent(order, "C1")
    assert first.created_at == second.created_at
    assert len(journal.unresolved()) == 1


def test_reusing_an_id_for_different_terms_is_loud(journal: OrderJournal):
    """Silent acceptance here would mean the idempotency key means nothing."""
    journal.record_intent(an_order(quantity="10"), "C1")
    with pytest.raises(ValueError, match="already journalled"):
        journal.record_intent(an_order(quantity="99"), "C1")


def test_only_non_terminal_orders_need_reconciling(journal: OrderJournal):
    for symbol, state in (
        ("AAA", OrderState.FILLED),
        ("BBB", OrderState.REJECTED),
        ("CCC", OrderState.SUBMITTED),
    ):
        order = an_order(symbol)
        journal.record_intent(order, "C1")
        journal.update(order.client_order_id, state)

    assert [r.symbol for r in journal.unresolved()] == [Symbol("CCC")]


def test_a_fill_is_applied_once_however_often_it_is_seen(journal: OrderJournal):
    """The bug the recovery gate found: venues re-report fills every query, and
    incrementing on each one drove filled quantity past the ordered quantity."""
    order = an_order(quantity="10")
    journal.record_intent(order, "C1")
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
    journal.record_intent(order, "C1")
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
    journal.record_intent(order, "C1")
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
    journal.record_intent(an_order(), "C1")
    report = reconcile(journal, broker)
    assert len(report.never_sent) == 1
    assert not report.adopted


def test_an_intent_the_venue_did_take_is_adopted(journal: OrderJournal, broker: PaperBroker):
    """The expensive case: the order exists and this process did not know."""
    order = an_order()
    journal.record_intent(order, "C1")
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
    journal.record_intent(an_order(), "C1")
    later = datetime.now(UTC) + timedelta(days=3)

    report = reconcile(journal, broker, now=later)
    assert len(report.stale) == 1
    assert not report.ok, "a stale intent must not report as clean"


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
