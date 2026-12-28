"""The ``Broker`` interface.

Keeping every venue behind this means swapping Alpaca paper for IBKR live is a
constructor change. It also makes ``PaperBroker`` possible, which is how the
backtest and live paths are proven to share code rather than merely resemble
each other.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Protocol, runtime_checkable

from quantx.types import ClientOrderId, Fill, Order, OrderId, Position, Symbol

__all__ = ["Broker", "DuplicateOrderError", "InsufficientFundsError", "OrderRejectedError"]


class OrderRejectedError(Exception):
    """The venue refused the order."""


class InsufficientFundsError(OrderRejectedError):
    """Not enough buying power."""


class DuplicateOrderError(OrderRejectedError):
    """A different order reused an existing ``client_order_id``.

    Resubmitting an *identical* order under the same id is not an error — that
    is what makes retries safe. Reusing the id for different terms is a bug.
    """


@runtime_checkable
class Broker(Protocol):
    """Order placement and account state."""

    @property
    def name(self) -> str: ...

    def get_positions(self) -> dict[Symbol, Position]: ...

    def get_equity(self) -> Decimal:
        """Cash plus the marked value of open positions."""
        ...

    def get_cash(self) -> Decimal: ...

    def submit(self, order: Order) -> OrderId:
        """Submit an order. **Must be idempotent on ``client_order_id``.**

        Standing rule 6: a retry after a network timeout must not double-fill.
        Implementations return the original ``OrderId`` when an id is reused
        with identical terms, and raise :class:`DuplicateOrderError` when it is
        reused with different ones.
        """
        ...

    def cancel(self, order_id: OrderId) -> None: ...

    def get_fills(self, since: datetime) -> list[Fill]: ...

    def get_order_id(self, client_order_id: ClientOrderId) -> OrderId | None:
        """Look up a prior submission. Used by the reconciliation loop to decide
        whether an order that timed out actually landed."""
        ...
