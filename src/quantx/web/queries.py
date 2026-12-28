"""Read-only views over the order journal.

**This module never writes.** The connection is opened with ``mode=ro``, which
makes that a property enforced by SQLite rather than a convention maintained by
whoever edits next.

The reason is not tidiness. The live path is one process, one writer, and one
owner per ``cycle_id``, and that is what makes the recovery drills in the
runbook correct: re-running a cycle id is safe precisely because nothing else
can be interleaving writes against it. A dashboard that could write would take
that guarantee away, and the failure would show up as a duplicate or missing
position rather than as an error on the page.

Note this deliberately does **not** go through
:class:`~quantx.execution.journal.OrderJournal`. That class runs the schema
script in its constructor, so merely instantiating it against a read-only
database would fail — and against a writable one it would be a write from a
process that has no business writing. The duplication of a few SELECTs is the
price of that separation, and it is worth paying.

Nothing here imports FastAPI. The queries are testable without a client, and
:func:`health` is reusable by the Telegram notifier instead of growing a second
copy of "is anything wrong".
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from loguru import logger

from quantx.execution.state import OrderState
from quantx.risk.kill_switch import KillSwitch, TradingState
from quantx.types import Symbol

__all__ = [
    "EXPECTED_TABLES",
    "STALE_AFTER",
    "CycleSummary",
    "EquityPoint",
    "Health",
    "JournalView",
    "OrderRow",
    "PositionView",
]

#: Tables the current journal schema defines. A database missing one of these
#: was written by an older version of the code; the dashboard cannot add it,
#: because adding it is a write.
EXPECTED_TABLES = ("orders", "cycles", "fills", "equity", "baseline", "positions")

#: A cycle should run every trading day. Beyond this, silence is an outage
#: rather than a weekend — the same reasoning as ``run_cycle.MAX_BAR_AGE``.
STALE_AFTER = timedelta(days=4)


@dataclass(frozen=True, slots=True)
class CycleSummary:
    cycle_id: str
    started_at: datetime
    ended_at: datetime | None
    outcome: str
    n_orders: int
    n_filled: int
    n_unresolved: int

    @property
    def finished(self) -> bool:
        return self.ended_at is not None

    @property
    def ok(self) -> bool:
        return self.finished and self.outcome == "ok" and self.n_unresolved == 0


@dataclass(frozen=True, slots=True)
class OrderRow:
    client_order_id: str
    cycle_id: str
    symbol: Symbol
    side: str
    quantity: Decimal
    state: OrderState
    filled_quantity: Decimal
    avg_fill_price: Decimal | None
    reason: str
    created_at: datetime
    updated_at: datetime

    @property
    def needs_attention(self) -> bool:
        return self.state.needs_reconciliation


@dataclass(frozen=True, slots=True)
class PositionView:
    symbol: Symbol
    units: Decimal
    entry_price: Decimal
    entry_time: datetime
    stop: Decimal
    high_water: Decimal
    updated_at: datetime

    @property
    def stop_distance(self) -> float:
        """How far the stop sits below the high-water mark, as a fraction.

        Measured from the high-water mark rather than from the entry: that is
        what a trailing stop is anchored to, and quoting it against entry would
        read as a much wider stop than the one actually in force.
        """
        if self.high_water <= 0:
            return 0.0
        return float((self.high_water - self.stop) / self.high_water)

    def days_held(self, now: datetime) -> int:
        return max(0, (now - self.entry_time).days)


@dataclass(frozen=True, slots=True)
class EquityPoint:
    at: datetime
    equity: Decimal


@dataclass(frozen=True, slots=True)
class Health:
    """Everything that decides whether the operator has to do something."""

    last_cycle: CycleSummary | None
    unresolved_orders: int
    n_positions: int
    equity: Decimal | None
    peak_equity: Decimal | None
    drawdown: float
    state: TradingState
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def _connect_read_only(path: Path) -> sqlite3.Connection:
    """Open ``path`` for reading only.

    ``mode=ro`` also refuses to *create* the file, so an absent journal raises
    here rather than silently producing an empty database that then reads as a
    healthy system with no history.
    """
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _optional_time(value: str | None) -> datetime | None:
    return None if value is None else _time(value)


def _decimal(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


class JournalView:
    """Read-only queries against a journal database."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @property
    def exists(self) -> bool:
        return self.path.is_file()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        connection = _connect_read_only(self.path)
        try:
            yield connection
        finally:
            connection.close()

    def _rows(self, sql: str, params: Sequence[object] = ()) -> list[sqlite3.Row]:
        """Run a query, treating an absent table as no rows.

        A journal written before a table existed does not have it, and this
        process cannot add it — ``OrderJournal`` creates tables in its
        constructor, but that is a write and the dashboard is read-only by
        design. Returning 500 for every page because one table postdates the
        database would make the dashboard useless exactly when it is being used
        to inspect an old or partially built system. The gap is surfaced by
        :meth:`missing_tables` and reported in :meth:`health` instead.
        """
        if not self.exists:
            return []
        try:
            with self._read() as conn:
                return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc).lower():
                raise
            logger.warning("{}: {} — rendering it as empty", self.path, exc)
            return []

    def missing_tables(self) -> list[str]:
        """Schema this journal predates."""
        if not self.exists:
            return []
        with self._read() as conn:
            present = {
                row["name"]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        return [table for table in EXPECTED_TABLES if table not in present]

    # -- cycles -----------------------------------------------------------

    def cycles(self, limit: int = 50) -> list[CycleSummary]:
        """Most recent cycles first."""
        # Counted in SQL rather than by loading every order: on a journal with
        # years of history the per-cycle order rows dwarf the cycle rows, and
        # the page only needs the counts.
        sql = """
            SELECT c.cycle_id, c.started_at, c.ended_at, c.outcome,
                   COUNT(o.client_order_id) AS n_orders,
                   SUM(CASE WHEN o.state = ? THEN 1 ELSE 0 END) AS n_filled,
                   SUM(CASE WHEN o.state IN (?, ?, ?) THEN 1 ELSE 0 END) AS n_unresolved
              FROM cycles c
              LEFT JOIN orders o ON o.cycle_id = c.cycle_id
             GROUP BY c.cycle_id
             ORDER BY c.started_at DESC
             LIMIT ?
        """
        unresolved = (OrderState.INTENT, OrderState.SUBMITTED, OrderState.UNKNOWN)
        return [_to_cycle(row) for row in self._rows(sql, (OrderState.FILLED, *unresolved, limit))]

    def cycle(self, cycle_id: str) -> CycleSummary | None:
        """One cycle, fetched by id rather than by scanning every cycle."""
        sql = """
            SELECT c.cycle_id, c.started_at, c.ended_at, c.outcome,
                   COUNT(o.client_order_id) AS n_orders,
                   SUM(CASE WHEN o.state = ? THEN 1 ELSE 0 END) AS n_filled,
                   SUM(CASE WHEN o.state IN (?, ?, ?) THEN 1 ELSE 0 END) AS n_unresolved
              FROM cycles c
              LEFT JOIN orders o ON o.cycle_id = c.cycle_id
             WHERE c.cycle_id = ?
             GROUP BY c.cycle_id
        """
        unresolved = (OrderState.INTENT, OrderState.SUBMITTED, OrderState.UNKNOWN)
        rows = self._rows(sql, (OrderState.FILLED, *unresolved, cycle_id))
        return _to_cycle(rows[0]) if rows else None

    def orders(self, cycle_id: str | None = None, *, limit: int = 500) -> list[OrderRow]:
        sql = "SELECT * FROM orders"
        params: list[object] = []
        if cycle_id is not None:
            sql += " WHERE cycle_id = ?"
            params.append(cycle_id)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        return [_to_order(row) for row in self._rows(sql, params)]

    def unresolved_orders(self) -> list[OrderRow]:
        """Orders whose true status lives at the venue rather than here."""
        states = [s for s in OrderState if s.needs_reconciliation]
        placeholders = ", ".join("?" * len(states))
        rows = self._rows(
            f"SELECT * FROM orders WHERE state IN ({placeholders}) ORDER BY created_at DESC",
            [str(s) for s in states],
        )
        return [_to_order(row) for row in rows]

    # -- book -------------------------------------------------------------

    def positions(self) -> list[PositionView]:
        rows = self._rows("SELECT * FROM positions ORDER BY symbol")
        return [
            PositionView(
                symbol=Symbol(row["symbol"]),
                units=Decimal(row["units"]),
                entry_price=Decimal(row["entry_price"]),
                entry_time=_time(row["entry_time"]),
                stop=Decimal(row["stop"]),
                high_water=Decimal(row["high_water"]),
                updated_at=_time(row["updated_at"]),
            )
            for row in rows
        ]

    def equity_history(self, limit: int = 5_000) -> list[EquityPoint]:
        """Oldest first, so it can be plotted without reversing."""
        rows = self._rows(
            "SELECT observed_at, equity FROM equity ORDER BY observed_at DESC LIMIT ?", (limit,)
        )
        points = [
            EquityPoint(at=_time(r["observed_at"]), equity=Decimal(r["equity"])) for r in rows
        ]
        return list(reversed(points))

    # -- the one question that matters ------------------------------------

    def health(self, *, switch: KillSwitch, now: datetime | None = None) -> Health:
        """Is anything wrong, and what.

        Deliberately conservative: an absent journal, a cycle that never
        finished and an unreadable database are all problems, not blanks. A
        dashboard whose failure mode is a reassuring empty page is worse than
        no dashboard.
        """
        moment = now or datetime.now(UTC)
        problems: list[str] = []

        if not self.exists:
            return Health(
                last_cycle=None,
                unresolved_orders=0,
                n_positions=0,
                equity=None,
                peak_equity=None,
                drawdown=0.0,
                state=TradingState.NORMAL,
                problems=[f"no journal at {self.path}"],
            )

        absent = self.missing_tables()
        if absent:
            problems.append(
                f"journal predates {', '.join(absent)} — it was written by an older "
                "version of this code. Run a cycle to migrate it; this process cannot."
            )

        recent = self.cycles(limit=1)
        last = recent[0] if recent else None
        if last is None:
            problems.append("no cycle has ever run")
        else:
            if not last.finished:
                problems.append(f"cycle {last.cycle_id} started but never finished")
            elif last.outcome != "ok":
                problems.append(f"cycle {last.cycle_id} ended {last.outcome}")
            age = moment - last.started_at
            if age > STALE_AFTER:
                problems.append(
                    f"last cycle was {age.days} days ago (limit {STALE_AFTER.days}) — "
                    "treat as an outage, RUNBOOK section 5"
                )

        unresolved = self.unresolved_orders()
        if unresolved:
            problems.append(
                f"{len(unresolved)} order(s) unresolved: "
                + ", ".join(sorted({str(o.symbol) for o in unresolved}))
            )

        # Both in SQL. Loading the whole equity history to take a max meant the
        # front page got slower every day the system ran.
        latest = self._rows("SELECT equity FROM equity ORDER BY observed_at DESC LIMIT 1")
        highest = self._rows("SELECT MAX(CAST(equity AS REAL)) AS peak FROM equity")
        equity = Decimal(latest[0]["equity"]) if latest else None
        peak = (
            Decimal(str(highest[0]["peak"])) if highest and highest[0]["peak"] is not None else None
        )
        drawdown = 0.0
        state = TradingState.NORMAL
        if equity is not None and peak is not None and peak > 0:
            verdict = switch.evaluate(float(equity), float(peak))
            drawdown, state = verdict.drawdown, verdict.state
            if verdict.is_tripped:
                problems.append(f"kill switch {state.name}: {verdict.reason}")

        return Health(
            last_cycle=last,
            unresolved_orders=len(unresolved),
            n_positions=len(self.positions()),
            equity=equity,
            peak_equity=peak,
            drawdown=drawdown,
            state=state,
            problems=problems,
        )


def _to_cycle(row: sqlite3.Row) -> CycleSummary:
    return CycleSummary(
        cycle_id=row["cycle_id"],
        started_at=_time(row["started_at"]),
        ended_at=_optional_time(row["ended_at"]),
        outcome=row["outcome"],
        n_orders=int(row["n_orders"] or 0),
        n_filled=int(row["n_filled"] or 0),
        n_unresolved=int(row["n_unresolved"] or 0),
    )


def _to_order(row: sqlite3.Row) -> OrderRow:
    return OrderRow(
        client_order_id=row["client_order_id"],
        cycle_id=row["cycle_id"],
        symbol=Symbol(row["symbol"]),
        side=row["side"],
        quantity=Decimal(row["quantity"]),
        state=OrderState(row["state"]),
        filled_quantity=Decimal(row["filled_quantity"]),
        avg_fill_price=_decimal(row["avg_fill_price"]),
        reason=row["reason"],
        created_at=_time(row["created_at"]),
        updated_at=_time(row["updated_at"]),
    )


def summarise_problems(healths: Sequence[Health]) -> list[str]:
    """Flatten several health reports, keeping order and dropping duplicates."""
    seen: dict[str, None] = {}
    for health in healths:
        for problem in health.problems:
            seen.setdefault(problem, None)
    return list(seen)
