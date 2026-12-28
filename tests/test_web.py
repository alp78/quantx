"""The dashboard.

The load-bearing property is negative: **this app cannot write.** Everything
else on the page is a convenience, but a web process that could write to the
journal would break the single-writer assumption the recovery drills depend on,
and it would break it silently.

The rest of these tests cover the other way a dashboard fails badly — rendering
a calm, empty page when something is actually wrong.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from quantx.execution.journal import OrderJournal
from quantx.execution.state import OrderState
from quantx.research.runs import RunStore
from quantx.risk.kill_switch import KillSwitch
from quantx.types import ClientOrderId, Order, OrderId, OrderSide, OrderType, Symbol
from quantx.web.app import create_app
from quantx.web.queries import STALE_AFTER, JournalView

NOW = datetime(2026, 7, 30, tzinfo=UTC)
SWITCH = KillSwitch.from_max_drawdown(0.10)


@pytest.fixture
def journal_path(tmp_path: Path) -> Path:
    return tmp_path / "orders.sqlite"


@pytest.fixture
def runs_root(tmp_path: Path) -> Path:
    return tmp_path / "runs"


def an_order(symbol: str = "AAPL.US", quantity: str = "3") -> Order:
    return Order(
        symbol=Symbol(symbol),
        side=OrderSide.BUY,
        quantity=Decimal(quantity),
        client_order_id=ClientOrderId(f"q-{symbol}-{quantity}"),
        order_type=OrderType.MARKET,
    )


def a_journal(path: Path, *, outcome: str = "ok", state: OrderState = OrderState.FILLED) -> None:
    """A journal with one finished cycle and one order in ``state``."""
    journal = OrderJournal(path)
    journal.start_cycle("20260730")
    order = an_order()
    journal.record_intent(order, "20260730", venue="paper")
    journal.update(order.client_order_id, state=state, broker_order_id=OrderId("v-1"))
    journal.record_equity(Decimal("200.00"), at=NOW - timedelta(days=1))
    journal.end_cycle("20260730", outcome)


def client(journal_path: Path, runs_root: Path) -> TestClient:
    return TestClient(create_app(journal_path, runs_root, SWITCH))


# -- the property that matters ----------------------------------------------


def test_the_app_cannot_write_to_the_journal(journal_path: Path, runs_root: Path):
    """Standing constraint: the live path is the only writer.

    A dashboard able to write would take away the guarantee that re-running a
    cycle id is safe, and the damage would show up as a duplicate or missing
    position rather than as an error on the page.
    """
    a_journal(journal_path)
    view = JournalView(journal_path)

    with view._read() as connection:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("DELETE FROM orders")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("UPDATE cycles SET outcome = 'tampered'")


def test_serving_every_page_leaves_the_journal_byte_identical(journal_path: Path, runs_root: Path):
    a_journal(journal_path)
    before = journal_path.read_bytes()

    with client(journal_path, runs_root) as http:
        for path in ("/", "/positions", "/cycles", "/cycle/20260730", "/runs", "/health"):
            assert http.get(path).status_code in {200, 503}

    assert journal_path.read_bytes() == before


def test_a_missing_journal_is_not_created_by_reading_it(journal_path: Path, runs_root: Path):
    """``mode=ro`` refuses to create the file, which is why absence stays visible."""
    with client(journal_path, runs_root) as http:
        assert http.get("/").status_code == 200
    assert not journal_path.exists()


# -- old journals ------------------------------------------------------------


def a_journal_predating(path: Path, *, without: str) -> None:
    """A journal as an older version of the code would have left it."""
    a_journal(path)
    with sqlite3.connect(path) as connection:
        connection.execute(f"DROP TABLE {without}")


def test_an_older_journal_still_renders(journal_path: Path, runs_root: Path):
    """Found against the real journal, which predates the positions table.

    Every page returned 500, because a read-only process cannot run the schema
    script that would add it. A dashboard that dies wholesale on an old
    database is useless exactly when it is being used to inspect one.
    """
    a_journal_predating(journal_path, without="positions")

    with client(journal_path, runs_root) as http:
        for path in ("/", "/positions", "/cycles", "/cycle/20260730"):
            assert http.get(path).status_code == 200, path


def test_a_missing_table_is_reported_rather_than_hidden(journal_path: Path, runs_root: Path):
    """Degrading quietly would turn a schema gap into an empty book that reads as flat."""
    a_journal_predating(journal_path, without="positions")

    with client(journal_path, runs_root) as http:
        body = http.get("/health").json()

    assert not body["ok"]
    assert any("predates positions" in problem for problem in body["problems"])


def test_a_current_journal_reports_no_missing_tables(journal_path: Path):
    a_journal(journal_path)
    assert JournalView(journal_path).missing_tables() == []


# -- health ------------------------------------------------------------------


def test_health_is_503_when_there_is_no_journal(journal_path: Path, runs_root: Path):
    """A dashboard whose failure mode is a reassuring blank page is worse than none."""
    with client(journal_path, runs_root) as http:
        response = http.get("/health")
    assert response.status_code == 503
    assert not response.json()["ok"]
    assert "no journal" in response.json()["problems"][0]


def test_health_is_200_on_a_clean_journal(journal_path: Path, runs_root: Path):
    a_journal(journal_path)
    with client(journal_path, runs_root) as http:
        response = http.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"]
    assert body["last_cycle"] == "20260730"
    assert body["state"] == "NORMAL"


def test_a_failed_cycle_is_a_problem(journal_path: Path, runs_root: Path):
    a_journal(journal_path, outcome="failed")
    with client(journal_path, runs_root) as http:
        response = http.get("/health")
    assert response.status_code == 503
    assert any("ended failed" in p for p in response.json()["problems"])


def test_an_unresolved_order_is_a_problem(journal_path: Path, runs_root: Path):
    a_journal(journal_path, state=OrderState.UNKNOWN)
    with client(journal_path, runs_root) as http:
        response = http.get("/health")
    assert response.status_code == 503
    assert any("unresolved" in p for p in response.json()["problems"])
    assert response.json()["unresolved_orders"] == 1


def test_an_unfinished_cycle_is_a_problem(journal_path: Path, runs_root: Path):
    journal = OrderJournal(journal_path)
    journal.start_cycle("20260730")  # never ended — a crash mid-cycle
    with client(journal_path, runs_root) as http:
        response = http.get("/health")
    assert any("never finished" in p for p in response.json()["problems"])


def test_silence_becomes_an_outage(journal_path: Path, runs_root: Path):
    """A cycle that has not run in days is the failure nobody notices.

    ``later`` is derived from the cycle's own recorded start rather than from a
    fixed date: ``start_cycle`` stamps the wall clock, so an absolute offset
    made this pass on the day it was written and fail the next.
    """
    a_journal(journal_path)
    view = JournalView(journal_path)
    started = view.cycles()[0].started_at
    later = started + STALE_AFTER + timedelta(days=1)

    health = view.health(switch=SWITCH, now=later)
    assert any("outage" in problem for problem in health.problems)

    fresh = view.health(switch=SWITCH, now=started + timedelta(days=1))
    assert not any("outage" in problem for problem in fresh.problems)


def test_a_drawdown_past_the_limit_trips_the_reported_state(journal_path: Path, runs_root: Path):
    journal = OrderJournal(journal_path)
    journal.start_cycle("20260730")
    journal.record_equity(Decimal("200.00"), at=NOW - timedelta(days=3))
    journal.record_equity(Decimal("175.00"), at=NOW - timedelta(days=1))
    journal.end_cycle("20260730", "ok")

    with client(journal_path, runs_root) as http:
        body = http.get("/health").json()

    assert body["state"] == "FLATTEN"
    assert body["drawdown"] == pytest.approx(0.125)
    assert not body["ok"]


def test_peak_equity_comes_from_history_not_the_last_point(journal_path: Path, runs_root: Path):
    """Peak taken as current equity makes drawdown always zero — a known trap."""
    journal = OrderJournal(journal_path)
    journal.record_equity(Decimal("300.00"), at=NOW - timedelta(days=5))
    journal.record_equity(Decimal("200.00"), at=NOW - timedelta(days=1))

    health = JournalView(journal_path).health(switch=SWITCH, now=NOW)
    assert health.peak_equity == Decimal("300.00")
    assert health.drawdown == pytest.approx(1 / 3)


# -- pages -------------------------------------------------------------------


def test_the_front_page_renders_with_no_data(journal_path: Path, runs_root: Path):
    with client(journal_path, runs_root) as http:
        response = http.get("/")
    assert response.status_code == 200
    assert "no journal" in response.text


def test_the_front_page_shows_the_book(journal_path: Path, runs_root: Path):
    a_journal(journal_path)
    _a_position(journal_path)
    with client(journal_path, runs_root) as http:
        response = http.get("/")
    assert "AAPL.US" in response.text


def test_positions_page_renders(journal_path: Path, runs_root: Path):
    a_journal(journal_path)
    _a_position(journal_path)
    with client(journal_path, runs_root) as http:
        response = http.get("/positions")
    assert response.status_code == 200
    assert "AAPL.US" in response.text


def test_cycle_detail_lists_orders(journal_path: Path, runs_root: Path):
    a_journal(journal_path)
    with client(journal_path, runs_root) as http:
        response = http.get("/cycle/20260730")
    assert response.status_code == 200
    assert "AAPL.US" in response.text


def test_an_unknown_cycle_is_404(journal_path: Path, runs_root: Path):
    a_journal(journal_path)
    with client(journal_path, runs_root) as http:
        assert http.get("/cycle/nope").status_code == 404


def test_an_unknown_run_is_404(journal_path: Path, runs_root: Path):
    with client(journal_path, runs_root) as http:
        assert http.get("/run/backtest-nope").status_code == 404


def test_research_runs_are_listed(journal_path: Path, runs_root: Path):
    RunStore(runs_root).save("backtest", "System 4", {"system": "4"}, {"cagr": 0.1122})
    with client(journal_path, runs_root) as http:
        response = http.get("/runs")
    assert "System 4" in response.text


def test_a_run_page_shows_its_metrics(journal_path: Path, runs_root: Path):
    saved = RunStore(runs_root).save("backtest", "System 4", {"system": "4"}, {"mar": 0.63})
    with client(journal_path, runs_root) as http:
        response = http.get(f"/run/{saved.run_id}")
    assert response.status_code == 200
    assert "0.63" in response.text


def test_a_run_with_a_curve_renders_a_chart(journal_path: Path, runs_root: Path):
    saved = RunStore(runs_root).save(
        "backtest", "System 4", {"system": "4"}, {"mar": 0.63}, equity=_a_curve()
    )
    with client(journal_path, runs_root) as http:
        response = http.get(f"/run/{saved.run_id}")
    assert "<polyline" in response.text


def test_a_run_without_a_curve_says_so(journal_path: Path, runs_root: Path):
    saved = RunStore(runs_root).save("permutation", "System 4", {"system": "4"}, {"p_value": 0.005})
    with client(journal_path, runs_root) as http:
        response = http.get(f"/run/{saved.run_id}")
    assert response.status_code == 200
    assert "<polyline" not in response.text


# -- compare -----------------------------------------------------------------


def test_compare_plots_both_and_diffs_the_metrics(journal_path: Path, runs_root: Path):
    store = RunStore(runs_root)
    one = store.save("backtest", "System 1", {"system": "1"}, {"mar": 0.26}, equity=_a_curve())
    four = store.save(
        "backtest", "System 4", {"system": "4"}, {"mar": 0.63}, equity=_a_curve(1.002)
    )

    with client(journal_path, runs_root) as http:
        response = http.get(f"/compare?a={one.run_id}&b={four.run_id}")

    assert response.status_code == 200
    assert response.text.count("<polyline") == 2
    assert "+0.37" in response.text


def test_compare_with_an_unknown_run_is_404(journal_path: Path, runs_root: Path):
    saved = RunStore(runs_root).save("backtest", "System 4", {"system": "4"}, {})
    with client(journal_path, runs_root) as http:
        assert http.get(f"/compare?a={saved.run_id}&b=backtest-nope").status_code == 404


def test_compare_still_renders_when_neither_run_stored_a_curve(journal_path: Path, runs_root: Path):
    store = RunStore(runs_root)
    one = store.save("permutation", "System 1", {"system": "1"}, {"p_value": 0.005})
    four = store.save("permutation", "System 4", {"system": "4"}, {"p_value": 0.005})

    with client(journal_path, runs_root) as http:
        response = http.get(f"/compare?a={one.run_id}&b={four.run_id}")

    assert response.status_code == 200
    assert "p_value" in response.text


def _a_curve(growth: float = 1.001) -> pd.Series:
    index = pd.date_range("2020-01-01", periods=60, freq="D", tz="UTC")
    return pd.Series(100.0 * np.cumprod(np.full(60, growth)), index=index)


# -- queries -----------------------------------------------------------------


def test_stop_distance_is_measured_from_the_high_water_mark(journal_path: Path):
    _a_position(journal_path, entry="100", stop="90", high_water="120")
    position = JournalView(journal_path).positions()[0]
    # 90 is 25% below 120, not 10% below the 100 entry.
    assert position.stop_distance == pytest.approx(0.25)


def test_cycle_counts_come_back_per_cycle(journal_path: Path):
    a_journal(journal_path)
    summary = JournalView(journal_path).cycles()[0]
    assert summary.n_orders == 1
    assert summary.n_filled == 1
    assert summary.n_unresolved == 0


def test_equity_history_is_oldest_first(journal_path: Path):
    journal = OrderJournal(journal_path)
    journal.record_equity(Decimal("100"), at=NOW - timedelta(days=2))
    journal.record_equity(Decimal("200"), at=NOW - timedelta(days=1))

    history = JournalView(journal_path).equity_history()
    assert [p.equity for p in history] == [Decimal("100"), Decimal("200")]


def _a_position(
    path: Path, *, entry: str = "190.00", stop: str = "170.00", high_water: str = "200.00"
) -> None:
    """Write a position row directly — the writable side is not under test."""
    journal = OrderJournal(path)
    with sqlite3.connect(path) as connection:
        connection.execute(
            "INSERT OR REPLACE INTO positions "
            "(symbol, units, entry_price, entry_time, stop, high_water, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                "AAPL.US",
                "1.5",
                entry,
                (NOW - timedelta(days=40)).isoformat(),
                stop,
                high_water,
                NOW.isoformat(),
            ),
        )
    assert journal.path == path
