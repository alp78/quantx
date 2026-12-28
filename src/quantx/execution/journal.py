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
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from hashlib import blake2b
from pathlib import Path

from loguru import logger

from quantx.execution.state import OrderRecord, OrderState
from quantx.strategies.targets import PositionState
from quantx.types import ClientOrderId, Fill, Order, OrderId, OrderSide, OrderType, Symbol

__all__ = ["Halt", "OrderJournal"]


@dataclass(frozen=True, slots=True)
class Halt:
    """A flatten that fired and has not been cleared."""

    halted_at: datetime
    cycle_id: str
    reason: str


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
    updated_at      TEXT NOT NULL,
    -- Which broker holds this order. Reconciliation asks one broker whether it
    -- has each order and rewrites the ones it does not recognise; without this
    -- column, asking the wrong broker rewrote live orders as never-sent. See
    -- OrderRecord.venue.
    venue           TEXT NOT NULL DEFAULT ''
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

-- Where the drawdown peak is measured from.
--
-- Clearing a halt has to move the peak, or the switch re-trips on the next
-- cycle and the halt was never really cleared. Deleting equity rows would do
-- it and would also destroy the record the dashboard draws, so the epoch moves
-- instead and the history stays.
CREATE TABLE IF NOT EXISTS peak_epoch (
    id    INTEGER PRIMARY KEY CHECK (id = 1),
    since TEXT NOT NULL
);

-- A flatten that has fired and not been cleared by a human.
--
-- Without this the kill switch is a one-way door. FLATTEN sells the book, so
-- equity becomes cash at roughly (1 - flatten_at) of peak; peak never falls and
-- cash never rises, so the drawdown stays above the threshold and every later
-- cycle flattens an empty book, places nothing, and exits 0. The system stops
-- trading permanently and reports success while doing it.
CREATE TABLE IF NOT EXISTS halts (
    halted_at  TEXT PRIMARY KEY,
    cycle_id   TEXT NOT NULL,
    reason     TEXT NOT NULL,
    cleared_at TEXT,
    note       TEXT NOT NULL DEFAULT ''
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


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring an existing journal up to the current schema.

    ``CREATE TABLE IF NOT EXISTS`` does nothing to a table that already exists,
    so a column added to ``_SCHEMA`` never reaches a journal written by an
    earlier version — and the journal in production is precisely the one that
    must not be recreated.

    Additive only, and each step is guarded by what is already there, so
    running it on an up-to-date journal is a no-op.
    """
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(orders)")}
    if "venue" not in columns:
        conn.execute("ALTER TABLE orders ADD COLUMN venue TEXT NOT NULL DEFAULT ''")
        logger.info("journal migrated: orders.venue added")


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
            _migrate(conn)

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

    def record_intent(
        self, order: Order, cycle_id: str, *, venue: str, reason: str = ""
    ) -> OrderRecord:
        """Write the intent to disk **before** the order is sent.

        Returns the existing row unchanged if this ``client_order_id`` has been
        seen, which is what makes a replayed cycle a no-op rather than a second
        order. Terms are compared: reusing an id for a different order is a bug
        in id derivation and must be loud. ``venue`` is part of the terms — the
        same id against a different broker is a different order.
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
            if existing.venue and existing.venue != venue:
                raise ValueError(
                    f"{order.client_order_id} already journalled against "
                    f"{existing.venue}, now asked for {venue}. The same id at two "
                    "venues is two orders, not a replay."
                )
            logger.debug("intent {} already journalled, replaying", order.client_order_id)
            return existing

        now = datetime.now(UTC)
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO orders (client_order_id, cycle_id, symbol, side, quantity, "
                "order_type, limit_price, state, reason, created_at, updated_at, venue) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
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
                    venue,
                ),
            )
        record = self.get(order.client_order_id)
        assert record is not None
        return record

    def adopt_venue(self, client_order_id: ClientOrderId, venue: str) -> None:
        """Claim a row that predates the ``venue`` column.

        Only ever fills a blank. A row that already names a venue is never
        reassigned here — that case is a mismatch, and it belongs to whoever is
        reconciling, not to the journal.
        """
        with self._connect() as conn:
            conn.execute(
                "UPDATE orders SET venue = ? WHERE client_order_id = ? AND venue = ''",
                (venue, str(client_order_id)),
            )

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

    def working_quantity(self) -> dict[Symbol, Decimal]:
        """Signed quantity already working at the venue, per symbol.

        Position sizing compares a target against what the venue *holds*, which
        silently ignores what it is already being asked to buy. A daily-bar
        system submits after the close, so overnight — and across a whole
        weekend — the orders are live and the positions are still zero. The next
        cycle then derives a fresh ``client_order_id`` from its own cycle id,
        sees a flat account, and sends the entire book a second time.

        ``INTENT`` is excluded: reconciliation has confirmed those absent at the
        venue, so they are not working. ``UNKNOWN`` is included, because it may
        be working and sending more on the assumption that it is not is the
        expensive way to find out.
        """
        live = {OrderState.SUBMITTED, OrderState.PARTIAL, OrderState.UNKNOWN}
        working: dict[Symbol, Decimal] = {}
        for record in self.unresolved():
            if record.state not in live:
                continue
            signed = record.remaining * record.side.sign
            working[record.symbol] = working.get(record.symbol, Decimal(0)) + signed
        return {symbol: quantity for symbol, quantity in working.items() if quantity != 0}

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
        """Highest equity recorded since the peak epoch.

        Returns ``None`` on an empty history so a caller can tell "no peak yet"
        from "peak of zero". ``at_least`` folds in a value not yet written,
        which is how the current cycle's equity participates in its own peak.
        """
        with self._connect() as conn:
            epoch = self._peak_epoch(conn)
            sql = "SELECT equity FROM equity"
            args: tuple[str, ...] = ()
            if epoch is not None:
                sql += " WHERE observed_at >= ?"
                args = (epoch.isoformat(),)
            with closing(conn.execute(sql, args)) as cursor:
                values = [Decimal(row["equity"]) for row in cursor.fetchall()]
        if at_least is not None:
            values.append(at_least)
        return max(values) if values else None

    @staticmethod
    def _peak_epoch(conn: sqlite3.Connection) -> datetime | None:
        with closing(conn.execute("SELECT since FROM peak_epoch WHERE id = 1")) as cursor:
            row = cursor.fetchone()
        return None if row is None else datetime.fromisoformat(row["since"])

    def reset_peak(self, equity: Decimal) -> None:
        """Measure drawdown from here on, starting at ``equity``.

        The equity history is left intact — only the window the peak is taken
        over moves. Called when a halt is released and nowhere else: moving the
        peak is how a system that has already lost money is allowed to keep
        trading, so it is exactly as consequential as clearing the halt itself.
        """
        now = datetime.now(UTC)
        with self._transaction() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO equity (observed_at, equity) VALUES (?,?)",
                (now.isoformat(), str(equity)),
            )
            conn.execute(
                "INSERT OR REPLACE INTO peak_epoch (id, since) VALUES (1, ?)", (now.isoformat(),)
            )
        logger.warning("drawdown peak reset to {} as of {}", equity, now.isoformat())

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

    # -- halts ------------------------------------------------------------

    def record_halt(self, cycle_id: str, reason: str) -> bool:
        """Latch a flatten. False if one was already latched.

        Called the first time the switch reaches FLATTEN, so that "the system
        stopped itself" is a fact on disk rather than an inference from an
        empty book.
        """
        if self.active_halt() is not None:
            return False
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO halts (halted_at, cycle_id, reason) VALUES (?,?,?)",
                (datetime.now(UTC).isoformat(), cycle_id, reason),
            )
        return True

    def active_halt(self) -> Halt | None:
        with (
            self._connect() as conn,
            closing(
                conn.execute(
                    "SELECT halted_at, cycle_id, reason FROM halts "
                    "WHERE cleared_at IS NULL ORDER BY halted_at DESC LIMIT 1"
                )
            ) as cursor,
        ):
            row = cursor.fetchone()
        return (
            None
            if row is None
            else Halt(
                halted_at=datetime.fromisoformat(row["halted_at"]),
                cycle_id=row["cycle_id"],
                reason=row["reason"],
            )
        )

    def clear_halt(self, note: str) -> bool:
        """Release the latch. Requires a note; deliberately not automatic.

        Nothing in the trading path calls this. A halt means a pre-committed
        risk limit was breached, and the decision to start again is the one
        decision that must not be made by the thing that was stopped.
        """
        with self._connect() as conn:
            cursor = conn.execute(
                "UPDATE halts SET cleared_at = ?, note = ? WHERE cleared_at IS NULL",
                (datetime.now(UTC).isoformat(), note),
            )
            return cursor.rowcount > 0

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
            venue=row["venue"],
        )
