"""Order lifecycle.

The states exist to answer one question after a crash: **did this order reach
the venue?** Everything else is bookkeeping.

::

    INTENT ──submit()──> SUBMITTED ──┬──> FILLED
       │                             ├──> PARTIAL ──> FILLED / CANCELLED
       │                             ├──> REJECTED
       │                             └──> CANCELLED
       │
       └── crash here ──> UNKNOWN ──(reconcile)──> SUBMITTED / INTENT

``INTENT`` is written to disk **before** the network call and is the whole point
of the journal. A process killed between writing the intent and receiving a
response leaves a row saying "I was about to send this", which reconciliation
can resolve against the venue. Without that row there is no way to distinguish
"never sent" from "sent, and the reply was lost" — and guessing either way is a
duplicate position or a missing one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum

from quantx.types import ClientOrderId, OrderId, OrderSide, OrderType, Symbol

__all__ = ["OrderRecord", "OrderState"]


class OrderState(StrEnum):
    INTENT = "intent"
    """Journalled, not yet known to have reached the venue."""

    SUBMITTED = "submitted"
    """The venue acknowledged it and returned an order id."""

    PARTIAL = "partial"
    FILLED = "filled"
    REJECTED = "rejected"
    CANCELLED = "cancelled"

    UNKNOWN = "unknown"
    """Submission raised something that is not a rejection — a timeout, a
    dropped connection. The order may or may not exist at the venue, and only
    the venue can say. Never resubmit from here without asking."""

    @property
    def is_terminal(self) -> bool:
        return self in {OrderState.FILLED, OrderState.REJECTED, OrderState.CANCELLED}

    @property
    def needs_reconciliation(self) -> bool:
        """States whose true status lives at the venue, not here."""
        return not self.is_terminal


@dataclass(frozen=True, slots=True)
class OrderRecord:
    """One row of the journal: an order and everything known about its fate."""

    client_order_id: ClientOrderId
    cycle_id: str
    symbol: Symbol
    side: OrderSide
    quantity: Decimal
    order_type: OrderType
    state: OrderState
    created_at: datetime
    updated_at: datetime
    limit_price: Decimal | None = None
    broker_order_id: OrderId | None = None
    filled_quantity: Decimal = Decimal(0)
    avg_fill_price: Decimal | None = None
    reason: str = ""

    venue: str = ""
    """Which broker holds this order, from ``Broker.name``.

    A journal is shared by every tool that opens the state directory, and
    reconciliation asks *a* broker whether it has each order. Nothing recorded
    which broker an order was sent to, so pointing any tool at the wrong venue
    made every live order "confirmed absent" and rewrote it back to ``INTENT``.
    Observed: ``quantx status``, which defaults to the paper broker and
    advertises itself as read-only, silently did exactly that to ten live
    Alpaca orders. Thirty-six hours later they would have been marked stale and
    re-placed, against positions the venue already held.

    Empty means a row written before this column existed. Those are adopted by
    whichever venue first reconciles them rather than blocking, because a
    migration must not make an existing journal unopenable — but a row that
    names a *different* venue is refused, loudly.
    """

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError(f"quantity must be positive, got {self.quantity}")
        if self.filled_quantity < 0:
            raise ValueError(f"filled_quantity must not be negative, got {self.filled_quantity}")
        for stamp in (self.created_at, self.updated_at):
            if stamp.tzinfo is None:
                raise ValueError("timestamps must be timezone-aware")

    @property
    def remaining(self) -> Decimal:
        return max(Decimal(0), self.quantity - self.filled_quantity)

    @property
    def is_overfilled(self) -> bool:
        """The venue filled more than was asked for.

        A real and serious event — a duplicate submission that got through, or a
        venue-side error — and it needs a human. It is deliberately **not** a
        constructor error: this record is read back from disk, and raising here
        would mean one bad row makes the journal permanently unreadable, taking
        reconciliation and ``quantx status`` down with it. Bad persisted state must
        be reportable, not fatal, or there is no way left to look at it.
        """
        return self.filled_quantity > self.quantity
