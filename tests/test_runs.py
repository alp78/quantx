"""The run store.

The properties worth testing are the ones that decide whether a stored result
can be trusted six months later: that the same experiment lands in the same
place, that overwriting it does not erase the fact that a number moved, and
that a result from a dirty tree says so.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd
import pytest

from quantx.research.engine import Trade
from quantx.research.metrics import PerformanceSummary
from quantx.research.portfolio import PortfolioTrade
from quantx.research.runs import (
    UNKNOWN_COMMIT,
    Provenance,
    RunRecord,
    RunStore,
    capture_provenance,
    metrics_of,
    run_id_for,
    trades_frame,
)
from quantx.types import Symbol

CLEAN = Provenance(commit="a" * 40, dirty=False)
DIRTY = Provenance(commit="a" * 40, dirty=True)


@pytest.fixture
def store(tmp_path: Path) -> RunStore:
    return RunStore(tmp_path / "runs")


@pytest.fixture
def fixed_provenance(monkeypatch: pytest.MonkeyPatch):
    """Pin provenance so tests do not depend on the working tree's state."""

    def pin(provenance: Provenance) -> None:
        monkeypatch.setattr(
            "quantx.research.runs.capture_provenance", lambda _repo=None: provenance
        )

    return pin


def a_curve(n: int = 5) -> pd.Series:
    index = pd.date_range("2020-01-01", periods=n, freq="D", tz="UTC")
    return pd.Series([100.0 + i for i in range(n)], index=index)


# -- identity ---------------------------------------------------------------


def test_the_same_experiment_gets_the_same_id():
    """Otherwise re-running produces a near-duplicate nobody can tell apart."""
    params = {"system": "4", "symbols": 2500, "policy": "evaluated"}
    assert run_id_for("backtest", params) == run_id_for(
        "backtest", dict(reversed(list(params.items())))
    )


def test_different_parameters_get_different_ids():
    assert run_id_for("backtest", {"system": "1"}) != run_id_for("backtest", {"system": "4"})


def test_kind_separates_ids():
    assert run_id_for("backtest", {"system": "4"}) != run_id_for("permutation", {"system": "4"})


def test_a_non_serialisable_parameter_still_contributes(store: RunStore):
    """It must not raise, and it must not collapse two runs into one."""
    first = run_id_for("backtest", {"when": datetime(2020, 1, 1, tzinfo=UTC)})
    second = run_id_for("backtest", {"when": datetime(2021, 1, 1, tzinfo=UTC)})
    assert first != second


# -- saving and loading -----------------------------------------------------


def test_a_saved_run_round_trips(store: RunStore, fixed_provenance):
    fixed_provenance(CLEAN)
    saved = store.save("backtest", "System 4", {"system": "4"}, {"cagr": 0.1122, "mar": 0.63})

    loaded = store.load(saved.run_id)
    assert loaded.label == "System 4"
    assert loaded.metrics["mar"] == pytest.approx(0.63)
    assert loaded.provenance == CLEAN


def test_loading_an_absent_run_raises(store: RunStore):
    with pytest.raises(KeyError, match="no run"):
        store.load("backtest-deadbeef")


def test_re_running_replaces_rather_than_accumulates(store: RunStore, fixed_provenance):
    fixed_provenance(CLEAN)
    params = {"system": "4"}
    store.save("backtest", "System 4", params, {"cagr": 0.10})
    store.save("backtest", "System 4", params, {"cagr": 0.11})

    records = store.records()
    assert len(records) == 1
    assert records[0].metrics["cagr"] == pytest.approx(0.11)


def test_records_are_newest_first(store: RunStore, fixed_provenance):
    fixed_provenance(CLEAN)
    store.save("backtest", "old", {"a": 1}, {}, now=datetime(2020, 1, 1, tzinfo=UTC))
    store.save("backtest", "new", {"a": 2}, {}, now=datetime(2026, 1, 1, tzinfo=UTC))

    assert [r.label for r in store.records()] == ["new", "old"]


def test_records_can_be_filtered_by_kind(store: RunStore, fixed_provenance):
    fixed_provenance(CLEAN)
    store.save("backtest", "b", {"a": 1}, {})
    store.save("permutation", "p", {"a": 1}, {})

    assert [r.kind for r in store.records(kind="permutation")] == ["permutation"]


def test_an_empty_store_lists_nothing(store: RunStore):
    assert store.records() == []


def test_a_corrupt_run_is_skipped_not_fatal(store: RunStore, fixed_provenance):
    """One bad directory must not take the whole dashboard down with it."""
    fixed_provenance(CLEAN)
    store.save("backtest", "good", {"a": 1}, {})
    broken = store.path_for("backtest-notreal")
    broken.mkdir(parents=True)
    (broken / "run.json").write_text("{not json", encoding="utf-8")

    assert [r.label for r in store.records()] == ["good"]


# -- history ----------------------------------------------------------------


def test_overwriting_keeps_the_earlier_result_in_history(store: RunStore, fixed_provenance):
    """The evidence that a fix moved a number must survive the re-run."""
    params = {"system": "4"}
    fixed_provenance(Provenance(commit="b" * 40, dirty=False))
    store.save("backtest", "System 4", params, {"cagr": 0.10})
    fixed_provenance(Provenance(commit="c" * 40, dirty=False))
    saved = store.save("backtest", "System 4", params, {"cagr": 0.11})

    history = store.history(saved.run_id)
    assert [h.metrics["cagr"] for h in history] == pytest.approx([0.10, 0.11])
    assert [h.provenance.commit[0] for h in history] == ["b", "c"]


def test_history_of_an_unknown_run_is_empty(store: RunStore):
    assert store.history("backtest-nothing") == []


# -- provenance -------------------------------------------------------------


def test_a_dirty_tree_is_not_reproducible():
    assert CLEAN.reproducible
    assert not DIRTY.reproducible


def test_an_unknown_commit_is_never_reproducible():
    """Even a tree reported clean is worthless if the commit is unknown."""
    assert not Provenance(commit=UNKNOWN_COMMIT, dirty=False).reproducible


def test_provenance_without_git_is_conservative(tmp_path: Path):
    """No git means the question is unanswerable, which must not read as clean."""
    provenance = capture_provenance(tmp_path)
    if provenance.commit == UNKNOWN_COMMIT:
        assert not provenance.reproducible
    else:  # tmp_path sat inside a repo; the point is only that it did not lie
        assert provenance.commit != ""


def test_provenance_reads_the_real_repo():
    provenance = capture_provenance(Path(__file__).resolve().parent)
    assert len(provenance.commit) == 40


def test_provenance_prints_short_and_flags_dirt():
    assert str(CLEAN) == "aaaaaaaa"
    assert str(DIRTY) == "aaaaaaaa+dirty"


# -- artefacts --------------------------------------------------------------


def test_an_equity_curve_round_trips(store: RunStore, fixed_provenance):
    fixed_provenance(CLEAN)
    curve = a_curve()
    saved = store.save("backtest", "s", {"a": 1}, {}, equity=curve)

    loaded = store.equity(saved.run_id)
    assert loaded is not None
    # check_freq=False: parquet does not carry the index's freq attribute, and a
    # real equity curve indexed by a trading calendar has none anyway.
    pd.testing.assert_series_equal(loaded, curve.rename("equity"), check_freq=False)


def test_a_run_without_a_curve_reports_none(store: RunStore, fixed_provenance):
    fixed_provenance(CLEAN)
    saved = store.save("backtest", "s", {"a": 1}, {})
    assert store.equity(saved.run_id) is None
    assert store.trades(saved.run_id) is None


def test_trades_round_trip(store: RunStore, fixed_provenance):
    fixed_provenance(CLEAN)
    trade = _trade()
    saved = store.save("backtest", "s", {"a": 1}, {}, trades=[trade])

    frame = store.trades(saved.run_id)
    assert frame is not None
    assert len(frame) == 1
    assert frame["pnl"].iloc[0] == pytest.approx(50.0)


def test_an_empty_trade_list_still_has_columns():
    """A zero-column frame would break every reader downstream."""
    frame = trades_frame([])
    assert list(frame.columns) == [
        "symbol",
        "entry_time",
        "exit_time",
        "entry_price",
        "exit_price",
        "quantity",
        "costs",
        "pnl",
        "exit_reason",
    ]


def test_both_round_trip_types_can_be_stored():
    """The failure this pins cost a completed Test C run.

    ``Trade`` carries a signed ``quantity`` and no symbol; ``PortfolioTrade``
    carries ``units``, a symbol and an exit reason. Reading only the first
    shape raised ``AttributeError`` after the backtest had already finished.
    """
    portfolio_trade = PortfolioTrade(
        symbol=Symbol("AAPL.US"),
        entry_time=pd.Timestamp("2020-01-01", tz="UTC"),
        exit_time=pd.Timestamp("2020-03-01", tz="UTC"),
        entry_bar=0,
        exit_bar=42,
        entry_price=100.0,
        exit_price=110.0,
        units=5.0,
        costs=2.0,
        pnl=50.0,
        exit_reason="stop",
    )
    frame = trades_frame([_trade(), portfolio_trade])

    assert list(frame["quantity"]) == pytest.approx([5.0, 5.0])
    assert list(frame["symbol"]) == ["", "AAPL.US"]
    assert list(frame["exit_reason"]) == ["", "stop"]


def test_a_half_written_record_is_never_left_behind(store: RunStore, fixed_provenance):
    fixed_provenance(CLEAN)
    saved = store.save("backtest", "s", {"a": 1}, {"cagr": 0.1})
    assert not list(store.path_for(saved.run_id).glob("*.tmp"))
    json.loads((store.path_for(saved.run_id) / "run.json").read_text(encoding="utf-8"))


# -- metrics extraction -----------------------------------------------------


def test_metrics_of_takes_the_numbers_off_a_summary():
    summary = PerformanceSummary(
        total_return=1.0,
        cagr=0.11,
        max_drawdown=-0.2,
        max_drawdown_duration=100,
        sharpe=0.9,
        mar=0.63,
        win_rate=0.4,
        win_loss_ratio=2.0,
        n_trades=50,
        total_costs=10.0,
        final_equity=200.0,
        turnover=4.37,
        held_to_term=0.265,
    )
    metrics = metrics_of(summary)
    assert metrics["mar"] == pytest.approx(0.63)
    assert metrics["n_trades"] == pytest.approx(50)


def test_metrics_of_drops_booleans():
    """isinstance(True, int) is true, so a flag would be stored as a measurement."""
    assert metrics_of({"cagr": 0.1, "passed": True}) == {"cagr": 0.1}


def test_metrics_of_drops_text():
    assert metrics_of({"cagr": 0.1, "policy": "evaluated"}) == {"cagr": 0.1}


# -- serialisation ----------------------------------------------------------


def test_a_record_survives_json():
    record = RunRecord(
        run_id="backtest-abc",
        kind="backtest",
        label="System 4",
        params={"system": "4"},
        metrics={"cagr": 0.11},
        provenance=CLEAN,
        created_at=datetime(2026, 7, 30, tzinfo=UTC),
    )
    assert RunRecord.from_json(record.to_json()) == record


def _trade() -> Trade:
    return Trade(
        entry_time=pd.Timestamp("2020-01-01", tz="UTC"),
        exit_time=pd.Timestamp("2020-03-01", tz="UTC"),
        entry_price=100.0,
        exit_price=110.0,
        quantity=5.0,
        costs=2.0,
        pnl=50.0,
    )
