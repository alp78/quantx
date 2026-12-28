"""Observability store: what the system saw, decided and paid, kept over time.

**A separate database from the order journal, and that is the whole point.**
``state/orders.sqlite`` is the one irreplaceable file in this project — it is
the only record of what was sent to a venue, and every recovery procedure in the
runbook reads it. Nothing observational may share a transaction with it. A bug
in a metrics write that rolled back a commit, or a schema migration that took a
lock at the wrong moment, would turn "the chart is broken" into "the system
cannot reconcile". So metrics live in ``state/metrics.sqlite`` and the journal
never learns this module exists.

Three consequences follow from that separation, and they are deliberate:

* ``synchronous=NORMAL``, not ``FULL``. Losing the last row to a power cut costs
  one day of a chart. Losing an order costs money. Different guarantees.
* Every write is **best effort** — :meth:`MetricsStore.record` catches and logs
  rather than raising, because a cycle that refused to trade over a failed
  INSERT into a reporting table would be the tail wagging the dog.
* Writes happen **after** the cycle has committed, never before.

Everything is keyed by ``cycle_id`` and written with ``INSERT OR REPLACE``, so a
replayed cycle — which the recovery design makes routine — overwrites its own
row instead of appending a second, subtly different one.

The six things recorded, and what each is for:

``cycle_metrics``
    One row per run. The equity curve with enough context to read a dip: what
    the kill switch thought, how big the panel was, how long it took.

``position_metrics``
    One row per position per run. This is what makes MFE/MAE computable later —
    the maximum favourable and adverse excursion of a trade cannot be
    reconstructed from entry and exit alone.

``funnel_metrics``
    Why candidates did not become entries. Already computed by
    :class:`~quantx.strategies.targets.EntryFunnel` and, until now, logged and
    dropped. On a small account ``below_one_lot`` and ``no_cash`` are the counts
    that distinguish a quiet market from a misconfigured one.

``shortfall``
    Planned price against realised fill, per order. Written in two phases,
    because the fill usually happens on a later day than the decision: the
    planned price lands at decision time and the fill is stitched in by a later
    cycle. Measured on the first live submission, this gap was 2.5% — larger
    than any parameter in the strategy.

``exit_reasons``
    Why each position was decided out, written at decision time and rejoined to
    the trade when it eventually fills. Without it a closed trade is only a P&L
    number, and "the stop did its job" is indistinguishable from "the symbol
    delisted and we got whatever was there" — two outcomes that call for
    opposite responses.

``trades``
    Closed round trips, matched FIFO from the journal's own fills. The only
    table here that supports forecasting anything, and the slowest to fill up: a
    ten-slot system holding for months produces a few dozen rows a year.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from loguru import logger

from quantx.strategies.targets import EntryFunnel, PositionState
from quantx.types import Symbol

__all__ = [
    "CycleMetrics",
    "ExitReasonRow",
    "MetricsStore",
    "PositionMetric",
    "ShortfallRow",
]


_SCHEMA = """
CREATE TABLE IF NOT EXISTS cycle_metrics (
    cycle_id       TEXT PRIMARY KEY,
    observed_at    TEXT NOT NULL,
    venue          TEXT NOT NULL DEFAULT '',
    system         TEXT NOT NULL DEFAULT '',
    equity         TEXT,
    cash           TEXT,
    peak_equity    TEXT,
    drawdown       REAL NOT NULL DEFAULT 0,
    state          TEXT NOT NULL DEFAULT '',
    n_positions    INTEGER NOT NULL DEFAULT 0,
    n_targets      INTEGER NOT NULL DEFAULT 0,
    n_exits        INTEGER NOT NULL DEFAULT 0,
    n_entries      INTEGER NOT NULL DEFAULT 0,
    n_submitted    INTEGER NOT NULL DEFAULT 0,
    n_failed       INTEGER NOT NULL DEFAULT 0,
    n_cancelled    INTEGER NOT NULL DEFAULT 0,
    panel_symbols  INTEGER NOT NULL DEFAULT 0,
    panel_bars     INTEGER NOT NULL DEFAULT 0,
    panel_last_bar TEXT,
    duration_ms    INTEGER NOT NULL DEFAULT 0,
    outcome        TEXT NOT NULL DEFAULT '',
    halted         TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS position_metrics (
    cycle_id    TEXT NOT NULL,
    symbol      TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    units       TEXT NOT NULL,
    entry_price TEXT NOT NULL,
    price       TEXT,
    stop        TEXT NOT NULL,
    high_water  TEXT NOT NULL,
    stop_room   REAL,
    unrealised  TEXT,
    PRIMARY KEY (cycle_id, symbol)
);
CREATE INDEX IF NOT EXISTS position_metrics_symbol ON position_metrics (symbol);

CREATE TABLE IF NOT EXISTS funnel_metrics (
    cycle_id        TEXT PRIMARY KEY,
    observed_at     TEXT NOT NULL,
    ranked          INTEGER NOT NULL DEFAULT 0,
    slots_free      INTEGER NOT NULL DEFAULT 0,
    taken           INTEGER NOT NULL DEFAULT 0,
    already_held    INTEGER NOT NULL DEFAULT 0,
    already_exiting INTEGER NOT NULL DEFAULT 0,
    no_quote        INTEGER NOT NULL DEFAULT 0,
    no_usable_stop  INTEGER NOT NULL DEFAULT 0,
    untradeable     INTEGER NOT NULL DEFAULT 0,
    below_one_lot   INTEGER NOT NULL DEFAULT 0,
    no_cash         INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS shortfall (
    client_order_id TEXT PRIMARY KEY,
    cycle_id        TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    side            TEXT NOT NULL,
    quantity        TEXT NOT NULL,
    planned_price   TEXT NOT NULL,
    fill_price      TEXT,
    shortfall_bps   REAL,
    shortfall_cash  TEXT,
    planned_at      TEXT NOT NULL,
    filled_at       TEXT
);
CREATE INDEX IF NOT EXISTS shortfall_open ON shortfall (fill_price);

CREATE TABLE IF NOT EXISTS exit_reasons (
    client_order_id TEXT PRIMARY KEY,
    cycle_id        TEXT NOT NULL,
    symbol          TEXT NOT NULL,
    reason          TEXT NOT NULL,
    price           TEXT,
    decided_at      TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS exit_reasons_symbol ON exit_reasons (symbol);

CREATE TABLE IF NOT EXISTS trades (
    trade_id    TEXT PRIMARY KEY,
    symbol      TEXT NOT NULL,
    quantity    TEXT NOT NULL,
    entry_at    TEXT NOT NULL,
    exit_at     TEXT NOT NULL,
    entry_price TEXT NOT NULL,
    exit_price  TEXT NOT NULL,
    pnl         TEXT NOT NULL,
    return_pct  REAL NOT NULL,
    days_held   INTEGER NOT NULL DEFAULT 0,
    mfe         REAL,
    mae         REAL,
    exit_reason TEXT
);
CREATE INDEX IF NOT EXISTS trades_symbol ON trades (symbol);
"""

#: Columns added after the table they live in already existed somewhere.
#:
#: ``CREATE TABLE IF NOT EXISTS`` is a no-op against a database that already has
#: the table, so a new column in :data:`_SCHEMA` reaches a fresh install and
#: silently misses every existing one. That asymmetry is the whole reason this
#: list exists: the first database to hit it was the live one, which had already
#: recorded cycles under the old shape.
_MIGRATIONS: tuple[tuple[str, str, str], ...] = (("trades", "exit_reason", "TEXT"),)


@dataclass(frozen=True, slots=True)
class CycleMetrics:
    """One run, summarised. Every field is optional because a cycle can fail
    before most of them exist, and a partial row beats no row when the question
    being asked is *why* it failed."""

    cycle_id: str
    observed_at: datetime
    venue: str = ""
    system: str = ""
    equity: Decimal | None = None
    cash: Decimal | None = None
    peak_equity: Decimal | None = None
    drawdown: float = 0.0
    state: str = ""
    n_positions: int = 0
    n_targets: int = 0
    n_exits: int = 0
    n_entries: int = 0
    n_submitted: int = 0
    n_failed: int = 0
    n_cancelled: int = 0
    panel_symbols: int = 0
    panel_bars: int = 0
    panel_last_bar: str | None = None
    duration_ms: int = 0
    outcome: str = ""
    halted: str = ""


@dataclass(frozen=True, slots=True)
class PositionMetric:
    symbol: Symbol
    units: Decimal
    entry_price: Decimal
    stop: Decimal
    high_water: Decimal
    price: Decimal | None = None

    @property
    def stop_room(self) -> float | None:
        """How far the current price sits above the stop, as a fraction.

        Measured from the *live* price rather than the high-water mark: this is
        the number that answers "how close is this to being sold", which is a
        different question from "how wide is the trailing band".
        """
        if self.price is None or self.price <= 0:
            return None
        return float((self.price - self.stop) / self.price)

    @property
    def unrealised(self) -> Decimal | None:
        if self.price is None:
            return None
        return (self.price - self.entry_price) * self.units


@dataclass(frozen=True, slots=True)
class ShortfallRow:
    """A decision and, once known, what it actually cost to execute."""

    client_order_id: str
    cycle_id: str
    symbol: Symbol
    side: str
    quantity: Decimal
    planned_price: Decimal
    planned_at: datetime


@dataclass(frozen=True, slots=True)
class ExitReasonRow:
    """Why a position was decided out, captured at the moment it was decided.

    :class:`~quantx.strategies.targets.Exit` already carries a reason and, until
    now, it was used to place the order and then dropped. A closed trade is
    therefore just a P&L number: a stop that worked as designed and a delisting
    that dumped a position at whatever the last mark was are indistinguishable
    afterwards, and they call for opposite responses.

    Keyed by ``client_order_id`` because that is the one identifier that
    survives the gap between deciding and filling — the sell is derived from the
    same ``(cycle_id, system, symbol, side)`` tuple as the order itself, so the
    reason rejoins its trade days later without a lookup table in between.
    """

    client_order_id: str
    cycle_id: str
    symbol: Symbol
    reason: str
    decided_at: datetime
    price: Decimal | None = None
    """The fill price when the policy fixes it, mirroring ``Exit.price``.

    A resting stop knows what it filled at; an evaluated stop can only promise
    "at the next open", and the difference is worth keeping.
    """


def _text(value: Any) -> str | None:
    return None if value is None else str(value)


def _migrate(conn: sqlite3.Connection) -> None:
    """Add any column in :data:`_MIGRATIONS` that this database does not have.

    Idempotent and additive only. Nothing here drops or rewrites: a metrics
    database is reconstructible in principle, but the excursion history in
    ``position_metrics`` is a daily sample that cannot be recovered once lost,
    so migrations that could destroy rows do not belong in a constructor.
    """
    for table, column, kind in _MIGRATIONS:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if not existing or column in existing:
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        logger.info("metrics: added {}.{}", table, column)


class MetricsStore:
    """Append-only observability, in its own database.

    Constructing this creates the file and the schema. That is a write, so the
    dashboard must not construct it — see :class:`~quantx.web.metrics.MetricsView`
    for the read side, which opens ``mode=ro`` and therefore cannot.
    """

    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)
            _migrate(conn)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, isolation_level=None, timeout=30.0)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            # NORMAL, not FULL. See the module docstring: this database is
            # reconstructible and the journal is not.
            conn.execute("PRAGMA synchronous=NORMAL")
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    # -- writing ----------------------------------------------------------

    def record_cycle(self, metrics: CycleMetrics) -> None:
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO cycle_metrics (
                    cycle_id, observed_at, venue, system, equity, cash, peak_equity,
                    drawdown, state, n_positions, n_targets, n_exits, n_entries,
                    n_submitted, n_failed, n_cancelled, panel_symbols, panel_bars,
                    panel_last_bar, duration_ms, outcome, halted
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    metrics.cycle_id,
                    metrics.observed_at.isoformat(),
                    metrics.venue,
                    metrics.system,
                    _text(metrics.equity),
                    _text(metrics.cash),
                    _text(metrics.peak_equity),
                    metrics.drawdown,
                    metrics.state,
                    metrics.n_positions,
                    metrics.n_targets,
                    metrics.n_exits,
                    metrics.n_entries,
                    metrics.n_submitted,
                    metrics.n_failed,
                    metrics.n_cancelled,
                    metrics.panel_symbols,
                    metrics.panel_bars,
                    metrics.panel_last_bar,
                    metrics.duration_ms,
                    metrics.outcome,
                    metrics.halted,
                ),
            )

    def record_positions(
        self, cycle_id: str, observed_at: datetime, positions: Sequence[PositionMetric]
    ) -> None:
        rows = [
            (
                cycle_id,
                p.symbol,
                observed_at.isoformat(),
                str(p.units),
                str(p.entry_price),
                _text(p.price),
                str(p.stop),
                str(p.high_water),
                p.stop_room,
                _text(p.unrealised),
            )
            for p in positions
        ]
        if not rows:
            return
        with self._transaction() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO position_metrics (
                    cycle_id, symbol, observed_at, units, entry_price, price,
                    stop, high_water, stop_room, unrealised
                ) VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                rows,
            )

    def record_funnel(self, cycle_id: str, observed_at: datetime, funnel: EntryFunnel) -> None:
        with self._transaction() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO funnel_metrics (
                    cycle_id, observed_at, ranked, slots_free, taken, already_held,
                    already_exiting, no_quote, no_usable_stop, untradeable,
                    below_one_lot, no_cash
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    cycle_id,
                    observed_at.isoformat(),
                    funnel.ranked,
                    funnel.slots_free,
                    funnel.taken,
                    funnel.already_held,
                    funnel.already_exiting,
                    funnel.no_quote,
                    funnel.no_usable_stop,
                    funnel.untradeable,
                    funnel.below_one_lot,
                    int(funnel.no_cash),
                ),
            )

    def record_intents(self, rows: Sequence[ShortfallRow]) -> None:
        """Phase one: what the decision expected to pay.

        ``INSERT OR IGNORE`` rather than ``REPLACE``: a replayed cycle must not
        overwrite a planned price with a freshly computed one, because by then
        the panel has moved on and the original decision's reference price is
        the only honest baseline.
        """
        if not rows:
            return
        with self._transaction() as conn:
            conn.executemany(
                """
                INSERT OR IGNORE INTO shortfall (
                    client_order_id, cycle_id, symbol, side, quantity,
                    planned_price, planned_at
                ) VALUES (?,?,?,?,?,?,?)
                """,
                [
                    (
                        r.client_order_id,
                        r.cycle_id,
                        r.symbol,
                        r.side,
                        str(r.quantity),
                        str(r.planned_price),
                        r.planned_at.isoformat(),
                    )
                    for r in rows
                ],
            )

    def record_exits(self, rows: Sequence[ExitReasonRow]) -> None:
        """Why each position was decided out this cycle.

        ``INSERT OR IGNORE``, for the same reason :meth:`record_intents` is: on
        a replay the strategy re-derives the decision from a panel that has
        since moved, and the first reason recorded is the one that actually
        caused the order.
        """
        if not rows:
            return
        with self._transaction() as conn:
            conn.executemany(
                """
                INSERT OR IGNORE INTO exit_reasons (
                    client_order_id, cycle_id, symbol, reason, price, decided_at
                ) VALUES (?,?,?,?,?,?)
                """,
                [
                    (
                        r.client_order_id,
                        r.cycle_id,
                        r.symbol,
                        r.reason,
                        _text(r.price),
                        r.decided_at.isoformat(),
                    )
                    for r in rows
                ],
            )

    def exit_reasons(self, client_order_ids: Sequence[str]) -> dict[str, str]:
        """Reasons for the given closing orders, keyed by ``client_order_id``.

        Absent ids are simply missing from the result. That is the normal state
        for every position closed before this table existed, and for any exit
        this process did not decide — a manual sale at the venue, or a
        ``quantx flatten`` run — so the caller must treat "no reason" as
        information rather than an error.
        """
        if not client_order_ids:
            return {}
        found: dict[str, str] = {}
        with self._connect() as conn:
            # Chunked because SQLite caps host parameters (999 by default) and a
            # long-running account's trade history will eventually exceed it.
            ids = list(client_order_ids)
            for start in range(0, len(ids), 500):
                chunk = ids[start : start + 500]
                placeholders = ",".join("?" * len(chunk))
                rows = conn.execute(
                    f"SELECT client_order_id, reason FROM exit_reasons "
                    f"WHERE client_order_id IN ({placeholders})",
                    chunk,
                ).fetchall()
                found.update({r["client_order_id"]: r["reason"] for r in rows})
        return found

    def settle_fills(self, fills: Mapping[str, tuple[Decimal, datetime]]) -> int:
        """Phase two: stitch realised fills onto the intents recorded earlier.

        Keyed by ``client_order_id``, which is derived from the decision rather
        than generated at submission — so this matches across a replayed cycle,
        a restart, and a fill that arrives days after the order was placed.

        Returns how many rows were newly settled, which is the number worth
        logging: a persistent zero means fills are not reaching this table.
        """
        if not fills:
            return 0
        settled = 0
        with self._transaction() as conn:
            for client_order_id, (price, at) in fills.items():
                row = conn.execute(
                    "SELECT planned_price, side, quantity FROM shortfall "
                    "WHERE client_order_id = ? AND fill_price IS NULL",
                    (client_order_id,),
                ).fetchone()
                if row is None:
                    continue
                planned = Decimal(row["planned_price"])
                if planned <= 0:
                    continue
                # Signed so that positive always means "worse than planned",
                # whichever side it was: paying above the reference on a buy and
                # receiving below it on a sell are the same kind of loss.
                direction = Decimal(1) if row["side"].lower().startswith("b") else Decimal(-1)
                gap = (price - planned) * direction
                conn.execute(
                    "UPDATE shortfall SET fill_price = ?, shortfall_bps = ?, "
                    "shortfall_cash = ?, filled_at = ? WHERE client_order_id = ?",
                    (
                        str(price),
                        float(gap / planned) * 10_000,
                        str(gap * Decimal(row["quantity"])),
                        at.isoformat(),
                        client_order_id,
                    ),
                )
                settled += 1
        return settled

    def record_trades(self, trades: Sequence[Mapping[str, Any]]) -> int:
        """Upsert closed round trips. Idempotent on ``trade_id``."""
        if not trades:
            return 0
        with self._transaction() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO trades (
                    trade_id, symbol, quantity, entry_at, exit_at, entry_price,
                    exit_price, pnl, return_pct, days_held, mfe, mae, exit_reason
                ) VALUES (
                    :trade_id, :symbol, :quantity, :entry_at, :exit_at, :entry_price,
                    :exit_price, :pnl, :return_pct, :days_held, :mfe, :mae, :exit_reason
                )
                """,
                trades,
            )
        return len(trades)

    def excursions(self, symbol: Symbol, since: datetime, until: datetime) -> tuple[float, float]:
        """Maximum favourable and adverse excursion over a holding period.

        Read back out of ``position_metrics``, which is the reason that table
        exists: the best and worst a trade ever looked cannot be recovered from
        its entry and exit prices, and it is the number that says whether a stop
        is too tight.
        """
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT entry_price, price FROM position_metrics "
                "WHERE symbol = ? AND observed_at >= ? AND observed_at <= ? "
                "AND price IS NOT NULL",
                (symbol, since.isoformat(), until.isoformat()),
            ).fetchall()
        moves = [
            float((Decimal(r["price"]) - Decimal(r["entry_price"])) / Decimal(r["entry_price"]))
            for r in rows
            if Decimal(r["entry_price"]) > 0
        ]
        return (max(moves, default=0.0), min(moves, default=0.0))


def positions_from_state(
    book: Mapping[Symbol, PositionState], prices: Mapping[Symbol, Decimal]
) -> list[PositionMetric]:
    """Join journalled stop state to live venue prices.

    A symbol with no price still produces a row — the stop and high-water marks
    are worth keeping even when the quote is missing, and a gap in the price
    column is itself a fact about that day.
    """
    return [
        PositionMetric(
            symbol=symbol,
            units=Decimal(str(state.units)),
            entry_price=Decimal(str(state.entry_price)),
            stop=Decimal(str(state.stop)),
            high_water=Decimal(str(state.high_water)),
            price=prices.get(symbol),
        )
        for symbol, state in sorted(book.items())
    ]


def record(store: MetricsStore | None, what: str, action: Any) -> None:
    """Run a metrics write, swallowing anything it raises.

    The contract this enforces is the one in the module docstring: a reporting
    failure must never fail a trading cycle. It is deliberately broad —
    ``BaseException`` short of the ones that must propagate — because the whole
    category of "the chart broke" is less bad than the category of "the cycle
    aborted after submitting".
    """
    if store is None:
        return
    try:
        action()
    except (KeyboardInterrupt, SystemExit):
        raise
    except BaseException as exc:
        logger.warning("metrics: {} failed ({}) — trading is unaffected", what, exc)


def utcnow() -> datetime:
    return datetime.now(UTC)
