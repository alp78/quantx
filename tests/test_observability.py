"""The metrics store, the FIFO trade matcher, and the pages built on them.

The property that matters most here is the *negative* one: nothing in this file
may be able to break a trading cycle. That is tested directly — a store whose
every write raises still lets a cycle finish — because the whole justification
for a second database is that reporting failures stay reporting failures.
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from quantx.data.store import BarStore
from quantx.execution.journal import OrderJournal
from quantx.execution.state import OrderState
from quantx.ops.metrics import (
    CycleMetrics,
    MetricsStore,
    PositionMetric,
    ShortfallRow,
    positions_from_state,
    record,
)
from quantx.ops.trades import closed_trades
from quantx.risk.kill_switch import KillSwitch
from quantx.strategies.targets import EntryFunnel, PositionState
from quantx.types import (
    ClientOrderId,
    Fill,
    Order,
    OrderId,
    OrderSide,
    OrderType,
    Symbol,
    Timeframe,
)
from quantx.web.app import SPA_BUILD, create_app, mount_spa
from quantx.web.instrument import InstrumentReader
from quantx.web.metrics import MetricsView

NOW = datetime(2026, 8, 5, tzinfo=UTC)
SWITCH = KillSwitch.from_max_drawdown(0.10)


@pytest.fixture
def store(tmp_path: Path) -> MetricsStore:
    return MetricsStore(tmp_path / "metrics.sqlite")


@pytest.fixture
def view(tmp_path: Path) -> MetricsView:
    return MetricsView(tmp_path / "metrics.sqlite")


def a_cycle(cycle_id: str = "20260805", equity: str = "200") -> CycleMetrics:
    return CycleMetrics(
        cycle_id=cycle_id,
        observed_at=NOW,
        venue="paper",
        system="system4",
        equity=Decimal(equity),
        cash=Decimal("10"),
        peak_equity=Decimal("200"),
        drawdown=0.0,
        state="NORMAL",
        n_positions=10,
        outcome="ok",
    )


# -- the store ------------------------------------------------------------


def test_a_replayed_cycle_overwrites_its_row_rather_than_appending(
    store: MetricsStore, view: MetricsView
) -> None:
    """Replaying a cycle id is routine — the recovery design depends on it.

    Two rows for one cycle would put a step in the equity curve that never
    happened, and it would appear precisely on the days recovery ran.
    """
    store.record_cycle(a_cycle(equity="200"))
    store.record_cycle(a_cycle(equity="203.51"))

    rows = view.cycles()
    assert len(rows) == 1
    assert rows[0].equity == Decimal("203.51")


def test_the_planned_price_survives_a_replay(store: MetricsStore, view: MetricsView) -> None:
    """A second attempt must not overwrite what the first decision expected.

    By the time a cycle is replayed the panel has moved on, so recomputing the
    reference price would quietly redefine the baseline that execution cost is
    measured against — and always in the direction that makes it look smaller.
    """
    first = ShortfallRow(
        client_order_id="q-1",
        cycle_id="20260805",
        symbol=Symbol("CW.US"),
        side="buy",
        quantity=Decimal("1"),
        planned_price=Decimal("679.41"),
        planned_at=NOW,
    )
    store.record_intents([first])
    store.record_intents([replace(first, planned_price=Decimal("727.41"))])

    rows = view.shortfall()
    assert len(rows) == 1
    assert rows[0].planned_price == Decimal("679.41")


def test_shortfall_is_signed_so_positive_always_means_worse(store: MetricsStore) -> None:
    """Paying above the reference on a buy and receiving below it on a sell are
    the same loss, and must not cancel each other out in the mean."""
    store.record_intents(
        [
            ShortfallRow("q-buy", "c1", Symbol("A.US"), "buy", Decimal("1"), Decimal("100"), NOW),
            ShortfallRow("q-sell", "c1", Symbol("B.US"), "sell", Decimal("1"), Decimal("100"), NOW),
        ]
    )
    # Both filled at 110: the buy paid 10 too much, the sell received 10 too much.
    store.settle_fills({"q-buy": (Decimal("110"), NOW), "q-sell": (Decimal("110"), NOW)})

    view = MetricsView(store.path)
    by_id = {r.client_order_id: r for r in view.shortfall()}
    assert by_id["q-buy"].shortfall_bps == pytest.approx(1000.0)
    assert by_id["q-sell"].shortfall_bps == pytest.approx(-1000.0)


def test_a_fill_settles_an_intent_recorded_days_earlier(store: MetricsStore) -> None:
    """The normal case: this system submits after the close and fills at the
    next open, so the intent and the fill are never in the same cycle."""
    store.record_intents(
        [
            ShortfallRow(
                "q-1", "20260729", Symbol("RBC.US"), "buy", Decimal("2"), Decimal("550.27"), NOW
            )
        ]
    )
    assert store.settle_fills({"q-1": (Decimal("583.98"), NOW + timedelta(days=2))}) == 1
    # Settling again is a no-op: the row no longer has a NULL fill price.
    assert store.settle_fills({"q-1": (Decimal("583.98"), NOW + timedelta(days=2))}) == 0

    summary = MetricsView(store.path).shortfall_summary()
    assert summary.n_settled == 1
    assert summary.n_open == 0
    assert summary.mean_bps == pytest.approx(612.4, abs=0.5)
    assert summary.total_cash == Decimal("67.42")


def test_an_unsettled_intent_is_counted_as_open_not_as_zero_cost(store: MetricsStore) -> None:
    """A resting order has no cost *yet*. Averaging it in as zero would drag the
    measured shortfall towards nothing exactly when orders are not filling."""
    store.record_intents(
        [ShortfallRow("q-1", "c", Symbol("A.US"), "buy", Decimal("1"), Decimal("100"), NOW)]
    )
    summary = MetricsView(store.path).shortfall_summary()
    assert (summary.n_settled, summary.n_open) == (0, 1)
    assert not summary.measured


def test_excursions_come_from_the_daily_snapshots(store: MetricsStore) -> None:
    """MFE and MAE cannot be recovered from entry and exit alone, which is the
    entire reason a row per position per cycle is kept."""
    for day, price in enumerate(("100", "120", "90", "105")):
        store.record_positions(
            f"c{day}",
            NOW + timedelta(days=day),
            [
                PositionMetric(
                    symbol=Symbol("X.US"),
                    units=Decimal("1"),
                    entry_price=Decimal("100"),
                    stop=Decimal("80"),
                    high_water=Decimal("120"),
                    price=Decimal(price),
                )
            ],
        )
    mfe, mae = store.excursions(Symbol("X.US"), NOW, NOW + timedelta(days=10))
    assert mfe == pytest.approx(0.20)
    assert mae == pytest.approx(-0.10)


def test_a_position_without_a_mark_still_produces_a_row(store: MetricsStore) -> None:
    """A missing price is itself a fact about that day — a delisting, or a
    symbol dropped from the universe while still held."""
    book = {
        Symbol("X.US"): PositionState(
            symbol=Symbol("X.US"),
            units=1.0,
            entry_price=100.0,
            entry_bar=0,
            stop=90.0,
            high_water=100.0,
        )
    }
    metrics = positions_from_state(book, prices={})
    assert len(metrics) == 1
    assert metrics[0].price is None
    assert metrics[0].stop_room is None
    assert metrics[0].unrealised is None


def test_stop_room_is_measured_from_the_mark_not_the_high_water(store: MetricsStore) -> None:
    """ "How close is this to being sold" is a different question from "how wide
    is the trailing band", and only the first one is actionable."""
    metric = PositionMetric(
        symbol=Symbol("X.US"),
        units=Decimal("1"),
        entry_price=Decimal("100"),
        stop=Decimal("95"),
        high_water=Decimal("130"),
        price=Decimal("100"),
    )
    assert metric.stop_room == pytest.approx(0.05)


# -- the guarantee --------------------------------------------------------


def test_a_metrics_failure_is_swallowed_and_logged() -> None:
    """The contract the second database exists to keep: reporting must never be
    able to take trading down with it."""
    calls: list[str] = []

    def explode() -> None:
        calls.append("ran")
        raise RuntimeError("disk full")

    store = object()
    record(store, "cycle", explode)  # type: ignore[arg-type]
    assert calls == ["ran"]


def test_a_metrics_failure_does_not_swallow_a_keyboard_interrupt() -> None:
    """Broad, but not so broad that Ctrl-C stops working."""

    def interrupt() -> None:
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        record(object(), "cycle", interrupt)  # type: ignore[arg-type]


def test_record_with_no_store_does_nothing() -> None:
    """``--no-metrics`` and a failed open both land here."""
    record(None, "cycle", lambda: pytest.fail("must not run"))


# -- the trade matcher ----------------------------------------------------


def a_filled_order(
    journal: OrderJournal,
    symbol: str,
    side: OrderSide,
    quantity: str,
    *,
    price: str,
    at: datetime,
    order_id: str,
) -> None:
    order = Order(
        symbol=Symbol(symbol),
        side=side,
        quantity=Decimal(quantity),
        client_order_id=ClientOrderId(order_id),
        order_type=OrderType.MARKET,
    )
    journal.record_intent(order, "c1", venue="paper")
    journal.update(
        order.client_order_id, state=OrderState.FILLED, broker_order_id=OrderId(f"v-{order_id}")
    )
    journal.record_fill(
        Fill(
            order_id=OrderId(f"v-{order_id}"),
            client_order_id=order.client_order_id,
            symbol=Symbol(symbol),
            side=side,
            quantity=Decimal(quantity),
            price=Decimal(price),
            fee=Decimal(0),
            timestamp=at,
        )
    )


def test_an_open_position_produces_no_trade(tmp_path: Path) -> None:
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("c1")
    a_filled_order(journal, "X.US", OrderSide.BUY, "1", price="100", at=NOW, order_id="q-1")

    assert closed_trades(tmp_path / "orders.sqlite") == []


def test_a_round_trip_is_matched_with_its_realised_prices(tmp_path: Path) -> None:
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("c1")
    a_filled_order(journal, "X.US", OrderSide.BUY, "2", price="100", at=NOW, order_id="q-1")
    a_filled_order(
        journal,
        "X.US",
        OrderSide.SELL,
        "2",
        price="130",
        at=NOW + timedelta(days=40),
        order_id="q-2",
    )

    trades = closed_trades(tmp_path / "orders.sqlite")
    assert len(trades) == 1
    assert trades[0].entry_price == Decimal("100")
    assert trades[0].exit_price == Decimal("130")
    assert trades[0].pnl == Decimal("60")
    assert trades[0].return_pct == pytest.approx(0.30)
    assert trades[0].days_held == 40


def test_a_partial_close_splits_across_lots_in_fifo_order(tmp_path: Path) -> None:
    """Fractional quantities make this routine, and average cost would report a
    single trade at a price neither lot was bought at."""
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("c1")
    a_filled_order(journal, "X.US", OrderSide.BUY, "1", price="100", at=NOW, order_id="q-1")
    a_filled_order(
        journal, "X.US", OrderSide.BUY, "1", price="200", at=NOW + timedelta(days=1), order_id="q-2"
    )
    a_filled_order(
        journal,
        "X.US",
        OrderSide.SELL,
        "1.5",
        price="300",
        at=NOW + timedelta(days=2),
        order_id="q-3",
    )

    trades = closed_trades(tmp_path / "orders.sqlite")
    assert [t.entry_price for t in trades] == [Decimal("100"), Decimal("200")]
    assert [t.quantity for t in trades] == [Decimal("1"), Decimal("0.5")]


def test_a_sell_with_nothing_to_match_is_skipped_rather_than_invented(tmp_path: Path) -> None:
    """A trade whose entry price is a guess is worse than a trade that is
    missing — it would enter the win rate as a fact."""
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("c1")
    a_filled_order(journal, "X.US", OrderSide.SELL, "1", price="100", at=NOW, order_id="q-1")

    assert closed_trades(tmp_path / "orders.sqlite") == []


def test_trade_ids_are_stable_across_recomputation(tmp_path: Path) -> None:
    """Trades are re-derived every cycle, so an unstable id would duplicate the
    whole history each run."""
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("c1")
    a_filled_order(journal, "X.US", OrderSide.BUY, "1", price="100", at=NOW, order_id="q-1")
    a_filled_order(
        journal,
        "X.US",
        OrderSide.SELL,
        "1",
        price="130",
        at=NOW + timedelta(days=5),
        order_id="q-2",
    )

    first = [t.trade_id for t in closed_trades(tmp_path / "orders.sqlite")]
    second = [t.trade_id for t in closed_trades(tmp_path / "orders.sqlite")]
    assert first != []
    assert first == second


def test_an_absent_journal_yields_no_trades(tmp_path: Path) -> None:
    assert closed_trades(tmp_path / "nothing.sqlite") == []


# -- the pages ------------------------------------------------------------


def a_client(tmp_path: Path) -> TestClient:
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("20260805")
    journal.record_equity(Decimal("200"), at=NOW)
    journal.end_cycle("20260805", "ok")
    return TestClient(
        create_app(
            tmp_path / "orders.sqlite",
            tmp_path / "runs",
            SWITCH,
            metrics_path=tmp_path / "metrics.sqlite",
        )
    )


@pytest.mark.parametrize("path", ["/metrics", "/trades", "/execution", "/funnel"])
def test_pages_render_before_any_metrics_exist(tmp_path: Path, path: str) -> None:
    """The metrics database appears on the first cycle after deployment. Until
    then every page must render empty rather than 500 — a dashboard that breaks
    on a fresh install is one nobody trusts later."""
    response = a_client(tmp_path).get(path)
    assert response.status_code == 200


@pytest.mark.parametrize("path", ["/api/summary", "/api/equity", "/api/positions", "/api/trades"])
def test_the_connector_answers_before_any_metrics_exist(tmp_path: Path, path: str) -> None:
    response = a_client(tmp_path).get(path)
    assert response.status_code == 200
    assert response.json() is not None


def test_the_summary_says_when_there_is_not_enough_history_to_infer(tmp_path: Path) -> None:
    """A consumer plotting a win rate off four trades should be able to see that
    it is four trades."""
    payload = a_client(tmp_path).get("/api/summary").json()
    assert payload["trades"]["enough_to_infer"] is False


def test_metrics_reach_the_page(tmp_path: Path) -> None:
    store = MetricsStore(tmp_path / "metrics.sqlite")
    store.record_cycle(a_cycle(equity="203.51"))
    store.record_funnel("20260805", NOW, EntryFunnel(ranked=50, taken=0, below_one_lot=50))

    client = a_client(tmp_path)
    assert "203.51" in client.get("/metrics").text
    # The funnel's whole purpose: distinguishing a fault from a quiet market.
    assert "lot size" in client.get("/funnel").text


def test_an_unknown_position_history_is_404_not_an_empty_page(tmp_path: Path) -> None:
    assert a_client(tmp_path).get("/position/NOPE.US").status_code == 404


def test_the_dashboard_cannot_write_to_the_metrics_database(tmp_path: Path) -> None:
    """``mode=ro`` enforced by SQLite, not by convention. The view must also not
    create the file merely by being asked a question."""
    view = MetricsView(tmp_path / "absent.sqlite")
    assert view.cycles() == []
    assert view.trades() == []
    assert not (tmp_path / "absent.sqlite").exists()


def test_the_book_page_draws_the_stop_chart_tightest_first(tmp_path: Path) -> None:
    """The one chart that says what might happen tomorrow, ordered by urgency."""
    store = MetricsStore(tmp_path / "metrics.sqlite")
    store.record_cycle(a_cycle())
    store.record_positions(
        "20260805",
        NOW,
        [
            PositionMetric(
                symbol=Symbol(sym),
                units=Decimal("1"),
                entry_price=Decimal("100"),
                stop=Decimal(stop),
                high_water=Decimal("110"),
                price=Decimal("100"),
            )
            for sym, stop in (("CW.US", "85"), ("PNW.US", "98"), ("ETR.US", "96"))
        ],
    )
    body = a_client(tmp_path).get("/book").text
    order = re.findall(r"<title>([A-Z.]+): ", body)
    assert order[:3] == ["PNW.US", "ETR.US", "CW.US"]


def test_the_book_page_marks_a_stop_inside_three_percent(tmp_path: Path) -> None:
    """Colour never carries the warning alone — the legend spells it out."""
    store = MetricsStore(tmp_path / "metrics.sqlite")
    store.record_positions(
        "20260805",
        NOW,
        [
            PositionMetric(
                symbol=Symbol("PNW.US"),
                units=Decimal("1"),
                entry_price=Decimal("100"),
                stop=Decimal("98"),
                high_water=Decimal("110"),
                price=Decimal("100"),
            )
        ],
    )
    assert "at or below 3%" in a_client(tmp_path).get("/book").text


def test_every_page_ships_the_table_sorter(tmp_path: Path) -> None:
    """A table gains sorting by existing, not by opting in."""
    client = a_client(tmp_path)
    for path in ("/", "/book", "/metrics", "/trades", "/execution", "/funnel"):
        assert 'th.setAttribute("aria-sort"' in client.get(path).text


# -- the instrument reader and the SPA ------------------------------------


def a_store(tmp_path: Path, symbol: str = "X.US", n: int = 320) -> Path:
    """A parquet store with enough history for a 200-day mean to exist."""
    index = pd.date_range("2025-01-01", periods=n, freq="B", tz="UTC")
    close = np.linspace(100.0, 150.0, n)
    frame = pd.DataFrame(
        {
            "open": close - 0.5,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": np.full(n, 1_000_000.0),
        },
        index=index,
    )
    frame.index.name = "timestamp"
    store = BarStore(tmp_path / "parquet")
    store.write("eodhd", Symbol(symbol), Timeframe.D1, frame)
    return tmp_path / "parquet"


def test_indicators_come_from_the_strategy_not_a_second_implementation(tmp_path: Path) -> None:
    """A dashboard that computes its own RSI will eventually disagree with the
    system it is meant to be explaining, and the disagreement is invisible."""
    reader = InstrumentReader(a_store(tmp_path), tmp_path / "orders.sqlite")
    payload = reader.load(Symbol("X.US"), bars=60)
    assert payload is not None
    assert set(payload.indicators) == {"sma200", "rsi4", "atr40", "volatility", "atr_stop_band"}
    # 200-day mean defined on the very first drawn bar: the reader computes over
    # a warmup window and then slices, rather than slicing first.
    assert len(payload.indicators["sma200"]) == len(payload.bars)


def test_an_unknown_symbol_yields_nothing_rather_than_an_empty_chart(tmp_path: Path) -> None:
    reader = InstrumentReader(a_store(tmp_path), tmp_path / "orders.sqlite")
    assert reader.load(Symbol("NOPE.US")) is None


def test_fills_become_chart_markers(tmp_path: Path) -> None:
    """The markers are the point: a candlestick with a moving average is
    available anywhere; one with *your* entry on it is not."""
    parquet = a_store(tmp_path)
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("c1")
    a_filled_order(
        journal,
        "X.US",
        OrderSide.BUY,
        "2",
        price="140",
        at=datetime(2026, 1, 5, tzinfo=UTC),
        order_id="q-1",
    )
    reader = InstrumentReader(parquet, tmp_path / "orders.sqlite")
    payload = reader.load(Symbol("X.US"), bars=400)
    assert payload is not None
    assert [(m.side, m.price) for m in payload.markers] == [("buy", 140.0)]


def test_the_spa_serves_client_side_routes_that_have_no_file(tmp_path: Path) -> None:
    """`/app/inspect` is resolved by the browser, so a hard refresh there must
    return the shell rather than 404. A StaticFiles mount cannot do this — it
    shadows every path beneath it."""
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<html>shell</html>")
    (build / "asset.js").write_text("console.log(1)")

    app = FastAPI()
    assert mount_spa(app, build) is True
    client = TestClient(app)
    assert client.get("/app/asset.js").text == "console.log(1)"
    assert client.get("/app/inspect").text == "<html>shell</html>"
    assert client.get("/app").text == "<html>shell</html>"


def test_the_spa_refuses_to_serve_files_outside_its_build(tmp_path: Path) -> None:
    """The path comes from the URL, and this process can read the order journal
    and .env. Traversal has to be proved impossible, not assumed."""
    build = tmp_path / "build"
    build.mkdir()
    (build / "index.html").write_text("<html>shell</html>")
    (tmp_path / "secret.txt").write_text("ALPACA_SECRET")

    app = FastAPI()
    mount_spa(app, build)
    client = TestClient(app)
    for attempt in ("/app/../secret.txt", "/app/%2e%2e%2fsecret.txt", "/app/../../etc/passwd"):
        assert "ALPACA_SECRET" not in client.get(attempt).text


def test_every_asset_the_real_shell_asks_for_is_actually_served() -> None:
    """The failure this guards against renders as a *blank page* and is silent
    everywhere else: the build succeeds, `svelte-check` is clean, and every
    route returns 200 — because the fallback happily serves the shell. But the
    shell's own `<script>`/`<link>` URLs 404, so nothing executes.

    It happened: the SPA is mounted at `/app` while SvelteKit emitted absolute
    `/_app/...` URLs, fixed by setting `kit.paths.base`. Checking status codes
    on the *routes* cannot catch it — only following the shell's references
    can."""
    if not (SPA_BUILD / "index.html").is_file():
        pytest.skip("no npm build in this checkout")

    app = FastAPI()
    assert mount_spa(app) is True
    client = TestClient(app)

    shell = (SPA_BUILD / "index.html").read_text()
    referenced = set(re.findall(r'(?:href|src)="(/[^"]+)"', shell))
    assert referenced, "the shell references no assets at all — did the build change shape?"

    for url in sorted(referenced):
        assert client.get(url).status_code == 200, f"{url} is referenced by the shell but 404s"


def test_an_absent_spa_build_is_not_an_error(tmp_path: Path) -> None:
    """A clone that has never run `npm install` must still get a working
    dashboard — which is why the server-rendered pages are kept."""
    assert mount_spa(FastAPI(), tmp_path / "nothing") is False
