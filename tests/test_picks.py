"""Picks: the one place a person's choice enters the order path.

Two kinds of test. The small ones pin the rules of the list itself. The long
one runs real cycles on the built-in simulator over a week of invented prices,
because the promises that matter are about sequences of nights: a pick is
bought once, a stop sells it, and nothing buys it back.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quantx import run_cycle
from quantx.config import settings
from quantx.data import BarStore
from quantx.execution.journal import OrderJournal
from quantx.execution.paper import PaperBroker
from quantx.execution.plan import SystemPlanner, rules_for
from quantx.picks import Pick, PickBook, as_symbol
from quantx.research.panel import Panel
from quantx.strategies.picks import UserPicks
from quantx.strategies.targets import PositionState, StopPolicy
from quantx.types import OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol, Timeframe

TODAY = date(2026, 12, 28)
AAA, BBB, CCC = Symbol("AAA.US"), Symbol("BBB.US"), Symbol("CCC.US")


# -- a ticker is a string that becomes an order ----------------------------------


@pytest.mark.parametrize(
    ("typed", "symbol"),
    [("nvda", "NVDA.US"), ("NVDA", "NVDA.US"), (" MSFT.US ", "MSFT.US"), ("brk.b", "BRK-B.US")],
)
def test_a_ticker_is_accepted_however_it_is_typed(typed: str, symbol: str):
    assert as_symbol(typed) == Symbol(symbol)


@pytest.mark.parametrize(
    "typed", ["", "NESN.SW", "BTC/USDT", "AAPL; rm -rf", "TOOLONGNAME", "7UP", "A B"]
)
def test_anything_that_is_not_a_us_ticker_is_refused(typed: str):
    with pytest.raises(ValueError, match="not a US ticker"):
        as_symbol(typed)


# -- the list ----------------------------------------------------------------------


def test_picks_are_traded_in_the_order_they_were_picked(tmp_path: Path):
    book = PickBook(tmp_path / "picks.json")
    for symbol in (BBB, AAA, CCC):
        book.add(symbol, today=TODAY)
    book.save()

    assert PickBook(book.path).active() == (BBB, AAA, CCC)


def test_picking_twice_changes_nothing(tmp_path: Path):
    book = PickBook(tmp_path / "picks.json")
    first = book.add(AAA, today=TODAY, note="the first reason")
    book.add(BBB, today=TODAY)

    again = book.add(AAA, today=TODAY + timedelta(days=3), note="a second thought")

    assert again == first
    assert book.active() == (AAA, BBB), "and it keeps its place in the queue"


def test_a_removed_pick_waits_to_be_sold_and_is_no_longer_bought(tmp_path: Path):
    book = PickBook(tmp_path / "picks.json")
    book.add(AAA, today=TODAY)
    book.add(BBB, today=TODAY)

    book.remove(AAA, today=TODAY)

    assert book.active() == (BBB,)
    assert book.selling() == (AAA,)


def test_a_pick_can_be_dropped_while_its_position_is_kept(tmp_path: Path):
    book = PickBook(tmp_path / "picks.json")
    book.add(AAA, today=TODAY)

    kept = book.remove(AAA, today=TODAY, keep_position=True)

    assert kept is not None
    assert kept.status == "closed"
    assert book.selling() == (), "so the cycle is not asked to sell it"


def test_settling_retires_what_the_plan_is_closing(tmp_path: Path):
    book = PickBook(tmp_path / "picks.json")
    for symbol in (AAA, BBB, CCC):
        book.add(symbol, today=TODAY)
    book.remove(CCC, today=TODAY)  # never bought: nothing to sell

    retired = book.settle({AAA: "stop"}, today=TODAY + timedelta(days=1))

    assert {(p.symbol, p.closed_reason) for p in retired} == {(AAA, "stop"), (CCC, "removed")}
    assert book.active() == (BBB,)
    assert book.selling() == ()
    assert book.settle({AAA: "stop"}, today=TODAY) == [], "settling twice retires nothing new"


def test_a_stopped_pick_can_be_picked_again_and_goes_to_the_back(tmp_path: Path):
    book = PickBook(tmp_path / "picks.json")
    book.add(AAA, today=TODAY)
    book.add(BBB, today=TODAY)
    book.settle({AAA: "stop"}, today=TODAY)

    again = book.add(AAA, today=TODAY + timedelta(days=5))

    assert again.status == "active"
    assert again.added == "2027-01-02"
    assert book.active() == (BBB, AAA)


def test_the_file_is_plain_and_survives_a_round_trip(tmp_path: Path):
    book = PickBook(tmp_path / "state" / "picks.json")
    book.add(AAA, today=TODAY, source="ai", note="uptrend, low volatility")
    book.save()

    on_disk = json.loads(book.path.read_text(encoding="utf-8"))
    assert on_disk["picks"][0]["symbol"] == "AAA.US"
    assert PickBook(book.path).get(AAA) == Pick(
        AAA, "2026-12-28", source="ai", note="uptrend, low volatility"
    )


def test_an_unreadable_file_stops_everything_and_says_why(tmp_path: Path):
    path = tmp_path / "picks.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(SystemExit, match="list of stocks you picked"):
        PickBook(path)


# -- the strategy --------------------------------------------------------------------


def frame(closes: list[float], *, end: date) -> pd.DataFrame:
    """Daily bars ending on ``end``, one per calendar day, closing where told."""
    close = np.array(closes, dtype=float)
    open_ = np.concatenate([close[:1], close[:-1]])
    index = pd.DatetimeIndex(
        [
            datetime(end.year, end.month, end.day, tzinfo=UTC) - timedelta(days=len(closes) - 1 - k)
            for k in range(len(closes))
        ],
        tz="UTC",
        name=TIMESTAMP_INDEX,
    )
    values = {
        "open": open_,
        "high": np.maximum(open_, close) * 1.001,
        "low": np.minimum(open_, close) * 0.999,
        "close": close,
        "volume": np.full(len(closes), 1_000_000.0),
    }
    return pd.DataFrame({column: values[column] for column in OHLCV_COLUMNS}, index=index)


def flat(price: float, bars: int = 30) -> list[float]:
    return [price] * bars


def test_candidates_are_the_picks_and_only_the_picks():
    panel = Panel.from_bars(
        {
            AAA: frame(flat(50), end=TODAY),
            BBB: frame(flat(20), end=TODAY),
            CCC: frame(flat(9), end=TODAY),
        },
        min_participation=0.0,
    )
    strategy = UserPicks(picks=(CCC, AAA))
    strategy.prepare(panel, None)

    assert strategy.ranked_candidates(panel.n_bars - 1) == [CCC, AAA]


def test_a_pick_with_no_price_tonight_is_not_a_candidate():
    late = frame(flat(20, 5), end=TODAY)  # listed five days ago
    panel = Panel.from_bars({AAA: frame(flat(50), end=TODAY), BBB: late}, min_participation=0.0)
    strategy = UserPicks(picks=(BBB, AAA))
    strategy.prepare(panel, None)

    assert strategy.ranked_candidates(0) == [AAA], "before BBB existed"
    assert strategy.ranked_candidates(panel.n_bars - 1) == [BBB, AAA]


def test_the_first_stop_is_a_fifth_below_the_fill_and_a_pick_gets_a_tenth_of_the_account():
    panel = Panel.from_bars({AAA: frame(flat(50), end=TODAY)}, min_participation=0.0)
    strategy = UserPicks(picks=(AAA,))
    strategy.prepare(panel, None)
    planner = SystemPlanner(strategy, rules_for(strategy, lot_size=1e-9), StopPolicy.EVALUATED)

    plan = planner.plan(panel, panel.n_bars - 1, {}, equity=10_000.0, cash=10_000.0)

    (entry,) = plan.entries
    assert entry.stop == pytest.approx(40.0)
    assert entry.units * entry.reference_price == pytest.approx(1_000.0), (
        "2% at risk over a 20% stop"
    )


def test_a_removal_is_an_exit_like_any_other_and_is_not_bought_back():
    panel = Panel.from_bars(
        {AAA: frame(flat(50), end=TODAY), BBB: frame(flat(20), end=TODAY)}, min_participation=0.0
    )
    strategy = UserPicks(picks=(BBB,))  # AAA was taken off the list
    strategy.prepare(panel, None)
    planner = SystemPlanner(strategy, rules_for(strategy, lot_size=1e-9), StopPolicy.EVALUATED)
    held = {
        AAA: PositionState(
            symbol=AAA, units=20.0, entry_price=50.0, entry_bar=3, stop=40.0, high_water=50.0
        )
    }

    plan = planner.plan(
        panel, panel.n_bars - 1, held, equity=10_000.0, cash=9_000.0, also_exit=[AAA, CCC]
    )

    assert [(e.symbol, e.reason) for e in plan.exits] == [(AAA, "removed")], "CCC is not held"
    assert plan.targets[AAA] == Decimal(0)
    assert [e.symbol for e in plan.entries] == [BBB]


def test_without_a_removal_the_planner_is_exactly_what_it_was():
    """The trend systems and every backtest call it without the new argument."""
    panel = Panel.from_bars({AAA: frame(flat(50), end=TODAY)}, min_participation=0.0)
    strategy = UserPicks(picks=())
    strategy.prepare(panel, None)
    planner = SystemPlanner(strategy, rules_for(strategy, lot_size=1e-9), StopPolicy.EVALUATED)
    held = {
        AAA: PositionState(
            symbol=AAA, units=20.0, entry_price=50.0, entry_bar=3, stop=40.0, high_water=50.0
        )
    }

    plan = planner.plan(panel, panel.n_bars - 1, held, equity=10_000.0, cash=9_000.0)

    assert plan.exits == []
    assert plan.targets == {AAA: Decimal("20.0")}


# -- whole nights on the simulator ---------------------------------------------------


class Week:
    """A QuantX folder in ``tmp_path``, a bar store, and nights that can be run."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state = tmp_path / "state"
        monkeypatch.setitem(settings.__dict__, "data_dir", tmp_path / "data")
        self.store = BarStore(settings.parquet_dir)
        self.today = datetime.now(UTC).date()
        self.closes: dict[Symbol, list[float]] = {}
        self.night = 0

    def list_stock(self, symbol: Symbol, price: float) -> None:
        self.closes[symbol] = flat(price)

    def picks(self) -> PickBook:
        return PickBook(self.state / "picks.json")

    def pick(self, *symbols: Symbol) -> None:
        book = self.picks()
        for symbol in symbols:
            book.add(symbol, today=self.today)
        book.save()

    def run(self, **closes: float) -> int:
        """One more session — each stock closes where told, or unchanged — then a cycle."""
        self.night += 1
        end = self.today + timedelta(days=self.night - 1)
        for symbol, history in self.closes.items():
            history.append(closes.get(str(symbol).removesuffix(".US"), history[-1]))
            self.store.write("eodhd", symbol, Timeframe.D1, frame(history, end=end))
        return run_cycle.main(
            [
                "--state-dir",
                str(self.state),
                "--strategy",
                "picks",
                "--cycle-id",
                f"night{self.night}",
                "--no-metrics",
            ]
        )

    def held(self) -> dict[str, Decimal]:
        broker = PaperBroker(state_path=self.state / "paper" / "broker.json")
        return {str(s): p.quantity for s, p in broker.get_positions().items()}


@pytest.fixture
def week(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Week:
    made = Week(tmp_path, monkeypatch)
    made.list_stock(Symbol("SPY.US"), 500.0)
    made.list_stock(AAA, 50.0)
    made.list_stock(BBB, 20.0)
    return made


def test_a_pick_is_bought_once_and_then_held(week: Week):
    week.pick(AAA)

    assert week.run() == 0
    first = week.held()
    assert week.run() == 0

    assert set(first) == {"AAA.US"}
    assert float(first["AAA.US"]) * 50.0 == pytest.approx(1_000.0, rel=0.01), "a tenth of 10,000"
    assert week.held() == first, "the second night adds nothing"


def test_nothing_is_ever_bought_that_was_not_picked(week: Week):
    week.pick(AAA)

    for _ in range(4):
        assert week.run(BBB=40.0) == 0  # BBB doubles, in plain sight of the system

    assert set(week.held()) == {"AAA.US"}


def test_a_stop_sells_the_pick_and_it_is_not_bought_back(week: Week):
    week.pick(AAA, BBB)
    week.run()
    week.run()  # the entry bar: a stop cannot fire on the day of the fill

    assert week.run(AAA=35.0) == 0  # 30% below the entry, through the 20% stop

    assert set(week.held()) == {"BBB.US"}
    retired = week.picks().get(AAA)
    assert retired is not None
    assert (retired.status, retired.closed_reason) == ("closed", "stop")

    for _ in range(3):
        week.run(AAA=60.0)  # it recovers, and then some
    assert set(week.held()) == {"BBB.US"}, "a stopped pick stays out until a person picks it again"


def test_picking_it_again_buys_it_again(week: Week):
    week.pick(AAA)
    week.run()
    week.run()
    week.run(AAA=35.0)
    assert week.held() == {}

    week.pick(AAA)
    week.run(AAA=36.0)

    assert set(week.held()) == {"AAA.US"}


def test_removing_a_pick_sells_it_at_the_next_cycle(week: Week):
    week.pick(AAA, BBB)
    week.run()
    book = week.picks()
    book.remove(AAA, today=week.today)
    book.save()

    assert week.run() == 0

    assert set(week.held()) == {"BBB.US"}
    gone = week.picks().get(AAA)
    assert gone is not None
    assert (gone.status, gone.closed_reason) == ("closed", "removed")


def test_a_pick_dropped_with_its_position_kept_stays_under_its_stop(week: Week):
    week.pick(AAA)
    week.run()
    book = week.picks()
    book.remove(AAA, today=week.today, keep_position=True)
    book.save()

    week.run()
    assert set(week.held()) == {"AAA.US"}, "kept"

    week.run(AAA=35.0)
    assert week.held() == {}, "and still stopped out when the stop is hit"


def test_a_dry_run_decides_and_changes_nothing(week: Week):
    week.pick(AAA)
    week.night += 1
    for symbol, history in week.closes.items():
        week.store.write("eodhd", symbol, Timeframe.D1, frame(history, end=week.today))
    before = (week.state / "picks.json").read_text(encoding="utf-8")

    code = run_cycle.main(["--state-dir", str(week.state), "--strategy", "picks", "--dry-run"])

    assert code == 0
    assert week.held() == {}
    assert (week.state / "picks.json").read_text(encoding="utf-8") == before


def test_with_no_picks_and_nothing_held_a_cycle_is_a_quiet_night(week: Week):
    assert week.run() == 0
    assert week.held() == {}


def test_more_picks_than_slots_fills_ten_and_keeps_the_rest_waiting(week: Week):
    extra = [Symbol(f"P{chr(65 + k)}.US") for k in range(12)]
    for symbol in extra:
        week.list_stock(symbol, 10.0)
    week.pick(*extra)

    assert week.run() == 0

    assert set(week.held()) == {str(s) for s in extra[:10]}, "first picked, first bought"


def test_the_kill_switch_retires_every_pick(week: Week):
    """Or re-arming would buy the whole list back at the bottom of the drawdown."""
    week.pick(AAA, BBB)
    week.run()
    assert set(week.held()) == {"AAA.US", "BBB.US"}

    OrderJournal(week.state / "orders.sqlite").record_halt("night1", "drawdown 31% from peak")
    week.run()

    assert week.held() == {}, "the halt flattens the book"
    assert week.picks().active() == ()
    assert {p.closed_reason for p in week.picks()} == {"kill switch"}


def test_the_simulator_fills_the_trend_system_too(week: Week):
    """``--venue paper`` with a strategy used to raise on its first order."""
    broker = PaperBroker(state_path=week.state / "paper" / "broker.json")
    panel = Panel.from_bars(
        {s: frame(h, end=week.today) for s, h in week.closes.items()}, min_participation=0.0
    )

    run_cycle._mark_simulator(broker, panel)  # pyright: ignore[reportPrivateUsage]

    reopened = PaperBroker(state_path=week.state / "paper" / "broker.json")
    reopened.set_price(Symbol("ZZZ.US"), Decimal(1))  # would raise if prices had not loaded
    assert reopened._price_of(AAA) == Decimal("50.0")  # pyright: ignore[reportPrivateUsage]
