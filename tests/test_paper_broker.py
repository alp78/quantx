"""PaperBroker tests, weighted toward idempotency (standing rule 6).

A retry after a network timeout must not double-fill. That single property is
the difference between an outage costing nothing and an outage silently
doubling every position you hold.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from quantx.execution import DuplicateOrderError, InsufficientFundsError, PaperBroker
from quantx.types import ClientOrderId, Order, OrderSide, Symbol

SYM = Symbol("BTC/USDT")


@pytest.fixture
def broker() -> PaperBroker:
    b = PaperBroker(
        cash=Decimal("10000"), fee_rate=Decimal("0.001"), slippage_rate=Decimal("0.0005")
    )
    b.set_price(SYM, Decimal("100"))
    return b


def buy(qty: str = "10", coid: str = "o1") -> Order:
    return Order(SYM, OrderSide.BUY, Decimal(qty), ClientOrderId(coid))


def sell(qty: str = "10", coid: str = "o2") -> Order:
    return Order(SYM, OrderSide.SELL, Decimal(qty), ClientOrderId(coid))


# -- idempotency: standing rule 6 -------------------------------------------


def test_resubmitting_identical_order_does_not_double_fill(broker):
    order = buy()
    first = broker.submit(order)
    cash_after_first = broker.get_cash()

    second = broker.submit(order)  # the retry after a timeout

    assert first == second
    assert broker.get_cash() == cash_after_first
    assert broker.get_positions()[SYM].quantity == Decimal("10")
    assert len(broker.get_fills(datetime(2000, 1, 1, tzinfo=UTC))) == 1


def test_reusing_id_for_different_order_is_rejected(broker):
    broker.submit(buy(qty="10", coid="same"))
    with pytest.raises(DuplicateOrderError, match="already used"):
        broker.submit(buy(qty="99", coid="same"))


def test_get_order_id_resolves_prior_submission(broker):
    coid = ClientOrderId("lookup-me")
    order_id = broker.submit(buy(coid=str(coid)))
    assert broker.get_order_id(coid) == order_id
    assert broker.get_order_id(ClientOrderId("never-sent")) is None


# -- fills, costs, accounting ----------------------------------------------


def test_buy_reduces_cash_by_notional_plus_fee(broker):
    broker.submit(buy(qty="10"))
    # 10 @ 100 * 1.0005 slippage = 1000.5, fee 0.1% = 1.0005
    assert broker.get_cash() == Decimal("10000") - Decimal("1000.5") - Decimal("1.0005")


def test_slippage_always_works_against_you(broker):
    broker.submit(buy(qty="1", coid="b"))
    buy_price = broker.get_fills(datetime(2000, 1, 1, tzinfo=UTC))[0].price

    b2 = PaperBroker(cash=Decimal("10000"), slippage_rate=Decimal("0.0005"))
    b2.set_price(SYM, Decimal("100"))
    b2.submit(buy(qty="1", coid="x"))
    b2.submit(sell(qty="1", coid="y"))
    sell_price = b2.get_fills(datetime(2000, 1, 1, tzinfo=UTC))[1].price

    assert buy_price > Decimal("100")
    assert sell_price < Decimal("100")


def test_equity_marks_open_positions(broker):
    broker.submit(buy(qty="10"))
    broker.set_price(SYM, Decimal("110"))
    # cash + 10 units marked at 110
    assert broker.get_equity() == broker.get_cash() + Decimal("1100")


def test_averaging_up_blends_entry_price(broker):
    broker.submit(buy(qty="10", coid="a"))
    broker.set_price(SYM, Decimal("200"))
    broker.submit(buy(qty="10", coid="b"))

    pos = broker.get_positions()[SYM]
    assert pos.quantity == Decimal("20")
    assert Decimal("140") < pos.avg_price < Decimal("160")


def test_closing_position_leaves_no_open_position(broker):
    broker.submit(buy(qty="10", coid="a"))
    broker.submit(sell(qty="10", coid="b"))
    assert SYM not in broker.get_positions()


def test_shorting_blocked_by_default(broker):
    with pytest.raises(InsufficientFundsError, match="shorting disabled"):
        broker.submit(sell(qty="5"))


def test_shorting_allowed_when_enabled():
    b = PaperBroker(cash=Decimal("10000"), allow_short=True)
    b.set_price(SYM, Decimal("100"))
    b.submit(sell(qty="5"))
    assert b.get_positions()[SYM].quantity == Decimal("-5")
    assert b.get_positions()[SYM].is_short


def test_insufficient_cash_rejected(broker):
    with pytest.raises(InsufficientFundsError):
        broker.submit(buy(qty="1000"))  # 100k notional on 10k cash


def test_unknown_price_raises(broker):
    with pytest.raises(KeyError, match="no price set"):
        broker.submit(Order(Symbol("ETH/USDT"), OrderSide.BUY, Decimal("1"), ClientOrderId("z")))


# -- fills query ------------------------------------------------------------


def test_get_fills_filters_by_time(broker):
    broker.submit(buy(coid="a"))
    future = datetime.now(UTC) + timedelta(hours=1)
    assert broker.get_fills(future) == []
    assert len(broker.get_fills(datetime(2000, 1, 1, tzinfo=UTC))) == 1


def test_get_fills_rejects_naive_datetime(broker):
    with pytest.raises(ValueError, match="timezone-aware"):
        broker.get_fills(datetime(2020, 1, 1))  # noqa: DTZ001


def test_fills_carry_tz_aware_timestamps(broker):
    broker.submit(buy())
    fill = broker.get_fills(datetime(2000, 1, 1, tzinfo=UTC))[0]
    assert fill.timestamp.tzinfo is not None
    assert fill.notional == fill.quantity * fill.price
