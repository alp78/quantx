"""In-memory broker for tests and paper trading.

Fills immediately at a price you supply, with configurable proportional costs.
Deliberately pessimistic: slippage always works against you, because a paper
broker that flatters you is worse than none at all.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from quant.execution.broker import DuplicateOrderError, InsufficientFundsError
from quant.types import (
    ClientOrderId,
    Fill,
    Order,
    OrderId,
    OrderSide,
    Position,
    Symbol,
    utcnow,
)

__all__ = ["PaperBroker"]


class PaperBroker:
    """Simulated venue. Prices are pushed in via :meth:`set_price`."""

    def __init__(
        self,
        cash: Decimal = Decimal("10000"),
        *,
        fee_rate: Decimal = Decimal("0.001"),
        slippage_rate: Decimal = Decimal("0.0005"),
        allow_short: bool = False,
    ) -> None:
        self._cash = cash
        self._fee_rate = fee_rate
        self._slippage_rate = slippage_rate
        self._allow_short = allow_short

        self._positions: dict[Symbol, Position] = {}
        self._prices: dict[Symbol, Decimal] = {}
        self._fills: list[Fill] = []
        self._orders: dict[ClientOrderId, tuple[Order, OrderId]] = {}
        self._cancelled: set[OrderId] = set()
        self._seq = 0

    @property
    def name(self) -> str:
        return "paper"

    # -- market state ------------------------------------------------------

    def set_price(self, symbol: Symbol, price: Decimal) -> None:
        self._prices[symbol] = price

    def _price_of(self, symbol: Symbol) -> Decimal:
        if symbol not in self._prices:
            raise KeyError(f"no price set for {symbol}; call set_price() first")
        return self._prices[symbol]

    # -- account -----------------------------------------------------------

    def get_positions(self) -> dict[Symbol, Position]:
        return {s: p for s, p in self._positions.items() if not p.is_flat}

    def get_cash(self) -> Decimal:
        return self._cash

    def get_equity(self) -> Decimal:
        total = self._cash
        for symbol, pos in self._positions.items():
            if not pos.is_flat:
                total += pos.market_value(self._price_of(symbol))
        return total

    def get_fills(self, since: datetime) -> list[Fill]:
        if since.tzinfo is None:
            raise ValueError("since must be timezone-aware")
        return [f for f in self._fills if f.timestamp >= since]

    def get_order_id(self, client_order_id: ClientOrderId) -> OrderId | None:
        entry = self._orders.get(client_order_id)
        return None if entry is None else entry[1]

    # -- orders ------------------------------------------------------------

    def submit(self, order: Order) -> OrderId:
        # Idempotency (standing rule 6). An identical resubmission is a no-op
        # returning the original id; a conflicting one is a bug worth raising on.
        if (prior := self._orders.get(order.client_order_id)) is not None:
            prior_order, prior_id = prior
            if prior_order == order:
                return prior_id
            raise DuplicateOrderError(
                f"client_order_id {order.client_order_id!r} was already used for "
                f"a different order ({prior_order} != {order})"
            )

        price = self._fill_price(order)
        notional = order.quantity * price
        fee = notional * self._fee_rate

        current = self._positions.get(order.symbol)
        signed_qty = order.quantity * order.side.sign
        resulting = (current.quantity if current else Decimal(0)) + signed_qty

        if resulting < 0 and not self._allow_short:
            raise InsufficientFundsError(
                f"shorting disabled: {order.symbol} would go to {resulting}"
            )

        cash_delta = -notional if order.side is OrderSide.BUY else notional
        if self._cash + cash_delta - fee < 0:
            raise InsufficientFundsError(f"need {abs(cash_delta) + fee}, have {self._cash}")

        self._cash += cash_delta - fee
        self._positions[order.symbol] = self._apply(current, order.symbol, signed_qty, price)

        self._seq += 1
        order_id = OrderId(f"paper-{self._seq:08d}")
        self._orders[order.client_order_id] = (order, order_id)
        self._fills.append(
            Fill(
                order_id=order_id,
                client_order_id=order.client_order_id,
                symbol=order.symbol,
                side=order.side,
                quantity=order.quantity,
                price=price,
                fee=fee,
                timestamp=utcnow(),
            )
        )
        return order_id

    def cancel(self, order_id: OrderId) -> None:
        # Fills are immediate here, so there is never anything resting to pull.
        self._cancelled.add(order_id)

    # -- internals ---------------------------------------------------------

    def _fill_price(self, order: Order) -> Decimal:
        """Mid price, moved against you by the slippage rate."""
        base = self._price_of(order.symbol)
        adverse = Decimal(1) + self._slippage_rate * order.side.sign
        return base * adverse

    @staticmethod
    def _apply(
        current: Position | None, symbol: Symbol, signed_qty: Decimal, price: Decimal
    ) -> Position:
        if current is None or current.is_flat:
            return Position(symbol=symbol, quantity=signed_qty, avg_price=price)

        new_qty = current.quantity + signed_qty

        if new_qty == 0:
            return Position(symbol=symbol, quantity=Decimal(0), avg_price=Decimal(0))

        # Adding to a position averages the entry; reducing or flipping does not.
        same_direction = (current.quantity > 0) == (signed_qty > 0)
        if same_direction:
            cost = current.avg_price * current.quantity + price * signed_qty
            return Position(symbol=symbol, quantity=new_qty, avg_price=cost / new_qty)

        flipped = (current.quantity > 0) != (new_qty > 0)
        return Position(
            symbol=symbol,
            quantity=new_qty,
            avg_price=price if flipped else current.avg_price,
        )
