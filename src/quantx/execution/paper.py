"""Simulated broker for tests and paper trading.

Fills immediately at a price you supply, with configurable proportional costs.
Deliberately pessimistic: slippage always works against you, because a paper
broker that flatters you is worse than none at all.

**Optionally durable.** Given a ``state_path`` it writes its whole state after
every mutation, which two things depend on: the plan's two months of paper
trading, which must survive a restart to mean anything, and the crash-recovery
gate, which needs a venue that remembers what it accepted after the process that
sent it has been killed. An in-memory venue would forget in exactly the way a
real one does not, making the test prove nothing.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from quantx.execution.broker import DuplicateOrderError, InsufficientFundsError
from quantx.types import (
    ClientOrderId,
    Fill,
    Order,
    OrderId,
    OrderSide,
    OrderType,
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
        state_path: Path | None = None,
    ) -> None:
        self._cash = cash
        self._fee_rate = fee_rate
        self._slippage_rate = slippage_rate
        self._allow_short = allow_short
        self._state_path = None if state_path is None else Path(state_path)

        self._positions: dict[Symbol, Position] = {}
        self._prices: dict[Symbol, Decimal] = {}
        self._fills: list[Fill] = []
        self._orders: dict[ClientOrderId, tuple[Order, OrderId]] = {}
        self._cancelled: set[OrderId] = set()
        self._seq = 0

        if self._state_path is not None and self._state_path.exists():
            self._load()

    # -- durability --------------------------------------------------------

    def _save(self) -> None:
        """Atomic replace, so a kill mid-write cannot truncate the file."""
        if self._state_path is None:
            return
        payload = {
            "cash": str(self._cash),
            "seq": self._seq,
            "prices": {str(s): str(p) for s, p in self._prices.items()},
            "positions": [
                {"symbol": str(s), "quantity": str(p.quantity), "avg_price": str(p.avg_price)}
                for s, p in self._positions.items()
            ],
            "orders": [
                {
                    "client_order_id": str(cid),
                    "order_id": str(oid),
                    "symbol": str(o.symbol),
                    "side": o.side.value,
                    "quantity": str(o.quantity),
                    "order_type": o.order_type.value,
                    "limit_price": None if o.limit_price is None else str(o.limit_price),
                }
                for cid, (o, oid) in self._orders.items()
            ],
            "fills": [
                {
                    "order_id": str(f.order_id),
                    "client_order_id": str(f.client_order_id),
                    "symbol": str(f.symbol),
                    "side": f.side.value,
                    "quantity": str(f.quantity),
                    "price": str(f.price),
                    "fee": str(f.fee),
                    "timestamp": f.timestamp.isoformat(),
                }
                for f in self._fills
            ],
            "cancelled": [str(o) for o in self._cancelled],
        }
        self._state_path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(
            dir=self._state_path.parent, prefix=self._state_path.name, suffix=".tmp"
        )
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as fh:
                json.dump(payload, fh)
                fh.flush()
                os.fsync(fh.fileno())
            Path(temporary).replace(self._state_path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise

    def _load(self) -> None:
        assert self._state_path is not None
        payload = json.loads(self._state_path.read_text(encoding="utf-8"))
        self._cash = Decimal(payload["cash"])
        self._seq = int(payload["seq"])
        self._prices = {Symbol(s): Decimal(p) for s, p in payload["prices"].items()}
        self._positions = {
            Symbol(p["symbol"]): Position(
                symbol=Symbol(p["symbol"]),
                quantity=Decimal(p["quantity"]),
                avg_price=Decimal(p["avg_price"]),
            )
            for p in payload["positions"]
        }
        self._orders = {
            ClientOrderId(o["client_order_id"]): (
                Order(
                    symbol=Symbol(o["symbol"]),
                    side=OrderSide(o["side"]),
                    quantity=Decimal(o["quantity"]),
                    client_order_id=ClientOrderId(o["client_order_id"]),
                    order_type=OrderType(o["order_type"]),
                    limit_price=None if o["limit_price"] is None else Decimal(o["limit_price"]),
                ),
                OrderId(o["order_id"]),
            )
            for o in payload["orders"]
        }
        self._fills = [
            Fill(
                order_id=OrderId(f["order_id"]),
                client_order_id=ClientOrderId(f["client_order_id"]),
                symbol=Symbol(f["symbol"]),
                side=OrderSide(f["side"]),
                quantity=Decimal(f["quantity"]),
                price=Decimal(f["price"]),
                fee=Decimal(f["fee"]),
                timestamp=datetime.fromisoformat(f["timestamp"]),
            )
            for f in payload["fills"]
        ]
        self._cancelled = {OrderId(o) for o in payload["cancelled"]}

    @property
    def name(self) -> str:
        return "paper"

    # -- market state ------------------------------------------------------

    def set_price(self, symbol: Symbol, price: Decimal) -> None:
        self._prices[symbol] = price
        self._save()

    def set_prices(self, prices: Mapping[Symbol, Decimal]) -> None:
        """Mark many symbols at once, writing the state once.

        The nightly cycle hands over the close of every symbol it loaded;
        through :meth:`set_price` that would be one file write per symbol.
        """
        self._prices.update(prices)
        self._save()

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
        # After the fill is recorded, before the caller is told. A kill between
        # these two lines is the case the recovery gate exists for: the venue
        # has the order and the caller does not know it.
        self._save()
        return order_id

    def cancel(self, order_id: OrderId) -> None:
        # Fills are immediate here, so there is never anything resting to pull.
        self._cancelled.add(order_id)
        self._save()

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
