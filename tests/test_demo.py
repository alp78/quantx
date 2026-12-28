"""The demo dataset, and the endpoints the redesigned dashboard reads.

Two properties matter more than the rest.

**The demo must never touch real state.** It replaces its own dataset on every
start, so what stops ``--demo-dir state`` from costing an order journal has to
hold — and has to be provable without ever aiming it at the real one.

**The demo must be coherent.** It is what a first-time visitor sees and what the
README's screenshots are taken from. A page that 500s, a book that does not add
up to the equity, or a "needs attention" banner on a clean dataset would each
say something false about the real system.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import quantx.demo as demo_module
from quantx.config import settings
from quantx.demo import DEMO_VENUE, DemoPaths, build_demo
from quantx.risk.kill_switch import KillSwitch
from quantx.web.app import create_app
from quantx.web.queries import JournalView

TODAY = date(2026, 12, 28)
#: Just after the newest cycle, so staleness is judged against the demo's own
#: clock rather than against whenever the suite happens to run.
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=UTC)

API = (
    "/api/summary",
    "/api/equity",
    "/api/positions",
    "/api/book",
    "/api/trades",
    "/api/exit-reasons",
    "/api/execution",
    "/api/funnel",
    "/api/cycles",
    "/api/instruments",
    "/api/picks",
)
PAGES = ("/", "/book", "/metrics", "/trades", "/execution", "/funnel", "/cycles", "/positions")


@pytest.fixture(scope="module")
def demo(tmp_path_factory: pytest.TempPathFactory) -> DemoPaths:
    return build_demo(tmp_path_factory.mktemp("demo") / "built", today=TODAY)


@pytest.fixture(scope="module")
def client(demo: DemoPaths) -> TestClient:
    return TestClient(_app(demo))


def _app(paths: DemoPaths) -> FastAPI:
    return create_app(
        journal_path=paths.journal,
        runs_root=paths.runs,
        metrics_path=paths.metrics,
        parquet_dir=paths.parquet,
    )


# -- it cannot damage anything -------------------------------------------------
#
# None of these point the builder at a real directory. The guard is exercised
# against stand-ins under ``tmp_path``: a test that proved a deletion guard by
# aiming the deleter at the real journal would be one bug away from being the
# incident it exists to prevent.


@pytest.fixture
def precious(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A stand-in for the real state directory, with something in it to lose."""
    workdir = tmp_path / "project"
    state = workdir / "state"
    state.mkdir(parents=True)
    (state / "orders.sqlite").write_text("the only irreplaceable file")
    monkeypatch.setattr(demo_module, "_protected", lambda: [state, workdir / "data", workdir])
    return state


def _intact(state: Path) -> bool:
    return (state / "orders.sqlite").read_text() == "the only irreplaceable file"


def test_it_refuses_the_state_directory_itself(precious: Path):
    with pytest.raises(ValueError, match="refusing"):
        build_demo(precious)
    assert _intact(precious)


def test_it_refuses_a_directory_that_contains_the_state_directory(precious: Path):
    for outer in (precious.parent, precious.parent.parent):
        with pytest.raises(ValueError, match="refusing"):
            build_demo(outer)
    assert _intact(precious)


def test_it_refuses_through_a_relative_or_indirect_path(precious: Path):
    with pytest.raises(ValueError, match="refusing"):
        build_demo(precious / ".." / "state")
    assert _intact(precious)


def test_the_real_directories_are_the_ones_protected():
    """The stand-ins above only mean something if the real list is right."""
    protected = demo_module._protected()  # pyright: ignore[reportPrivateUsage]
    assert settings.state_dir.resolve() in protected
    assert settings.data_dir.resolve() in protected
    assert Path.cwd().resolve() in protected


def test_it_refuses_a_directory_it_did_not_create(tmp_path: Path):
    someone_elses = tmp_path / "notes"
    someone_elses.mkdir()
    (someone_elses / "important.txt").write_text("not a demo")

    with pytest.raises(ValueError, match="not created by a previous demo build"):
        build_demo(someone_elses)

    assert (someone_elses / "important.txt").read_text() == "not a demo"


def test_a_rebuild_removes_only_its_own_folders(tmp_path: Path):
    first = build_demo(tmp_path / "demo", today=TODAY)
    stale = first.journal.parent / "stale.txt"
    stale.write_text("from the previous build")
    bystander = first.root / "state"
    bystander.mkdir()
    (bystander / "orders.sqlite").write_text("a folder that merely shares a real name")

    build_demo(tmp_path / "demo", today=TODAY)

    assert not stale.exists(), "the previous build should have been replaced"
    assert first.journal.is_file()
    assert (bystander / "orders.sqlite").read_text() == "a folder that merely shares a real name"


# -- it is the same every time -------------------------------------------------


def test_two_builds_are_identical(demo: DemoPaths, client: TestClient, tmp_path: Path):
    again = build_demo(tmp_path / "again", today=TODAY)
    twin = TestClient(_app(again))

    for path in ("/api/summary", "/api/book", "/api/trades", "/api/execution"):
        assert client.get(path).json() == twin.get(path).json(), path


def test_the_calendar_follows_today(tmp_path: Path):
    """The newest cycle is always last night's, whenever the demo is built."""
    paths = build_demo(tmp_path / "demo", today=date(2027, 3, 10))
    with sqlite3.connect(paths.journal) as conn:
        (newest,) = conn.execute("SELECT MAX(cycle_id) FROM cycles").fetchone()
    assert newest == "20270309"


# -- it is coherent ------------------------------------------------------------


def test_the_demo_is_healthy(demo: DemoPaths):
    health = JournalView(demo.journal).health(switch=KillSwitch.from_max_drawdown(0.30), now=NOW)
    assert health.problems == []
    assert health.unresolved_orders == 0


def test_the_summary_says_it_is_a_demo(client: TestClient):
    summary = client.get("/api/summary").json()
    assert summary["demo"] is True
    assert summary["venue"] == DEMO_VENUE
    assert summary["system"] == "system4"
    assert (
        0 < summary["limits"]["reduce"] < summary["limits"]["halt"] < summary["limits"]["flatten"]
    )


def test_the_book_adds_up_to_the_equity(client: TestClient):
    book = client.get("/api/book").json()
    summary = client.get("/api/summary").json()

    assert len(book["positions"]) == summary["positions"] > 0
    assert book["cash"] >= 0, "the simulation spent money it did not have"
    assert book["invested"] + book["cash"] == pytest.approx(book["equity"])
    assert sum(p["value"] for p in book["positions"]) == pytest.approx(book["invested"])
    assert all(p["stop"] < p["price"] for p in book["positions"]), (
        "a held position is below its stop"
    )


def test_the_trades_tell_the_whole_story(client: TestClient):
    reasons = {row["reason"]: row["n"] for row in client.get("/api/exit-reasons").json()}
    trades = client.get("/api/trades").json()

    assert reasons["delisted"] == 2
    assert reasons["unrecorded"] == 1
    assert reasons["stop"] > reasons["delisted"]
    assert any(t["return_pct"] > 0 for t in trades)
    assert any(t["return_pct"] < 0 for t in trades)
    assert all(t["mfe"] is not None and t["mae"] is not None for t in trades)


def test_every_order_has_a_measured_cost(client: TestClient):
    execution = client.get("/api/execution").json()
    assert execution["summary"]["open"] == 0
    assert execution["summary"]["settled"] == len(execution["rows"]) > 0
    costs = [row["shortfall_bps"] for row in execution["rows"]]
    assert min(costs) < 0 < max(costs), "fills should land on both sides of the plan"


@pytest.mark.parametrize("path", API)
def test_every_endpoint_has_something_to_say(client: TestClient, path: str):
    response = client.get(path)
    assert response.status_code == 200
    assert response.json()


@pytest.mark.parametrize("path", PAGES)
def test_every_page_renders(client: TestClient, path: str):
    response = client.get(path)
    assert response.status_code == 200
    assert "QuantX" in response.text


def test_the_detail_pages_render(client: TestClient):
    held = client.get("/api/book").json()["positions"][0]["symbol"]
    closed = client.get("/api/trades").json()[0]["symbol"]
    cycle = client.get("/api/cycles").json()[0]["cycle_id"]

    assert client.get(f"/position/{held}").status_code == 200
    assert client.get(f"/cycle/{cycle}").status_code == 200
    for symbol in (held, closed):
        chart = client.get(f"/api/instrument/{symbol}").json()
        assert chart["bars"]
        assert chart["indicators"]["sma200"]


def test_a_held_symbol_shows_its_entry_on_the_chart(client: TestClient):
    """The Inspect page is the point of the dashboard: fills on the bars."""
    held = client.get("/api/book").json()["positions"][0]["symbol"]
    chart = client.get(f"/api/instrument/{held}?bars=1250").json()

    assert chart["position"] is not None
    assert [m["side"] for m in chart["markers"]][-1] == "buy"
    assert chart["position"]["stop"] < chart["stats"]["close"]


def test_the_research_pages_render(client: TestClient, demo: DemoPaths):
    runs = sorted(p.name for p in demo.runs.iterdir() if p.is_dir())
    assert len(runs) == 3

    assert "synthetic demo" in client.get("/runs").text
    assert client.get(f"/run/{runs[0]}").status_code == 200
    assert client.get(f"/compare?a={runs[0]}&b={runs[1]}").status_code == 200


# -- picks and suggestions ------------------------------------------------------


def test_the_demo_has_sample_picks(client: TestClient):
    picks = client.get("/api/picks").json()["picks"]

    assert [p["status"] for p in picks] == ["active", "active", "active", "closed"]
    assert all(p["held"] for p in picks[:3]), "the active ones are in the simulated book"
    assert picks[3]["closed_reason"] == "stop"
    assert {p["source"] for p in picks} == {"ai", "you"}


def test_the_demo_shortlist_says_no_model_was_asked(client: TestClient):
    """Invented prose shown as Claude's would be the one page here that lied."""
    run = client.get("/api/picks").json()["recommendation"]

    assert run["model"] == "demo"
    assert "no model was asked" in run["summary"]
    assert len(run["choices"]) == 4
    for choice in run["choices"]:
        assert choice["why"].startswith("Sample text.")
        assert choice["risk"].startswith("Sample text.")
        assert choice["name"] == "An invented company"
        assert choice["facts"]["close"] > 0, "the numbers are measured from the invented bars"
        assert choice["facts"]["vs200"] is not None


def test_no_route_of_the_dashboard_can_change_anything(demo: DemoPaths):
    """Picks are shown here and chosen in a terminal. A write route would be a way
    to place orders from a browser tab, on a server that has no login."""
    for route in _app(demo).routes:
        methods = getattr(route, "methods", None) or set()
        assert methods <= {"GET", "HEAD"}, f"{getattr(route, 'path', route)} accepts {methods}"


# -- the new endpoints, against nothing ----------------------------------------


def test_the_new_endpoints_degrade_to_empty_not_to_an_error(tmp_path: Path):
    """A fresh install has no databases at all. The dashboard still has to load."""
    empty = TestClient(
        create_app(
            journal_path=tmp_path / "orders.sqlite",
            runs_root=tmp_path / "runs",
            metrics_path=tmp_path / "metrics.sqlite",
            parquet_dir=tmp_path / "parquet",
        )
    )

    assert empty.get("/api/book").json() == {
        "positions": [],
        "invested": 0.0,
        "cash": None,
        "equity": None,
    }
    assert empty.get("/api/funnel").json() == []
    execution = empty.get("/api/execution").json()
    assert execution["rows"] == []
    assert execution["summary"]["settled"] == 0

    summary = empty.get("/api/summary").json()
    assert summary["demo"] is False

    assert empty.get("/api/picks").json() == {"picks": [], "recommendation": None}
    assert summary["venue"] is None
    assert summary["limits"]["flatten"] == pytest.approx(
        settings.kill_switch_max_drawdown_pct / 100
    )
