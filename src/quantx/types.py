"""Core domain types.

Conventions that hold across the whole codebase:

* **All timestamps are timezone-aware UTC.** A naive datetime anywhere in this
  system is a bug — it is one of the quieter routes to a look-ahead error, so
  ruff's DTZ rules are enabled to catch them at lint time.
* **Market data is ``float``; money and quantities are ``Decimal``.**
  Analysis over millions of bars needs float for speed and pandas compatibility.
  Order sizes and account balances need exactness. The boundary is the broker.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Final, NewType

__all__ = [
    "OHLCV_COLUMNS",
    "UTC",
    "ClientOrderId",
    "Fill",
    "Order",
    "OrderId",
    "OrderSide",
    "OrderType",
    "Position",
    "Symbol",
    "Timeframe",
    "utcnow",
]

Symbol = NewType("Symbol", str)
OrderId = NewType("OrderId", str)
ClientOrderId = NewType("ClientOrderId", str)

#: Canonical column order for every OHLCV frame in the system.
OHLCV_COLUMNS: Final[tuple[str, ...]] = ("open", "high", "low", "close", "volume")

#: Ratio of the adjusted close to the price actually traded that day, so that
#: ``close / adj_factor`` recovers the raw price and ``volume * adj_factor`` the
#: raw volume. 1.0 for venues that do not adjust, such as crypto.
#:
#: Nominal thresholds must be applied to the raw price, never the adjusted one.
#: Bensdorp's $5 minimum is about the price on the screen that day; measured
#: against adjusted prices it excludes AAPL until October 2007, because the
#: stocks that split most are exactly the ones a momentum system wants.
ADJ_FACTOR: Final[str] = "adj_factor"

#: Name of the index on every OHLCV frame.
TIMESTAMP_INDEX: Final[str] = "timestamp"


def utcnow() -> datetime:
    """Current time, timezone-aware UTC.

    Use this rather than ``datetime.now()`` so tests can freeze it.
    """
    return datetime.now(UTC)


class Timeframe(StrEnum):
    """Bar interval. Values are the ccxt-compatible strings."""

    M1 = "1m"
    M5 = "5m"
    M15 = "15m"
    M30 = "30m"
    H1 = "1h"
    H4 = "4h"
    D1 = "1d"
    W1 = "1w"

    @property
    def delta(self) -> timedelta:
        """Duration of one bar."""
        n = int(self.value[:-1])
        unit = self.value[-1]
        match unit:
            case "m":
                return timedelta(minutes=n)
            case "h":
                return timedelta(hours=n)
            case "d":
                return timedelta(days=n)
            case "w":
                return timedelta(weeks=n)
            case _:  # pragma: no cover - unreachable while the enum is closed
                raise ValueError(f"unhandled timeframe unit: {unit!r}")

    @property
    def milliseconds(self) -> int:
        """Duration of one bar in milliseconds (ccxt's unit)."""
        return int(self.delta.total_seconds() * 1000)

    @property
    def pandas_freq(self) -> str:
        """Equivalent pandas offset alias, for building an expected bar grid."""
        n = self.value[:-1]
        unit = self.value[-1]
        return {"m": f"{n}min", "h": f"{n}h", "d": f"{n}D", "w": f"{n}W"}[unit]


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"

    @property
    def sign(self) -> int:
        """+1 for buy, -1 for sell. Useful for signed quantity arithmetic."""
        return 1 if self is OrderSide.BUY else -1


class OrderType(StrEnum):
    MARKET = "market"
    LIMIT = "limit"


@dataclass(frozen=True, slots=True)
class Order:
    """An order request.

    ``client_order_id`` is the idempotency key (standing rule 6). The same id
    submitted twice must never produce two fills — a retry after a network
    timeout is otherwise a duplicate position.
    """

    symbol: Symbol
    side: OrderSide
    quantity: Decimal
    client_order_id: ClientOrderId
    order_type: OrderType = OrderType.MARKET
    limit_price: Decimal | None = None

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError(f"quantity must be positive, got {self.quantity}")
        if self.order_type is OrderType.LIMIT and self.limit_price is None:
            raise ValueError("limit order requires limit_price")
        if self.order_type is OrderType.MARKET and self.limit_price is not None:
            raise ValueError("market order must not carry a limit_price")


@dataclass(frozen=True, slots=True)
class Fill:
    """A completed (possibly partial) execution."""

    order_id: OrderId
    client_order_id: ClientOrderId
    symbol: Symbol
    side: OrderSide
    quantity: Decimal
    price: Decimal
    fee: Decimal
    timestamp: datetime

    def __post_init__(self) -> None:
        if self.timestamp.tzinfo is None:
            raise ValueError("Fill.timestamp must be timezone-aware")

    @property
    def notional(self) -> Decimal:
        return self.quantity * self.price


@dataclass(frozen=True, slots=True)
class Position:
    """A held position. ``quantity`` is signed: negative means short."""

    symbol: Symbol
    quantity: Decimal
    avg_price: Decimal

    @property
    def is_flat(self) -> bool:
        return self.quantity == 0

    @property
    def is_short(self) -> bool:
        return self.quantity < 0

    def market_value(self, price: Decimal) -> Decimal:
        return self.quantity * price

    def unrealised_pnl(self, price: Decimal) -> Decimal:
        return (price - self.avg_price) * self.quantity
