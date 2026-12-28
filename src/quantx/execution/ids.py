"""Deterministic client order ids.

The idempotency key has to be **derivable from the decision, not generated at
submission time.** A UUID minted when the order is sent is useless after a
crash: the replayed cycle mints a different one, the venue sees a new order, and
the position doubles. Deriving it from what the strategy decided means the
replay computes the same id, the journal recognises it, and the venue's own
idempotency catches anything that slipped past both.

The inputs are exactly the things that identify a decision:

* ``cycle_id`` — which run this belongs to, normally the bar's date
* ``system`` — which strategy asked, so two systems wanting the same symbol on
  the same day are two orders and not a collision
* ``symbol`` and ``side``

``attempt`` exists for the deliberate case where the same decision must be sent
again — a partial fill being topped up — and must never be incremented merely
to get past a rejection, which would defeat the whole mechanism.
"""

from __future__ import annotations

from hashlib import blake2b

from quantx.types import ClientOrderId, OrderSide, Symbol

__all__ = ["MAX_ID_LENGTH", "client_order_id"]

#: Binance allows 36 characters, IBKR and Alpaca more. Staying under the
#: smallest keeps one id format across every venue.
MAX_ID_LENGTH = 36

_DIGEST_BYTES = 6  # 12 hex characters


def client_order_id(
    cycle_id: str,
    system: str,
    symbol: Symbol,
    side: OrderSide,
    *,
    attempt: int = 0,
) -> ClientOrderId:
    """A stable id for one decision.

    The same arguments always give the same id, on any machine and in any
    process — no randomness, no clock, no insertion order.
    """
    if not cycle_id or not system:
        raise ValueError("cycle_id and system must be non-empty")
    if attempt < 0:
        raise ValueError(f"attempt must not be negative, got {attempt}")

    canonical = "\x1f".join([cycle_id, system, str(symbol), side.value, str(attempt)])
    digest = blake2b(canonical.encode("utf-8"), digest_size=_DIGEST_BYTES).hexdigest()

    # Keep the cycle readable in venue-side order lists; the digest carries the
    # rest. Truncating the cycle cannot cause a collision because the full value
    # is inside the digest.
    prefix = "".join(c for c in cycle_id if c.isalnum())[:16]
    return ClientOrderId(f"q{prefix}-{digest}"[:MAX_ID_LENGTH])
