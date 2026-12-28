"""Alpaca adapter, against a fake venue.

Nothing here touches the network — the fake is what makes these runnable in CI
and offline. What the fake cannot do is tell us whether Alpaca behaves the way
this adapter assumes, and the first live probe proved that gap is not
theoretical: it found ``asset not found for BRK-B``, because Alpaca separates a
share class with ``.`` and EODHD with ``-``. Twenty-two tests passed against
the fake while the adapter could not have traded BRK.B, BF.B or AKO.A.

So the expectations below are pinned to observed venue behaviour wherever one
exists, and the runbook's rehearsal log is what records that the real thing was
exercised.

The properties worth testing are the ones that cost money when wrong:
idempotency on ``client_order_id``, the symbol round trip, and the mapping from
venue errors onto "no" versus "I don't know".
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest

from quantx.execution.alpaca import (
    MAX_FRACTIONAL_DECIMALS,
    AlpacaBroker,
    from_venue_symbol,
    to_venue_symbol,
)
from quantx.execution.broker import (
    Broker,
    DuplicateOrderError,
    InsufficientFundsError,
    OrderRejectedError,
)
from quantx.types import ClientOrderId, Order, OrderSide, OrderType, Symbol

EPOCH = datetime(2026, 1, 2, tzinfo=UTC)


class VenueError(Exception):
    def __init__(self, message: str, status_code: int) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class FakeOrder:
    id: str
    client_order_id: str
    symbol: str
    side: str
    qty: str
    filled_qty: str = "0"
    filled_avg_price: str | None = None
    filled_at: datetime | None = None
    updated_at: datetime = EPOCH


@dataclass
class FakeAccount:
    equity: str = "10000.00"
    cash: str = "10000.00"


@dataclass
class FakePosition:
    symbol: str
    qty: str
    avg_entry_price: str


@dataclass
class FakeAsset:
    fractionable: bool = True
    tradable: bool = True


@dataclass
class FakeSession:
    """One trading day, shaped like the SDK's calendar entry.

    ``close`` is a naive ``time`` in US/Eastern, which is what the SDK returns —
    reading it as UTC would put every close four or five hours early, inside the
    window the freshness check exists to police.
    """

    date: date
    close: time = time(16, 0)


@dataclass
class FakeClient:
    """Just enough venue to exercise the adapter."""

    orders: dict[str, FakeOrder] = field(default_factory=dict)
    positions: list[FakePosition] = field(default_factory=list)
    account: FakeAccount = field(default_factory=FakeAccount)
    asset: FakeAsset = field(default_factory=FakeAsset)
    submitted: list[Any] = field(default_factory=list)
    raise_on_submit: Exception | None = None
    cancelled: list[str] = field(default_factory=list)
    unlisted: set[str] = field(default_factory=set)
    asset_lookups: list[str] = field(default_factory=list)
    raise_on_get_asset: Exception | None = None
    calendar: list[FakeSession] = field(default_factory=list)
    raise_on_get_calendar: Exception | None = None
    _seq: int = 0

    def get_account(self) -> FakeAccount:
        return self.account

    def get_all_positions(self) -> list[FakePosition]:
        return self.positions

    def get_asset(self, symbol_or_asset_id: str) -> FakeAsset:
        self.asset_lookups.append(symbol_or_asset_id)
        if symbol_or_asset_id in self.unlisted:
            raise VenueError(f"asset not found for {symbol_or_asset_id}", 404)
        if self.raise_on_get_asset is not None:
            raise self.raise_on_get_asset
        return self.asset

    def get_order_by_client_id(self, client_id: str) -> FakeOrder:
        if client_id not in self.orders:
            raise VenueError(f"order not found: {client_id}", 404)
        return self.orders[client_id]

    def submit_order(self, order_data: Any) -> FakeOrder:
        if self.raise_on_submit is not None:
            raise self.raise_on_submit
        self.submitted.append(order_data)
        self._seq += 1
        placed = FakeOrder(
            id=f"venue-{self._seq}",
            client_order_id=order_data.client_order_id,
            symbol=order_data.symbol,
            side=str(order_data.side),
            qty=str(order_data.qty),
        )
        self.orders[placed.client_order_id] = placed
        return placed

    def cancel_order_by_id(self, order_id: Any) -> None:
        self.cancelled.append(str(order_id))

    def get_orders(self, filter: Any = None) -> list[FakeOrder]:  # noqa: A002 — SDK's name
        return list(self.orders.values())

    def get_calendar(self, filters: Any = None) -> list[FakeSession]:
        if self.raise_on_get_calendar is not None:
            raise self.raise_on_get_calendar
        return self.calendar


@pytest.fixture
def client() -> FakeClient:
    return FakeClient()


@pytest.fixture
def broker(client: FakeClient) -> AlpacaBroker:
    return AlpacaBroker(client=client)


def an_order(symbol: str = "AAPL.US", side: OrderSide = OrderSide.BUY, qty: str = "3") -> Order:
    return Order(
        symbol=Symbol(symbol),
        side=side,
        quantity=Decimal(qty),
        client_order_id=ClientOrderId("q20260102-abc123"),
        order_type=OrderType.MARKET,
    )


# -- the contract -----------------------------------------------------------


def test_it_satisfies_the_broker_protocol(broker: AlpacaBroker):
    assert isinstance(broker, Broker)


def test_credentials_are_required_when_no_client_is_injected():
    with pytest.raises(ValueError, match="api key"):
        AlpacaBroker()


def test_paper_is_the_default(broker: AlpacaBroker):
    """Going live must be a deliberate argument, not a config typo."""
    assert broker.name == "alpaca-paper"
    assert AlpacaBroker(client=FakeClient(), paper=False).name == "alpaca-live"


# -- symbols ----------------------------------------------------------------


def test_symbols_round_trip_across_the_boundary():
    """The journal compares these against strategy output, so it must be exact."""
    for symbol in ("AAPL.US", "BRK-B.US", "SPY.US", "AKO-A.US", "AAC-U.US"):
        assert from_venue_symbol(to_venue_symbol(Symbol(symbol))) == Symbol(symbol)

    assert to_venue_symbol(Symbol("AAPL.US")) == "AAPL"
    assert from_venue_symbol("AAPL") == Symbol("AAPL.US")


def test_a_share_class_uses_the_venues_separator():
    """Caught by the first live probe as `asset not found for BRK-B`.

    EODHD separates a share class with `-` and Alpaca with `.`. The failure
    looks exactly like a delisting, so it would have been read as the universe
    going stale rather than as a translation bug — and BRK.B, BF.B and AKO.A
    would have silently stopped being tradeable.
    """
    assert to_venue_symbol(Symbol("BRK-B.US")) == "BRK.B"
    assert to_venue_symbol(Symbol("BF-B.US")) == "BF.B"
    assert from_venue_symbol("BRK.B") == Symbol("BRK-B.US")


def test_positions_come_back_in_the_project_convention(client: FakeClient, broker: AlpacaBroker):
    client.positions = [FakePosition(symbol="AAPL", qty="2.5", avg_entry_price="190.25")]
    positions = broker.get_positions()

    assert set(positions) == {Symbol("AAPL.US")}
    assert positions[Symbol("AAPL.US")].quantity == Decimal("2.5")
    assert positions[Symbol("AAPL.US")].avg_price == Decimal("190.25")


def test_a_flat_position_is_not_reported_as_held(client: FakeClient, broker: AlpacaBroker):
    """A zero row would read as drift against a journal that says nothing."""
    client.positions = [FakePosition(symbol="AAPL", qty="0", avg_entry_price="190.25")]
    assert broker.get_positions() == {}


def test_money_is_parsed_through_str_not_float(client: FakeClient, broker: AlpacaBroker):
    client.account = FakeAccount(equity="10000.10", cash="0.10")
    # Decimal(0.1) is 0.1000000000000000055511151231257827.
    assert broker.get_cash() == Decimal("0.10")
    assert broker.get_equity() == Decimal("10000.10")


# -- idempotency ------------------------------------------------------------


def test_resubmitting_the_same_order_does_not_place_a_second(
    client: FakeClient, broker: AlpacaBroker
):
    """Standing rule 6. A retry after a timeout must not double-fill."""
    order = an_order()
    first = broker.submit(order)
    second = broker.submit(order)

    assert first == second
    assert len(client.submitted) == 1, "the retry reached the venue"


def test_reusing_an_id_for_different_terms_is_an_error(client: FakeClient, broker: AlpacaBroker):
    """Not a retry — a bug in id derivation, and it must be loud."""
    broker.submit(an_order(qty="3"))
    with pytest.raises(DuplicateOrderError, match="exists at the venue"):
        broker.submit(an_order(qty="9"))
    assert len(client.submitted) == 1


def test_get_order_id_reports_absence_rather_than_raising(broker: AlpacaBroker):
    """Reconciliation asks this about orders that may never have landed."""
    assert broker.get_order_id(ClientOrderId("never-sent")) is None


def test_get_order_id_finds_a_landed_order(broker: AlpacaBroker):
    order = an_order()
    venue_id = broker.submit(order)
    assert broker.get_order_id(order.client_order_id) == venue_id


# -- venue constraints ------------------------------------------------------


def test_orders_are_day_only(client: FakeClient, broker: AlpacaBroker):
    """Fractional orders reject any other time in force."""
    broker.submit(an_order())
    assert str(client.submitted[0].time_in_force).lower().endswith("day")


def test_fractional_quantities_survive_to_the_venue(client: FakeClient, broker: AlpacaBroker):
    """At $200 a whole-share order is often the entire account."""
    broker.submit(an_order(qty="0.123456789"))
    assert client.submitted[0].qty == pytest.approx(0.123456789)


def test_quantity_is_rounded_to_the_venue_precision(client: FakeClient, broker: AlpacaBroker):
    broker.submit(an_order(qty="0.1234567891234"))
    sent = Decimal(str(client.submitted[0].qty))
    assert sent == sent.quantize(Decimal(1).scaleb(-MAX_FRACTIONAL_DECIMALS))


def test_a_limit_order_carries_its_price_to_the_venue(client: FakeClient, broker: AlpacaBroker):
    """Landscape 6.2: retail limit orders cost ~10bp less than marketable ones.

    A limit order with no price cannot be constructed at all — ``Order`` rejects
    it — so the adapter's own guard is a backstop rather than the enforcement.
    """
    with pytest.raises(ValueError, match="limit_price"):
        Order(
            symbol=Symbol("AAPL.US"),
            side=OrderSide.BUY,
            quantity=Decimal("1"),
            client_order_id=ClientOrderId("q-limit"),
            order_type=OrderType.LIMIT,
        )

    broker.submit(
        Order(
            symbol=Symbol("AAPL.US"),
            side=OrderSide.BUY,
            quantity=Decimal("1"),
            client_order_id=ClientOrderId("q-limit"),
            order_type=OrderType.LIMIT,
            limit_price=Decimal("190.50"),
        )
    )
    assert client.submitted[0].limit_price == pytest.approx(190.50)


def test_fractionability_is_checked_not_assumed(client: FakeClient, broker: AlpacaBroker):
    client.asset = FakeAsset(fractionable=False)
    assert not broker.is_fractionable(Symbol("BRK-A.US"))


def test_an_unlisted_symbol_is_an_answer_not_an_exception(client: FakeClient, broker: AlpacaBroker):
    """Our universe is full of names Alpaca does not list.

    Warrants, SPAC units and delisted tickers that EODHD still carries all
    answer 404. Letting that propagate would abort an entire cycle over one
    unlistable candidate.
    """
    client.unlisted = {"ACEL.WS"}
    info = broker.asset(Symbol("ACEL-WS.US"))

    assert not info.exists
    assert not info.can_open
    assert not broker.is_fractionable(Symbol("ACEL-WS.US"))


def test_a_non_404_lookup_failure_still_propagates(client: FakeClient, broker: AlpacaBroker):
    """Unknown must not collapse into "cannot trade".

    A timeout means the venue did not answer. Treating that as "not listed"
    would silently shrink the book during an outage, which is the same class of
    error as mapping a 5xx onto a rejection.
    """
    client.raise_on_get_asset = VenueError("gateway timeout", 504)
    with pytest.raises(VenueError):
        broker.asset(Symbol("AAPL.US"))


def test_a_listed_but_halted_asset_is_not_openable(client: FakeClient, broker: AlpacaBroker):
    client.asset = FakeAsset(tradable=False, fractionable=True)
    info = broker.asset(Symbol("LGF-A.US"))

    assert info.exists
    assert not info.can_open


def test_asset_lookups_are_cached(client: FakeClient, broker: AlpacaBroker):
    """A cycle ranking hundreds of candidates would otherwise make hundreds of calls."""
    for _ in range(5):
        broker.is_fractionable(Symbol("AAPL.US"))
    assert client.asset_lookups == ["AAPL"]


# -- errors: "no" versus "I don't know" -------------------------------------


def test_insufficient_funds_is_a_rejection(client: FakeClient, broker: AlpacaBroker):
    client.raise_on_submit = VenueError("insufficient buying power", 403)
    with pytest.raises(InsufficientFundsError):
        broker.submit(an_order())


def test_a_4xx_is_a_rejection(client: FakeClient, broker: AlpacaBroker):
    client.raise_on_submit = VenueError("asset not tradable", 422)
    with pytest.raises(OrderRejectedError):
        broker.submit(an_order())


def test_a_5xx_mentioning_funds_is_still_not_a_rejection(client: FakeClient, broker: AlpacaBroker):
    """Found by audit. The text check used to run before the status check.

    ``InsufficientFundsError`` subclasses ``OrderRejectedError``, which the
    cycle journals as REJECTED — "this order will never exist". A 503 whose
    body mentions buying power would be recorded as terminal while the venue
    may have accepted the order, and the next cycle would derive a fresh
    client_order_id and buy the position a second time.
    """
    client.raise_on_submit = VenueError("insufficient capacity, buying power service down", 503)
    with pytest.raises(VenueError):
        broker.submit(an_order())

    client.raise_on_submit = TimeoutError("insufficient buying power")
    with pytest.raises(TimeoutError):
        broker.submit(an_order())


def test_insufficient_funds_still_classified_when_the_venue_says_4xx(
    client: FakeClient, broker: AlpacaBroker
):
    """The reordering must not cost the useful classification."""
    client.raise_on_submit = VenueError("insufficient buying power", 403)
    with pytest.raises(InsufficientFundsError):
        broker.submit(an_order())


def test_a_network_error_saying_not_found_is_not_a_missing_order(
    client: FakeClient, broker: AlpacaBroker
):
    """Found by audit. `_is_not_found` used to match on message text.

    A resolver failure reading "DNS name not found" would be taken as "no such
    order at the venue", skipping the idempotency check and resubmitting an
    order that may already exist.
    """
    client.orders["q20260102-abc123"] = FakeOrder(
        id="venue-1",
        client_order_id="q20260102-abc123",
        symbol="AAPL",
        side="OrderSide.BUY",
        qty="3",
    )

    class ResolverError(Exception):
        pass

    def explode(client_id: str):
        raise ResolverError("DNS name not found for api.alpaca.markets")

    client.get_order_by_client_id = explode  # type: ignore[method-assign]
    with pytest.raises(ResolverError):
        broker.submit(an_order())
    assert client.submitted == [], "resubmitted despite an unknown lookup result"


def test_a_5xx_is_not_a_rejection(client: FakeClient, broker: AlpacaBroker):
    """The distinction the whole recovery design rests on.

    A 500 or a timeout means the venue did not answer, so the order may or may
    not exist. Mapping it to "rejected" would tell the journal the order will
    never exist, and the position it opened would go unrecorded forever.
    """
    client.raise_on_submit = VenueError("internal server error", 500)
    with pytest.raises(VenueError):
        broker.submit(an_order())

    client.raise_on_submit = TimeoutError("read timeout")
    with pytest.raises(TimeoutError):
        broker.submit(an_order())

    # Neither was swallowed into a rejection.
    assert not isinstance(client.raise_on_submit, OrderRejectedError)


# -- fills ------------------------------------------------------------------


def test_fills_are_reported_for_executed_orders(client: FakeClient, broker: AlpacaBroker):
    client.orders["q-filled"] = FakeOrder(
        id="venue-9",
        client_order_id="q-filled",
        symbol="AAPL",
        side="OrderSide.BUY",
        qty="2",
        filled_qty="2",
        filled_avg_price="190.50",
        filled_at=EPOCH,
    )
    fills = broker.get_fills(EPOCH - timedelta(days=1))

    assert len(fills) == 1
    assert fills[0].symbol == Symbol("AAPL.US")
    assert fills[0].quantity == Decimal("2")
    assert fills[0].price == Decimal("190.50")
    assert fills[0].side is OrderSide.BUY


def test_unfilled_orders_produce_no_fill(client: FakeClient, broker: AlpacaBroker):
    client.orders["q-open"] = FakeOrder(
        id="venue-10", client_order_id="q-open", symbol="AAPL", side="OrderSide.BUY", qty="2"
    )
    assert broker.get_fills(EPOCH - timedelta(days=1)) == []


def test_a_sell_fill_keeps_its_side(client: FakeClient, broker: AlpacaBroker):
    client.orders["q-sold"] = FakeOrder(
        id="venue-11",
        client_order_id="q-sold",
        symbol="AAPL",
        side="OrderSide.SELL",
        qty="2",
        filled_qty="2",
        filled_avg_price="191.00",
        filled_at=EPOCH,
    )
    assert broker.get_fills(EPOCH - timedelta(days=1))[0].side is OrderSide.SELL


# -- the session calendar ---------------------------------------------------


def test_a_session_that_has_not_closed_yet_does_not_count(client: FakeClient, broker: AlpacaBroker):
    """Mid-session, the last *closed* session is yesterday's.

    Counting today would tell the freshness check to expect a bar that cannot
    exist yet, and refuse every cycle run before the close.
    """
    client.calendar = [FakeSession(date(2026, 7, 30)), FakeSession(date(2026, 7, 31))]

    # 12:09 New York on the 31st: the 31st is trading, not closed.
    midday = datetime(2026, 7, 31, 16, 9, tzinfo=UTC)
    assert broker.last_closed_session(now=midday) == date(2026, 7, 30)


def test_a_session_counts_once_it_has_closed(client: FakeClient, broker: AlpacaBroker):
    client.calendar = [FakeSession(date(2026, 7, 30)), FakeSession(date(2026, 7, 31))]

    # 23:00 UTC, when the ingest timer fires: 19:00 New York, three hours shut.
    tonight = datetime(2026, 7, 31, 23, 0, tzinfo=UTC)
    assert broker.last_closed_session(now=tonight) == date(2026, 7, 31)


def test_the_close_is_read_in_the_venues_timezone(client: FakeClient, broker: AlpacaBroker):
    """The SDK returns a naive time in US/Eastern.

    Read as UTC it would land four or five hours early — so a cycle running at
    20:30 UTC would believe the 16:00 session had closed hours ago and accept a
    bar that does not exist. That is precisely the window this guards.
    """
    client.calendar = [FakeSession(date(2026, 7, 31), close=time(16, 0))]

    # 20:00 UTC is 16:00 New York — the closing bell exactly, so it counts.
    assert broker.last_closed_session(now=datetime(2026, 7, 31, 20, 0, tzinfo=UTC)) == date(
        2026, 7, 31
    )
    # 19:59 UTC is 15:59 New York: still trading. Read as UTC it would pass.
    assert broker.last_closed_session(now=datetime(2026, 7, 31, 19, 59, tzinfo=UTC)) is None


def test_a_venue_that_cannot_answer_returns_none(client: FakeClient, broker: AlpacaBroker):
    """Falls back to the coarse day check rather than blocking a cycle."""
    client.raise_on_get_calendar = VenueError("calendar unavailable", 500)
    assert broker.last_closed_session(now=datetime(2026, 7, 31, 23, 0, tzinfo=UTC)) is None
