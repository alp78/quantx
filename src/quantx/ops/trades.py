"""Closed round trips, matched FIFO out of the order journal's own fills.

Derived rather than recorded. The alternative — writing a trade row when a
position closes — needs the cycle to notice the closure at the moment it
happens, and the moment it happens is exactly when the system is least reliable:
mid-recovery, mid-reconciliation, or on a fill that arrived days late. Deriving
from fills means the answer is recomputed from the durable record every run, so
a missed cycle produces a late trade row rather than a missing one.

**Reads the journal, writes only to the metrics database.** The connection is
``mode=ro`` for the same reason :mod:`quantx.web.queries` is: the live path is one
writer, and that is what makes replaying a ``cycle_id`` safe.

FIFO rather than average cost because the venue reports fills, not lots, and
FIFO is what the Swiss tax treatment of a private investor's securities assumes.
Fractional quantities make partial closes routine — a sell of 0.6 units against
two buys of 0.4 splits into two trades, which is correct and is why the matcher
cannot simply pair orders.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import blake2b
from pathlib import Path
from typing import Any

from quantx.types import Symbol

__all__ = ["Trade", "closed_trades"]


@dataclass(frozen=True, slots=True)
class Trade:
    symbol: Symbol
    quantity: Decimal
    entry_at: datetime
    exit_at: datetime
    entry_price: Decimal
    exit_price: Decimal

    exit_order_id: str = ""
    """The closing leg's ``client_order_id``, which is how the *reason* for this
    exit is found later.

    Deliberately **not** part of :attr:`trade_id`. One sell can close several
    FIFO lots, so the closing order is shared between the trades it produced and
    could not identify them anyway; and a trade id that moved when an order was
    re-keyed would orphan every row already written."""

    @property
    def pnl(self) -> Decimal:
        return (self.exit_price - self.entry_price) * self.quantity

    @property
    def return_pct(self) -> float:
        if self.entry_price <= 0:
            return 0.0
        return float((self.exit_price - self.entry_price) / self.entry_price)

    @property
    def days_held(self) -> int:
        return max(0, (self.exit_at - self.entry_at).days)

    @property
    def trade_id(self) -> str:
        """Stable across recomputation, so re-deriving upserts instead of
        duplicating. Derived from the closing leg's identity rather than a
        counter, which would renumber every trade if one earlier fill were ever
        corrected."""
        material = (
            f"{self.symbol}|{self.entry_at.isoformat()}|{self.exit_at.isoformat()}"
            f"|{self.quantity}|{self.entry_price}|{self.exit_price}"
        )
        return blake2b(material.encode(), digest_size=8).hexdigest()

    def as_row(
        self,
        *,
        mfe: float | None = None,
        mae: float | None = None,
        exit_reason: str | None = None,
    ) -> dict[str, Any]:
        return {
            "trade_id": self.trade_id,
            "symbol": str(self.symbol),
            "quantity": str(self.quantity),
            "entry_at": self.entry_at.isoformat(),
            "exit_at": self.exit_at.isoformat(),
            "entry_price": str(self.entry_price),
            "exit_price": str(self.exit_price),
            "pnl": str(self.pnl),
            "return_pct": self.return_pct,
            "days_held": self.days_held,
            "mfe": mfe,
            "mae": mae,
            "exit_reason": exit_reason,
        }


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def closed_trades(journal_path: Path) -> list[Trade]:
    """Every completed round trip in the journal, oldest close first.

    An open position simply produces no row: its buy lot stays on the queue.
    A sell with nothing to match against — which means a position this process
    did not open, or a journal restored from an incomplete backup — is skipped
    rather than fabricating an entry price, because a trade whose entry is a
    guess is worse than a trade that is missing.
    """
    if not Path(journal_path).is_file():
        return []
    conn = sqlite3.connect(f"file:{journal_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT o.symbol, o.side, f.client_order_id, f.quantity, f.price, f.timestamp
              FROM fills f
              JOIN orders o ON o.client_order_id = f.client_order_id
             ORDER BY f.timestamp, f.fill_key
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()

    lots: dict[str, deque[list[Any]]] = defaultdict(deque)
    trades: list[Trade] = []
    for row in rows:
        symbol, quantity, price = row["symbol"], Decimal(row["quantity"]), Decimal(row["price"])
        at = _time(row["timestamp"])
        if quantity <= 0:
            continue
        if str(row["side"]).lower().startswith("b"):
            lots[symbol].append([quantity, price, at])
            continue

        remaining = quantity
        queue = lots[symbol]
        while remaining > 0 and queue:
            lot = queue[0]
            matched = min(remaining, lot[0])
            trades.append(
                Trade(
                    symbol=Symbol(symbol),
                    quantity=matched,
                    entry_at=lot[2],
                    exit_at=at,
                    entry_price=lot[1],
                    exit_price=price,
                    exit_order_id=str(row["client_order_id"] or ""),
                )
            )
            lot[0] -= matched
            remaining -= matched
            if lot[0] <= 0:
                queue.popleft()

    trades.sort(key=lambda t: t.exit_at)
    return trades
