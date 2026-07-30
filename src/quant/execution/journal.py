"""Durable order journal.

**The one guarantee: an intent is on disk and fsynced before the order is
sent.** Everything about crash recovery follows from that. If the process dies
at the worst possible moment — between deciding to buy and learning whether the
venue got it — the row is already there, and reconciliation can ask the venue
what actually happened.

SQLite rather than a file of JSON lines because the guarantee needed is
*atomic commit*, not *append*. A half-written JSON line after a power cut is
indistinguishable from a truncated one, and the recovery path is then parsing
heuristics. ``synchronous=FULL`` costs a few milliseconds per cycle, which is
irrelevant for a system that trades daily bars and is the entire point.

Decimals are stored as TEXT. Money through a float is a silent rounding error
that only shows up in reconciliation, as a position that is off by 1e-9 and
never reconciles.
"""

from __future__ import annotations

import sqlite3
from bisect import bisect_left
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import blake2b
from pathlib import Path

from loguru import logger

from quant.execution.state import OrderRecord, OrderState
from quant.strategies.targets import PositionState
from quant.types import ClientOrderId, Fill, Order, OrderId, OrderSide, OrderType, Symbol

__all__ = ["OrderJournal"]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    client_order_id TEXT PRIMARY KEY,
    cycle_id        TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL,
    quantity        TEXT NOT NULL,
    order_type      TEXT NOT NULL,
    limit_price     TEXT,
    state           TEXT NOT NULL,
    broker_order_id TEXT,
    filled_quantity TEXT NOT NULL DEFAULT '0',
    avg_fill_price  TEXT,
    reason          TEXT NOT NULL DEFAULT '',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS orders_state ON orders (state);
CREATE INDEX IF NOT EXISTS orders_cycle ON orders (cycle_id);

CREATE TABLE IF NOT EXISTS cycles (
    cycle_id   TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    ended_at   TEXT,
    outcome    TEXT NOT NULL DEFAULT 'running'
);

-- Fills are facts and an order's filled quantity is derived from them. Storing
-- the quantity directly and incrementing it looks simpler and is wrong: venues
-- return the same fill from every `get_fills(since)` call, so each cycle would
-- add it again. Found by the recovery gate as "filled 20 exceeds ordered 10".
CREATE TABLE IF NOT EXISTS fills (
    fill_key        TEXT PRIMARY KEY,
    client_order_id TEXT NOT NULL,
    quantity        TEXT NOT NULL,
    price           TEXT NOT NULL,
    fee             TEXT NOT NULL,
    timestamp       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS fills_order ON fills (client_order_id);

-- Peak equity has to outlive the process or the kill switch is decorative:
-- with peak taken as *current* equity the drawdown is always zero and no
-- threshold can ever be crossed. Observed as a 72% drawdown reporting NORMAL
-- and the system trying to buy more.
CREATE TABLE IF NOT EXISTS equity (
    observed_at TEXT PRIMARY KEY,
    equity      TEXT NOT NULL
);

-- Positions this process did not create and is not responsible for. Without a
-- baseline every unexplained position is reported as drift on every cycle
-- forever, and permanent warnings are warnings nobody reads.
CREATE TABLE IF NOT EXISTS baseline (
    symbol      TEXT PRIMARY KEY,
    quantity    TEXT NOT NULL,
    accepted_at TEXT NOT NULL
);

-- Per-position stop state. The venue knows the quantity and the average price;
-- it does not know the high-water mark a trailing stop is measured from, and
-- that number cannot be recomputed from today's price. A process that restarts
-- without it resets every trailing stop to its initial level and gives back
-- gains it had already locked in, with no error and no log line.
CREATE TABLE IF NOT EXISTS positions (
    symbol      TEXT PRIMARY KEY,
    units       TEXT NOT NULL,
    entry_price TEXT NOT NULL,
    entry_time  TEXT NOT NULL,
    stop        TEXT NOT NULL,
    high_water  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
"""


def _bar_time(calendar: Sequence[datetime], bar: int) -> datetime:
    """The date of ``bar``, clamped into the calendar.

    A planned entry is stamped one bar ahead of the decision, and in live
    trading that bar is tomorrow — a session the panel does not contain yet.
    Clamping to the last known date is the honest approximation: it is the most
    recent day the process actually saw.
    """
    if not calendar:
        raise ValueError("cannot store position state against an empty calendar")
    return calendar[min(max(bar, 0), len(calendar) - 1)]


def _decimal(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


class OrderJournal:
    """Every order this process has ever intended, and what became of it."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """A connection with an explicit transaction around the whole block.

        ``isolation_level=None`` makes every statement its own commit, which is
        right for a single write and wrong for a replace-the-whole-table write:
        the DELETE lands, the process dies, and the table is simply empty. For
        ``positions`` that means every trailing stop's high-water mark is gone
        and the next cycle silently resets them to their initial levels.
        """
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=30.0)
        try:
            conn.row_factory = sqlite3.Row
            # WAL survives a killed process; FULL makes the commit itself durable
            # against power loss. Both are required for the guarantee above.
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            yield conn
        finally:
            conn.close()

    # -- writing ----------------------------------------------------------

    def record_intent(self, order: Order, cycle_id: str, *, reason: str = "") -> OrderRecord:
        """Write the intent to disk **before** the order is sent.

        Returns the existing row unchanged if this ``client_order_id`` has been
        seen, which is what makes a replayed cycle a no-op rather than a second
        order. Terms are compared: reusing an id for a different order is a bug
        in id derivation and must be loud.
        """
        existing = self.get(order.client_order_id)
        if existing is not None:
            if (
                existing.symbol != order.symbol
                or existing.side != order.side
                or existing.quantity != order.quantity
            ):
                raise ValueError(
                    f"{order.client_order_id} already journalled as "
                    f"{existing.side} {existing.quantity} {existing.symbol}, "
                    f"now asked for {order.side} {order.quantity} {order.symbol}"
                )
            logger.debug("intent {} already journalled, replaying", order.client_order_id)
            return existing

        now = datetime.now(UTC)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO orders (client_order_id, cycle_id, symbol, side, quantity, "
                "order_type, limit_price, state, reason, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    str(order.client_order_id),
                    cycle_id,
                    str(order.symbol),
                    order.side.value,
                    str(order.quantity),
                    order.order_type.value,
                    None if order.limit_price is None else str(order.limit_price),
                    OrderState.INTENT.value,
                    reason,
                    now.isoformat(),
                    now.isoformat(),
                ),
            )
        record = self.get(order.client_order_id)
        assert record is not None
        return record

    def update(
        self,
        client_order_id: ClientOrderId,
        state: OrderState,
        *,
        broker_order_id: OrderId | None = None,
        filled_quantity: Decimal | None = None,
        avg_fill_price: Decimal | None = None,
        reason: str | None = None,
    ) -> None:
        """Advance an order. Only the fields supplied are touched."""
        sets = ["state = ?", "updated_at = ?"]
        args: list[object] = [state.value, datetime.now(UTC).isoformat()]
        for column, value in (
            ("broker_order_id", None if broker_order_id is None else str(broker_order_id)),
            ("filled_quantity", None if filled_quantity is None else str(filled_quantity)),
            ("avg_fill_price", None if avg_fill_price is None else str(avg_fill_price)),
            ("reason", reason),
        ):
            if value is not None:
                sets.append(f"{column} = ?")
                args.append(value)
        args.append(str(client_order_id))

        with self._connect() as conn:
            cursor = conn.execute(
                f"UPDATE orders SET {', '.join(sets)} WHERE client_order_id = ?", args
            )
            if cursor.rowcount == 0:
                raise KeyError(f"no journalled order {client_order_id}")

    def record_fill(self, fill: Fill) -> bool:
        """Apply a fill once. True if it was new, False if already seen.

        Venues re-report fills on every query, so this has to be idempotent on
        the fill's identity rather than on when it was fetched. The order's
        filled quantity and average price are recomputed from the stored fills,
        never incremented in place.
        """
        record = self.get(fill.client_order_id)
        if record is None:
            raise KeyError(f"fill for unjournalled order {fill.client_order_id}")

        key = blake2b(
            "\x1f".join(
                [
                    str(fill.client_order_id),
                    fill.timestamp.isoformat(),
                    str(fill.quantity),
                    str(fill.price),
                ]
            ).encode("utf-8"),
            digest_size=16,
        ).hexdigest()

        # One transaction for the insert *and* the derived update. Under
        # `isolation_level=None` these were two separate autocommits, so a
        # process killed between them left the fill stored while the order
        # still read `filled_quantity = 0`.
        #
        # That state was unrecoverable: the retry's INSERT reported
        # `rowcount == 0`, the method returned early, and the order stayed
        # SUBMITTED with nothing filled forever. Reconciliation skips SUBMITTED
        # orders that already carry a venue id, so nothing else would have
        # noticed either.
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = conn.execute(
                    "INSERT OR IGNORE INTO fills "
                    "(fill_key, client_order_id, quantity, price, fee, timestamp) "
                    "VALUES (?,?,?,?,?,?)",
                    (
                        key,
                        str(fill.client_order_id),
                        str(fill.quantity),
                        str(fill.price),
                        str(fill.fee),
                        fill.timestamp.isoformat(),
                    ),
                )
                was_new = cursor.rowcount > 0

                # Recomputed even when the fill was already stored. The work is
                # a SELECT and an UPDATE over a handful of rows, and doing it
                # unconditionally means an order left inconsistent by an older
                # crash heals on the next pass instead of staying stuck.
                rows = conn.execute(
                    "SELECT quantity, price FROM fills WHERE client_order_id = ?",
                    (str(fill.client_order_id),),
                ).fetchall()

                quantity = sum((Decimal(r["quantity"]) for r in rows), Decimal(0))
                notional = sum(
                    (Decimal(r["quantity"]) * Decimal(r["price"]) for r in rows), Decimal(0)
                )
                average = notional / quantity if quantity else None
                state = OrderState.FILLED if quantity >= record.quantity else OrderState.PARTIAL

                conn.execute(
                    "UPDATE orders SET state = ?, filled_quantity = ?, avg_fill_price = ?, "
                    "updated_at = ? WHERE client_order_id = ?",
                    (
                        state.value,
                        str(quantity),
                        None if average is None else str(average),
                        datetime.now(UTC).isoformat(),
                        str(fill.client_order_id),
                    ),
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

        if quantity > record.quantity:
            logger.error(
                "OVERFILL on {}: venue filled {} against an order for {}. This needs a "
                "human — it means a duplicate reached the venue or the venue erred.",
                fill.client_order_id,
                quantity,
                record.quantity,
            )
        return was_new

    # -- reading ----------------------------------------------------------

    def get(self, client_order_id: ClientOrderId) -> OrderRecord | None:
        with (
            self._connect() as conn,
            closing(
                conn.execute(
                    "SELECT * FROM orders WHERE client_order_id = ?", (str(client_order_id),)
                )
            ) as cursor,
        ):
            row = cursor.fetchone()
        return None if row is None else self._to_record(row)

    def unresolved(self) -> list[OrderRecord]:
        """Orders whose true state lives at the venue rather than here.

        This is the recovery worklist: everything that is not terminal, oldest
        first, so a restart resolves them in the order they were created.
        """
        states = [s.value for s in OrderState if s.needs_reconciliation]
        placeholders = ",".join("?" * len(states))
        with (
            self._connect() as conn,
            closing(
                conn.execute(
                    f"SELECT * FROM orders WHERE state IN ({placeholders}) ORDER BY created_at",
                    states,
                )
            ) as cursor,
        ):
            return [self._to_record(r) for r in cursor.fetchall()]

    def filled(self) -> list[OrderRecord]:
        """Every order that put quantity on the book, wholly or partly.

        Summing these is how the journal's view of the account is derived, which
        reconciliation compares against the venue's.
        """
        with (
            self._connect() as conn,
            closing(
                conn.execute(
                    "SELECT * FROM orders WHERE state IN (?,?) ORDER BY created_at",
                    (OrderState.FILLED.value, OrderState.PARTIAL.value),
                )
            ) as cursor,
        ):
            return [self._to_record(r) for r in cursor.fetchall()]

    def net_quantity(self) -> dict[Symbol, Decimal]:
        """Signed quantity per symbol implied by every fill on record."""
        net: dict[Symbol, Decimal] = {}
        for record in self.filled():
            signed = record.filled_quantity * record.side.sign
            net[record.symbol] = net.get(record.symbol, Decimal(0)) + signed
        return {symbol: quantity for symbol, quantity in net.items() if quantity != 0}

    def for_cycle(self, cycle_id: str) -> list[OrderRecord]:
        with (
            self._connect() as conn,
            closing(
                conn.execute(
                    "SELECT * FROM orders WHERE cycle_id = ? ORDER BY created_at", (cycle_id,)
                )
            ) as cursor,
        ):
            return [self._to_record(r) for r in cursor.fetchall()]

    # -- equity -----------------------------------------------------------

    def record_equity(self, equity: Decimal, *, at: datetime | None = None) -> None:
        """Append an equity observation. One per cycle is enough."""
        moment = at or datetime.now(UTC)
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO equity (observed_at, equity) VALUES (?,?)",
                (moment.isoformat(), str(equity)),
            )

    def peak_equity(self, *, at_least: Decimal | None = None) -> Decimal | None:
        """Highest equity ever recorded, which is what drawdown is measured from.

        Returns ``None`` on an empty history so a caller can tell "no peak yet"
        from "peak of zero". ``at_least`` folds in a value not yet written,
        which is how the current cycle's equity participates in its own peak.
        """
        with (
            self._connect() as conn,
            closing(conn.execute("SELECT equity FROM equity")) as cursor,
        ):
            values = [Decimal(row["equity"]) for row in cursor.fetchall()]
        if at_least is not None:
            values.append(at_least)
        return max(values) if values else None

    def equity_history(self) -> list[tuple[datetime, Decimal]]:
        with (
            self._connect() as conn,
            closing(
                conn.execute("SELECT observed_at, equity FROM equity ORDER BY observed_at")
            ) as cursor,
        ):
            return [
                (datetime.fromisoformat(r["observed_at"]), Decimal(r["equity"]))
                for r in cursor.fetchall()
            ]

    # -- baseline ---------------------------------------------------------

    def set_baseline(self, positions: dict[Symbol, Decimal]) -> None:
        """Accept these positions as not this process's doing.

        Deliberately explicit — nothing calls this automatically. Adopting a
        baseline silently would turn "something moved the account" into
        "everything is fine", which is the one conclusion that must never be
        reached without a human.
        """
        now = datetime.now(UTC).isoformat()
        with self._transaction() as conn:
            conn.execute("DELETE FROM baseline")
            conn.executemany(
                "INSERT INTO baseline (symbol, quantity, accepted_at) VALUES (?,?,?)",
                [(str(s), str(q), now) for s, q in positions.items()],
            )

    def baseline(self) -> dict[Symbol, Decimal]:
        with (
            self._connect() as conn,
            closing(conn.execute("SELECT symbol, quantity FROM baseline")) as cursor,
        ):
            return {Symbol(r["symbol"]): Decimal(r["quantity"]) for r in cursor.fetchall()}

    # -- position state ---------------------------------------------------

    def save_positions(
        self, positions: Mapping[Symbol, PositionState], *, calendar: Sequence[datetime]
    ) -> None:
        """Replace the recorded stop state with ``positions``.

        Written as a whole set rather than per symbol: the planner produces the
        complete book each cycle, and a partial update would leave a closed
        position's stop state behind to be re-adopted on the next restart.

        **Entry is stored as a date, not a bar index.** ``entry_bar`` is a
        position in whichever panel was loaded, and a panel that gains a symbol
        with earlier history, or is loaded from a different start date, renumbers
        every bar. A stored index would then point at the wrong day and the
        "no stop on the entry bar" rule would protect the wrong position. The
        date is stable; the index is derived from it on the way back in.
        """
        now = datetime.now(UTC).isoformat()
        with self._transaction() as conn:
            conn.execute("DELETE FROM positions")
            conn.executemany(
                "INSERT INTO positions "
                "(symbol, units, entry_price, entry_time, stop, high_water, updated_at) "
                "VALUES (?,?,?,?,?,?,?)",
                [
                    (
                        str(symbol),
                        repr(state.units),
                        repr(state.entry_price),
                        _bar_time(calendar, state.entry_bar).isoformat(),
                        repr(state.stop),
                        repr(state.high_water),
                        now,
                    )
                    for symbol, state in positions.items()
                ],
            )

    def positions(self, *, calendar: Sequence[datetime]) -> dict[Symbol, PositionState]:
        """Stop state as of the last cycle that saved it.

        ``entry_bar`` is resolved against ``calendar``, so the returned state is
        correct for the panel being used now rather than the one that wrote it.

        ``repr`` round-trips a float exactly, so a stop read back here is the
        stop that was written — not a decimal approximation of it that could
        drift a position's exit by a bar.
        """
        with (
            self._connect() as conn,
            closing(
                conn.execute(
                    "SELECT symbol, units, entry_price, entry_time, stop, high_water FROM positions"
                )
            ) as cursor,
        ):
            return {
                Symbol(row["symbol"]): PositionState(
                    symbol=Symbol(row["symbol"]),
                    units=float(row["units"]),
                    entry_price=float(row["entry_price"]),
                    entry_bar=bisect_left(calendar, datetime.fromisoformat(row["entry_time"])),
                    stop=float(row["stop"]),
                    high_water=float(row["high_water"]),
                )
                for row in cursor.fetchall()
            }

    # -- cycles -----------------------------------------------------------

    def start_cycle(self, cycle_id: str) -> bool:
        """Mark a cycle as running. False if it has been started before.

        A cycle id that already exists means this is a replay — the same trading
        day being processed twice — which is safe but worth knowing about.
        """
        with self._connect() as conn:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO cycles (cycle_id, started_at) VALUES (?,?)",
                (cycle_id, datetime.now(UTC).isoformat()),
            )
            return cursor.rowcount == 1

    def end_cycle(self, cycle_id: str, outcome: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE cycles SET ended_at = ?, outcome = ? WHERE cycle_id = ?",
                (datetime.now(UTC).isoformat(), outcome, cycle_id),
            )

    def unfinished_cycles(self) -> list[str]:
        with (
            self._connect() as conn,
            closing(
                conn.execute(
                    "SELECT cycle_id FROM cycles WHERE ended_at IS NULL ORDER BY started_at"
                )
            ) as cursor,
        ):
            return [row["cycle_id"] for row in cursor.fetchall()]

    # -- mapping ----------------------------------------------------------

    @staticmethod
    def _to_record(row: sqlite3.Row) -> OrderRecord:
        broker_id = row["broker_order_id"]
        return OrderRecord(
            client_order_id=ClientOrderId(row["client_order_id"]),
            cycle_id=row["cycle_id"],
            symbol=Symbol(row["symbol"]),
            side=OrderSide(row["side"]),
            quantity=Decimal(row["quantity"]),
            order_type=OrderType(row["order_type"]),
            limit_price=_decimal(row["limit_price"]),
            state=OrderState(row["state"]),
            broker_order_id=None if broker_id is None else OrderId(broker_id),
            filled_quantity=Decimal(row["filled_quantity"]),
            avg_fill_price=_decimal(row["avg_fill_price"]),
            reason=row["reason"],
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
        )
