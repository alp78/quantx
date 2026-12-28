"""Read-only views over the metrics database.

Same contract as :mod:`quantx.web.queries`, for the same reason: ``mode=ro`` makes
"the dashboard cannot write" a property SQLite enforces rather than a convention
the next edit might break. It deliberately does not import
:class:`~quantx.ops.metrics.MetricsStore`, whose constructor runs the schema — a
write, and one that would happen merely by loading a page.

An absent metrics database is normal, not an error: it appears the first time a
cycle runs after this code is deployed, and every view here answers with nothing
until then. A dashboard that 500s on a fresh install is a dashboard nobody
trusts on the day they actually need it.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from quantx.types import Symbol

__all__ = ["CycleMetricRow", "FunnelRow", "MetricsView", "ShortfallSummary", "TradeRow"]


def _time(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _decimal(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


def _optional(row: sqlite3.Row, column: str) -> Any:
    """A column that may not exist in this database yet.

    The reader opens ``mode=ro`` and therefore *cannot* migrate — that is the
    point of it. So a dashboard started against a database whose columns predate
    it has to degrade to "unknown" rather than raise: the cycle adds the column
    on its next run, and until then the page should still render.
    """
    return row[column] if column in row.keys() else None  # noqa: SIM118


@dataclass(frozen=True, slots=True)
class CycleMetricRow:
    cycle_id: str
    observed_at: datetime
    venue: str
    system: str
    equity: Decimal | None
    cash: Decimal | None
    peak_equity: Decimal | None
    drawdown: float
    state: str
    n_positions: int
    n_exits: int
    n_entries: int
    n_submitted: int
    n_failed: int
    panel_symbols: int
    panel_last_bar: str | None
    duration_ms: int
    outcome: str
    halted: str

    @property
    def ok(self) -> bool:
        return self.outcome == "ok" and not self.halted


@dataclass(frozen=True, slots=True)
class FunnelRow:
    cycle_id: str
    observed_at: datetime
    ranked: int
    slots_free: int
    taken: int
    already_held: int
    already_exiting: int
    no_quote: int
    no_usable_stop: int
    untradeable: int
    below_one_lot: int
    no_cash: bool

    @property
    def starved_by_lot_size(self) -> bool:
        """Nothing taken, and everything that reached sizing died there.

        The signature of a misconfiguration rather than a quiet market — it is
        why the funnel is recorded at all.
        """
        return self.taken == 0 and self.below_one_lot > 0


@dataclass(frozen=True, slots=True)
class TradeRow:
    trade_id: str
    symbol: Symbol
    quantity: Decimal
    entry_at: datetime
    exit_at: datetime
    entry_price: Decimal
    exit_price: Decimal
    pnl: Decimal
    return_pct: float
    days_held: int
    mfe: float | None
    mae: float | None
    exit_reason: str | None = None
    """``stop``, ``delisted``, or ``None`` for a trade this system did not close
    — a manual sale, a flatten, or any exit that predates the reason table."""

    @property
    def won(self) -> bool:
        return self.pnl > 0


@dataclass(frozen=True, slots=True)
class ShortfallRowView:
    client_order_id: str
    cycle_id: str
    symbol: Symbol
    side: str
    quantity: Decimal
    planned_price: Decimal
    fill_price: Decimal | None
    shortfall_bps: float | None
    shortfall_cash: Decimal | None
    planned_at: datetime
    filled_at: datetime | None

    @property
    def settled(self) -> bool:
        return self.fill_price is not None


@dataclass(frozen=True, slots=True)
class ShortfallSummary:
    """What execution has actually cost, in aggregate.

    ``mean_bps`` is the number to watch: it is a direct deduction from every
    trade's return and it is not in any backtest parameter.
    """

    n_settled: int
    n_open: int
    mean_bps: float
    worst_bps: float
    total_cash: Decimal

    @property
    def measured(self) -> bool:
        return self.n_settled > 0


@dataclass(frozen=True, slots=True)
class TradeStats:
    n: int
    n_won: int
    total_pnl: Decimal
    mean_return: float
    best: float
    worst: float
    mean_days: float

    @property
    def win_rate(self) -> float:
        return self.n_won / self.n if self.n else 0.0

    @property
    def enough_to_infer(self) -> bool:
        """Whether these numbers mean anything yet.

        A ten-slot system holding for months produces a few dozen closed trades
        a year. Thirty is where a win rate stops being noise and starts being a
        weak estimate; it is stated here so the page can say so rather than
        presenting four trades as a track record.
        """
        return self.n >= 30


class MetricsView:
    """Read-only queries against ``state/metrics.sqlite``."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    @property
    def exists(self) -> bool:
        return self.path.is_file()

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        try:
            conn.row_factory = sqlite3.Row
            yield conn
        finally:
            conn.close()

    def _rows(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        if not self.exists:
            return []
        try:
            with self._read() as conn:
                return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            # No such table: written by an older version, or the database was
            # created but a cycle has not populated this part of it yet.
            return []

    # -- cycles -----------------------------------------------------------

    def cycles(self, limit: int = 200) -> list[CycleMetricRow]:
        rows = self._rows("SELECT * FROM cycle_metrics ORDER BY observed_at DESC LIMIT ?", (limit,))
        return [
            CycleMetricRow(
                cycle_id=r["cycle_id"],
                observed_at=_time(r["observed_at"]),
                venue=r["venue"],
                system=r["system"],
                equity=_decimal(r["equity"]),
                cash=_decimal(r["cash"]),
                peak_equity=_decimal(r["peak_equity"]),
                drawdown=float(r["drawdown"] or 0.0),
                state=r["state"],
                n_positions=int(r["n_positions"] or 0),
                n_exits=int(r["n_exits"] or 0),
                n_entries=int(r["n_entries"] or 0),
                n_submitted=int(r["n_submitted"] or 0),
                n_failed=int(r["n_failed"] or 0),
                panel_symbols=int(r["panel_symbols"] or 0),
                panel_last_bar=r["panel_last_bar"],
                duration_ms=int(r["duration_ms"] or 0),
                outcome=r["outcome"],
                halted=r["halted"],
            )
            for r in rows
        ]

    def latest_cycle(self) -> CycleMetricRow | None:
        """The newest recorded cycle, or ``None`` before the first one.

        Where the dashboard learns which venue and system it is looking at —
        and therefore whether the numbers on the page are a real account's or
        the demo's.
        """
        rows = self.cycles(limit=1)
        return rows[0] if rows else None

    def equity_curve(self, limit: int = 5_000) -> list[tuple[datetime, float]]:
        """Oldest first, ready to plot."""
        rows = self._rows(
            "SELECT observed_at, equity FROM cycle_metrics "
            "WHERE equity IS NOT NULL ORDER BY observed_at DESC LIMIT ?",
            (limit,),
        )
        points = [(_time(r["observed_at"]), float(r["equity"])) for r in rows]
        return list(reversed(points))

    def drawdown_curve(self, limit: int = 5_000) -> list[tuple[datetime, float]]:
        rows = self._rows(
            "SELECT observed_at, drawdown FROM cycle_metrics ORDER BY observed_at DESC LIMIT ?",
            (limit,),
        )
        points = [(_time(r["observed_at"]), float(r["drawdown"] or 0.0)) for r in rows]
        return list(reversed(points))

    # -- funnel -----------------------------------------------------------

    def funnels(self, limit: int = 60) -> list[FunnelRow]:
        rows = self._rows(
            "SELECT * FROM funnel_metrics ORDER BY observed_at DESC LIMIT ?", (limit,)
        )
        return [
            FunnelRow(
                cycle_id=r["cycle_id"],
                observed_at=_time(r["observed_at"]),
                ranked=int(r["ranked"] or 0),
                slots_free=int(r["slots_free"] or 0),
                taken=int(r["taken"] or 0),
                already_held=int(r["already_held"] or 0),
                already_exiting=int(r["already_exiting"] or 0),
                no_quote=int(r["no_quote"] or 0),
                no_usable_stop=int(r["no_usable_stop"] or 0),
                untradeable=int(r["untradeable"] or 0),
                below_one_lot=int(r["below_one_lot"] or 0),
                no_cash=bool(r["no_cash"]),
            )
            for r in rows
        ]

    # -- execution cost ---------------------------------------------------

    def shortfall(self, limit: int = 200) -> list[ShortfallRowView]:
        rows = self._rows("SELECT * FROM shortfall ORDER BY planned_at DESC LIMIT ?", (limit,))
        return [
            ShortfallRowView(
                client_order_id=r["client_order_id"],
                cycle_id=r["cycle_id"],
                symbol=Symbol(r["symbol"]),
                side=r["side"],
                quantity=Decimal(r["quantity"]),
                planned_price=Decimal(r["planned_price"]),
                fill_price=_decimal(r["fill_price"]),
                shortfall_bps=None if r["shortfall_bps"] is None else float(r["shortfall_bps"]),
                shortfall_cash=_decimal(r["shortfall_cash"]),
                planned_at=_time(r["planned_at"]),
                filled_at=None if r["filled_at"] is None else _time(r["filled_at"]),
            )
            for r in rows
        ]

    def shortfall_summary(self) -> ShortfallSummary:
        rows = self._rows(
            "SELECT shortfall_bps, shortfall_cash FROM shortfall WHERE fill_price IS NOT NULL"
        )
        open_rows = self._rows("SELECT COUNT(*) AS n FROM shortfall WHERE fill_price IS NULL")
        n_open = int(open_rows[0]["n"]) if open_rows else 0
        if not rows:
            return ShortfallSummary(0, n_open, 0.0, 0.0, Decimal(0))
        bps = [float(r["shortfall_bps"] or 0.0) for r in rows]
        cash = sum((Decimal(r["shortfall_cash"] or "0") for r in rows), Decimal(0))
        return ShortfallSummary(
            n_settled=len(bps),
            n_open=n_open,
            mean_bps=sum(bps) / len(bps),
            worst_bps=max(bps),
            total_cash=cash,
        )

    # -- trades -----------------------------------------------------------

    def trades(self, limit: int = 500) -> list[TradeRow]:
        rows = self._rows("SELECT * FROM trades ORDER BY exit_at DESC LIMIT ?", (limit,))
        return [
            TradeRow(
                trade_id=r["trade_id"],
                symbol=Symbol(r["symbol"]),
                quantity=Decimal(r["quantity"]),
                entry_at=_time(r["entry_at"]),
                exit_at=_time(r["exit_at"]),
                entry_price=Decimal(r["entry_price"]),
                exit_price=Decimal(r["exit_price"]),
                pnl=Decimal(r["pnl"]),
                return_pct=float(r["return_pct"] or 0.0),
                days_held=int(r["days_held"] or 0),
                mfe=None if r["mfe"] is None else float(r["mfe"]),
                mae=None if r["mae"] is None else float(r["mae"]),
                exit_reason=_optional(r, "exit_reason"),
            )
            for r in rows
        ]

    def exit_reason_counts(self) -> list[tuple[str, int]]:
        """How the closed trades ended, commonest first.

        The distribution is the diagnostic, not any single row. A book that
        exits almost entirely on ``stop`` is behaving as designed; one that
        exits on ``delisted`` is holding names the universe filter should have
        dropped, and that is a data problem wearing a trading loss as a costume.
        """
        rows = self._rows(
            "SELECT COALESCE(exit_reason, 'unrecorded') AS reason, COUNT(*) AS n "
            "FROM trades GROUP BY reason ORDER BY n DESC, reason"
        )
        return [(str(r["reason"]), int(r["n"])) for r in rows]

    def trade_stats(self) -> TradeStats:
        trades = self.trades(limit=10_000)
        if not trades:
            return TradeStats(0, 0, Decimal(0), 0.0, 0.0, 0.0, 0.0)
        returns = [t.return_pct for t in trades]
        return TradeStats(
            n=len(trades),
            n_won=sum(1 for t in trades if t.won),
            total_pnl=sum((t.pnl for t in trades), Decimal(0)),
            mean_return=sum(returns) / len(returns),
            best=max(returns),
            worst=min(returns),
            mean_days=sum(t.days_held for t in trades) / len(trades),
        )

    # -- distributions, for the charts ------------------------------------

    def returns(self) -> list[float]:
        """Every closed trade's return, for a histogram."""
        return [t.return_pct for t in self.trades(limit=10_000)]

    def shortfall_bps(self) -> list[float]:
        """Every settled order's execution cost, for a histogram.

        Only settled rows: a resting order has no cost yet, and counting it as
        zero would pull the distribution toward the middle exactly when orders
        are failing to fill.
        """
        rows = self._rows("SELECT shortfall_bps FROM shortfall WHERE shortfall_bps IS NOT NULL")
        return [float(r["shortfall_bps"]) for r in rows]

    def latest_positions(self) -> list[dict[str, Any]]:
        """The most recent snapshot of the book, one row per symbol.

        Taken from the newest cycle that recorded any position rather than from
        each symbol's own newest row: mixing snapshots would put yesterday's
        mark for one symbol beside today's for another, and the resulting
        allocation would not sum to a book that ever existed.
        """
        newest = self._rows("SELECT MAX(cycle_id) AS cycle_id FROM position_metrics")
        if not newest or newest[0]["cycle_id"] is None:
            return []
        rows = self._rows(
            "SELECT symbol, units, entry_price, price, stop, high_water, stop_room, unrealised "
            "FROM position_metrics WHERE cycle_id = ? ORDER BY symbol",
            (newest[0]["cycle_id"],),
        )
        book: list[dict[str, Any]] = []
        for r in rows:
            price = _decimal(r["price"])
            units = Decimal(r["units"])
            book.append(
                {
                    "symbol": Symbol(r["symbol"]),
                    "units": units,
                    "entry_price": Decimal(r["entry_price"]),
                    "price": price,
                    "stop": Decimal(r["stop"]),
                    "high_water": Decimal(r["high_water"]),
                    "stop_room": None if r["stop_room"] is None else float(r["stop_room"]),
                    "unrealised": _decimal(r["unrealised"]),
                    "value": None if price is None else price * units,
                }
            )
        return book

    # -- one position over time -------------------------------------------

    def position_history(self, symbol: Symbol, limit: int = 400) -> list[dict[str, Any]]:
        rows = self._rows(
            "SELECT observed_at, price, stop, high_water, stop_room, unrealised "
            "FROM position_metrics WHERE symbol = ? ORDER BY observed_at DESC LIMIT ?",
            (str(symbol), limit),
        )
        history = [
            {
                "at": _time(r["observed_at"]),
                "price": _decimal(r["price"]),
                "stop": Decimal(r["stop"]),
                "high_water": Decimal(r["high_water"]),
                "stop_room": None if r["stop_room"] is None else float(r["stop_room"]),
                "unrealised": _decimal(r["unrealised"]),
            }
            for r in rows
        ]
        return list(reversed(history))
