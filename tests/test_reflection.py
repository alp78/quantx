"""Exit reasons, the trial ledger, and the weekly post-mortem.

Three ways of asking the system what it did, and the shared property under all
of them is that **the answer is computed, not remembered**. A reason recalled
from the day of the trade, a trial count recalled from the sweep, and a weekly
review recalled from a scrollback buffer are all the same failure — and all
three bias in the flattering direction.

So the tests here are mostly about honesty rather than arithmetic: that a
replayed cycle cannot rewrite the reason it originally recorded, that a re-run
under changed code is counted as the extra look it is, and that a report does
not accuse the system of missing cycles that predate its own database.
"""

from __future__ import annotations

import json
import sqlite3
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from quantx import config
from quantx.execution.journal import OrderJournal
from quantx.execution.state import OrderState
from quantx.ops import postmortem
from quantx.ops.metrics import CycleMetrics, ExitReasonRow, MetricsStore, ShortfallRow
from quantx.ops.postmortem import Brief, build, narrate
from quantx.ops.trades import closed_trades
from quantx.research.runs import RunStore
from quantx.research.trials import census
from quantx.types import (
    ClientOrderId,
    Fill,
    Order,
    OrderId,
    OrderSide,
    OrderType,
    Symbol,
)
from quantx.web.metrics import MetricsView

NOW = datetime(2026, 8, 5, tzinfo=UTC)


@pytest.fixture
def store(tmp_path: Path) -> MetricsStore:
    return MetricsStore(tmp_path / "metrics.sqlite")


def an_exit(
    order_id: str = "q-sell",
    symbol: str = "PNW.US",
    reason: str = "stop",
) -> ExitReasonRow:
    return ExitReasonRow(
        client_order_id=order_id,
        cycle_id="20260805",
        symbol=Symbol(symbol),
        reason=reason,
        decided_at=NOW,
    )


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


# -- exit reasons ---------------------------------------------------------


def test_the_first_reason_recorded_survives_a_replay(store: MetricsStore) -> None:
    """Same argument as the planned price: on a replay the strategy re-derives
    the decision from a panel that has moved, and the reason that actually
    caused the order is the first one."""
    store.record_exits([an_exit(reason="stop")])
    store.record_exits([an_exit(reason="delisted")])

    assert store.exit_reasons(["q-sell"]) == {"q-sell": "stop"}


def test_an_exit_this_system_did_not_decide_has_no_reason(store: MetricsStore) -> None:
    """A manual sale at the venue, or a flatten. The absence has to be readable
    as information rather than crashing the lookup."""
    assert store.exit_reasons(["never-seen"]) == {}
    assert store.exit_reasons([]) == {}


def test_reasons_are_looked_up_beyond_sqlites_parameter_limit(store: MetricsStore) -> None:
    """SQLite caps host parameters at 999. A long-running account's trade
    history passes that, and the failure would be an OperationalError years from
    now on the one query nobody tests."""
    store.record_exits([an_exit(order_id=f"q-{i}") for i in range(1200)])

    found = store.exit_reasons([f"q-{i}" for i in range(1200)])

    assert len(found) == 1200


def test_the_closing_order_id_reaches_the_trade(tmp_path: Path) -> None:
    """The join that lets a reason find its trade days after the decision."""
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("c1")
    a_filled_order(journal, "X.US", OrderSide.BUY, "2", price="100", at=NOW, order_id="q-buy")
    a_filled_order(
        journal,
        "X.US",
        OrderSide.SELL,
        "2",
        price="130",
        at=NOW + timedelta(days=40),
        order_id="q-sell",
    )

    trades = closed_trades(tmp_path / "orders.sqlite")

    assert [t.exit_order_id for t in trades] == ["q-sell"]


def test_one_sell_closing_two_lots_gives_both_trades_the_same_reason(tmp_path: Path) -> None:
    """FIFO splits a partial close into several trades. They share a closing
    order, so they share its reason — and the trade id must not be derived from
    it, or the two rows would collide."""
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("c1")
    a_filled_order(journal, "X.US", OrderSide.BUY, "1", price="100", at=NOW, order_id="q-b1")
    a_filled_order(
        journal,
        "X.US",
        OrderSide.BUY,
        "1",
        price="200",
        at=NOW + timedelta(days=1),
        order_id="q-b2",
    )
    a_filled_order(
        journal,
        "X.US",
        OrderSide.SELL,
        "2",
        price="300",
        at=NOW + timedelta(days=2),
        order_id="q-sell",
    )

    trades = closed_trades(tmp_path / "orders.sqlite")

    assert len(trades) == 2
    assert {t.exit_order_id for t in trades} == {"q-sell"}
    assert len({t.trade_id for t in trades}) == 2


def test_a_trade_carries_its_reason_into_the_store_and_out_again(
    store: MetricsStore, tmp_path: Path
) -> None:
    store.record_exits([an_exit(order_id="q-sell", symbol="X.US", reason="delisted")])
    journal = OrderJournal(tmp_path / "orders.sqlite")
    journal.start_cycle("c1")
    a_filled_order(journal, "X.US", OrderSide.BUY, "1", price="100", at=NOW, order_id="q-buy")
    a_filled_order(
        journal,
        "X.US",
        OrderSide.SELL,
        "1",
        price="90",
        at=NOW + timedelta(days=5),
        order_id="q-sell",
    )

    trades = closed_trades(tmp_path / "orders.sqlite")
    reasons = store.exit_reasons([t.exit_order_id for t in trades])
    store.record_trades([t.as_row(exit_reason=reasons.get(t.exit_order_id)) for t in trades])

    view = MetricsView(tmp_path / "metrics.sqlite")
    assert [t.exit_reason for t in view.trades()] == ["delisted"]
    assert view.exit_reason_counts() == [("delisted", 1)]


def test_a_dashboard_reading_a_database_without_the_column_still_renders(tmp_path: Path) -> None:
    """The reader opens ``mode=ro`` and therefore cannot migrate. Started against
    a database whose columns predate it, it has to degrade to "unknown" — the
    cycle adds the column on its next run."""
    path = tmp_path / "metrics.sqlite"
    MetricsStore(path)
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE trades DROP COLUMN exit_reason")
    conn.execute(
        "INSERT INTO trades (trade_id, symbol, quantity, entry_at, exit_at, entry_price,"
        " exit_price, pnl, return_pct) VALUES ('t1','X.US','1',?,?, '100','130','30',0.3)",
        (NOW.isoformat(), NOW.isoformat()),
    )
    conn.commit()
    conn.close()

    rows = MetricsView(path).trades()

    assert len(rows) == 1
    assert rows[0].exit_reason is None


def test_the_column_is_added_to_a_database_that_predates_it(tmp_path: Path) -> None:
    """``CREATE TABLE IF NOT EXISTS`` is a no-op on an existing table, so a new
    column reaches a fresh install and silently misses every live one."""
    path = tmp_path / "metrics.sqlite"
    MetricsStore(path)
    conn = sqlite3.connect(path)
    conn.execute("ALTER TABLE trades DROP COLUMN exit_reason")
    conn.close()

    MetricsStore(path)
    MetricsStore(path)  # idempotent

    conn = sqlite3.connect(path)
    columns = [r[1] for r in conn.execute("PRAGMA table_info(trades)")]
    conn.close()
    assert "exit_reason" in columns


# -- the trial ledger -----------------------------------------------------


def a_run(root: Path, run_id: str, commit: str, sharpe: float, *, system: str = "4") -> None:
    """Write a run record straight to disk, which is what ``RunStore`` reads."""
    directory = root / run_id
    directory.mkdir(parents=True, exist_ok=True)
    payload: dict[str, Any] = {
        "run_id": run_id,
        "kind": "backtest",
        "label": f"{run_id} @ {commit}",
        "params": {"system": system},
        "metrics": {"sharpe": sharpe},
        "commit": commit,
        "dirty": False,
        "created_at": NOW.isoformat(),
    }
    (directory / "run.json").write_text(json.dumps(payload))
    with (directory / "history.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload) + "\n")


def test_each_parameter_set_is_one_trial(tmp_path: Path) -> None:
    a_run(tmp_path, "backtest-a", "commit1", 0.9)
    a_run(tmp_path, "backtest-b", "commit1", 1.1)

    found = census(RunStore(tmp_path))

    assert found.n == 2


def test_rerunning_the_same_experiment_under_changed_code_is_another_trial(
    tmp_path: Path,
) -> None:
    """The one people argue away. Changing the ranker and re-running is another
    draw, and the better of the two numbers is the one that gets quoted."""
    a_run(tmp_path, "backtest-a", "commit1", 0.9)
    a_run(tmp_path, "backtest-a", "commit2", 1.4)

    found = census(RunStore(tmp_path))

    assert found.n == 2
    assert found.best is not None
    assert found.best.score == 1.4


def test_rerunning_identical_code_is_not_another_trial(tmp_path: Path) -> None:
    """Same parameters, same commit, same number. Counting it would penalise a
    re-run after a crash."""
    a_run(tmp_path, "backtest-a", "commit1", 0.9)
    a_run(tmp_path, "backtest-a", "commit1", 0.9)

    assert census(RunStore(tmp_path)).n == 1


def test_a_system_filter_does_not_count_the_other_system(tmp_path: Path) -> None:
    a_run(tmp_path, "backtest-a", "commit1", 0.9, system="4")
    a_run(tmp_path, "backtest-b", "commit1", 2.0, system="1")

    assert census(RunStore(tmp_path), system="4").n == 1


def test_more_trials_make_the_same_score_less_significant(tmp_path: Path) -> None:
    """The whole point. A result that survives four looks need not survive four
    hundred, and nothing about the result itself changes in between."""
    for i in range(4):
        a_run(tmp_path, f"backtest-{i}", "commit1", 0.9 + i * 0.05)
    few = census(RunStore(tmp_path))

    for i in range(4, 400):
        a_run(tmp_path, f"backtest-{i}", "commit1", 0.9 + (i % 8) * 0.05)
    many = census(RunStore(tmp_path))

    assert many.n > few.n
    assert many.expected_max > few.expected_max
    # A short sample deliberately: DSR saturates at exactly 1.0 for a strong
    # score over decades, so measuring the effect over 24 years of daily bars
    # would compare 1.0 against 1.0 and pass whatever the code did.
    observed, window = 0.5, 30
    assert many.deflate(observed, n_observations=window) < few.deflate(
        observed, n_observations=window
    )


def test_a_single_trial_deflates_to_nothing(tmp_path: Path) -> None:
    """With no sweep there is no selection to correct for, and inventing a
    penalty would be as dishonest as ignoring one."""
    a_run(tmp_path, "backtest-a", "commit1", 0.9)

    found = census(RunStore(tmp_path))

    assert found.score_variance == 0.0
    assert found.expected_max == 0.0


def test_runs_without_the_statistic_are_counted_as_uncounted(tmp_path: Path) -> None:
    """Reported rather than dropped silently: a large number here means the
    census is counting a different population from the one selected on."""
    a_run(tmp_path, "backtest-a", "commit1", 0.9)

    assert census(RunStore(tmp_path), statistic="mar").unscored == 1


def test_an_empty_store_is_not_an_error(tmp_path: Path) -> None:
    found = census(RunStore(tmp_path / "nothing"))

    assert found.n == 0
    assert found.best is None
    assert found.deflate(n_observations=100) == 0.0


# -- the post-mortem ------------------------------------------------------


def a_cycle_row(store: MetricsStore, cycle_id: str, at: datetime, **kwargs: Any) -> None:
    defaults: dict[str, Any] = {
        "equity": Decimal("200"),
        "drawdown": 0.0,
        "state": "NORMAL",
        "outcome": "ok",
    }
    store.record_cycle(CycleMetrics(cycle_id=cycle_id, observed_at=at, **{**defaults, **kwargs}))


def test_a_young_database_is_not_accused_of_missing_cycles(
    store: MetricsStore, tmp_path: Path
) -> None:
    """The first report this produced said twenty cycles were missed. Nothing was
    missed — the table had existed for two days. A report whose first finding is
    wrong is a report that teaches you to skim it."""
    a_cycle_row(store, "c1", NOW - timedelta(days=1))

    brief = build(tmp_path / "metrics.sqlite", days=30, now=NOW)

    assert brief.recording_since is not None
    assert brief.observed_days < brief.days
    assert not any(f.topic == "cycles" for f in brief.findings)


def test_a_gap_inside_a_covered_window_is_still_a_problem(
    store: MetricsStore, tmp_path: Path
) -> None:
    """The correction above must not swallow the finding it sits beside. This
    database starts one day into the window, so a naive "young database" special
    case would excuse the twenty-seven sessions it then missed."""
    a_cycle_row(store, "old", NOW - timedelta(days=29))
    a_cycle_row(store, "new", NOW - timedelta(days=1))

    brief = build(tmp_path / "metrics.sqlite", days=30, now=NOW)

    assert any(f.topic == "cycles" and f.severity == "problem" for f in brief.findings)


def test_no_cycle_at_all_is_a_problem(store: MetricsStore, tmp_path: Path) -> None:
    a_cycle_row(store, "ancient", NOW - timedelta(days=400))

    brief = build(tmp_path / "metrics.sqlite", days=7, now=NOW)

    assert any("no cycle ran" in f.headline for f in brief.problems)


def test_a_latched_kill_switch_is_a_problem(store: MetricsStore, tmp_path: Path) -> None:
    a_cycle_row(store, "c1", NOW - timedelta(days=1), state="HALTED")

    brief = build(tmp_path / "metrics.sqlite", days=7, now=NOW)

    assert any(f.topic == "kill switch" for f in brief.problems)


def test_shortfall_far_over_budget_is_a_problem_not_a_note(
    store: MetricsStore, tmp_path: Path
) -> None:
    """Above twice the backtest's assumption the stored returns are not merely
    optimistic, they are wrong — the number is subtracted from every trade."""
    row = ShortfallRow(
        client_order_id="q-1",
        cycle_id="c1",
        symbol=Symbol("X.US"),
        side="buy",
        quantity=Decimal("1"),
        planned_price=Decimal("100"),
        planned_at=NOW - timedelta(days=1),
    )
    store.record_intents([row, replace(row, client_order_id="q-2")])
    store.settle_fills(
        {
            "q-1": (Decimal("101"), NOW),  # 100 bps
            "q-2": (Decimal("101"), NOW),
        }
    )
    a_cycle_row(store, "c1", NOW - timedelta(days=1))

    brief = build(tmp_path / "metrics.sqlite", days=7, now=NOW)

    assert any(f.topic == "execution" for f in brief.problems)


def test_a_book_exiting_on_delistings_is_a_universe_problem(
    store: MetricsStore, tmp_path: Path
) -> None:
    a_cycle_row(store, "c1", NOW - timedelta(days=1))
    store.record_trades(
        [
            {
                "trade_id": f"t{i}",
                "symbol": "X.US",
                "quantity": "1",
                "entry_at": NOW.isoformat(),
                "exit_at": NOW.isoformat(),
                "entry_price": "100",
                "exit_price": "90",
                "pnl": "-10",
                "return_pct": -0.1,
                "days_held": 3,
                "mfe": None,
                "mae": None,
                "exit_reason": "delisted" if i < 3 else "stop",
            }
            for i in range(4)
        ]
    )

    brief = build(tmp_path / "metrics.sqlite", days=7, now=NOW)

    assert any(f.topic == "exits" for f in brief.problems)


def test_a_clean_week_says_so_rather_than_manufacturing_concern(
    store: MetricsStore, tmp_path: Path
) -> None:
    for day in range(1, 8):
        a_cycle_row(store, f"c{day}", NOW - timedelta(days=day))

    brief = build(tmp_path / "metrics.sqlite", days=7, now=NOW)

    assert not brief.problems
    assert "Nothing flagged" in brief.as_text() or not brief.findings


def test_the_brief_renders_without_a_model(store: MetricsStore, tmp_path: Path) -> None:
    """`as_text` is the authoritative report. Narration is the optional part, so
    the text has to stand alone."""
    a_cycle_row(store, "c1", NOW - timedelta(days=1))

    text = build(tmp_path / "metrics.sqlite", days=7, now=NOW).as_text()

    assert "Post-mortem" in text
    assert "kill switch" in text


def test_the_trading_cycle_cannot_reach_the_narrator() -> None:
    """The standing rule is that no model sits in the order path, and the
    distance between "a model explains the metrics" and "a model influences an
    order" is exactly one careless import.

    Asserted on the module graph rather than trusted, because the failure would
    be invisible: everything would still pass, and the dependency would only
    matter on the day the network was slow while an order was being sized.
    """
    import quantx.run_cycle  # noqa: PLC0415

    reachable: set[str] = set()
    frontier = ["quantx.run_cycle"]
    while frontier:
        name = frontier.pop()
        module = sys.modules.get(name)
        if module is None:
            continue
        for value in vars(module).values():
            child = getattr(value, "__module__", None) or getattr(value, "__name__", None)
            if isinstance(child, str) and child.startswith("quantx.") and child not in reachable:
                reachable.add(child)
                frontier.append(child)

    assert "quantx.ops.postmortem" not in reachable
    assert not any(m.startswith("anthropic") for m in vars(quantx.run_cycle))


def test_narration_refuses_rather_than_guessing_when_there_is_no_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing key must raise, so the caller falls back to the computed brief
    instead of printing an empty review that looks like a clean bill of health."""
    # An installed copy has no SDK at all, and refuses one step earlier for
    # that reason. This is about the step after it.
    pytest.importorskip("anthropic")
    # `Settings` is frozen, so the field cannot be set — replace the object the
    # module resolved instead. Frozen is the right call for config and this is
    # the cost of it.
    monkeypatch.setattr(
        postmortem,
        "settings",
        config.settings.model_copy(update={"anthropic_api_key": None}),
    )
    brief = Brief(
        since=NOW - timedelta(days=7),
        until=NOW,
        recording_since=None,
        n_cycles=5,
        n_failed=0,
        equity=Decimal("200"),
        drawdown=0.0,
        kill_switch="NORMAL",
        n_positions=10,
        shortfall_median_bps=None,
        shortfall_settled=0,
        shortfall_open=0,
        n_trades=0,
        exit_reasons=(),
    )

    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        narrate(brief)
