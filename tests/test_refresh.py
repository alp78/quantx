"""Keeping the store current.

The failure these guard against is silent. Nothing errors when the store stops
being refreshed — the cycle's freshness check simply refuses to trade, in a log
nobody reads, and the account does nothing for a week while everything looks
fine. The corporate-action case is worse: it does not stop anything, it feeds
the strategy a 50% overnight fall that never happened.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

import pandas as pd
import pytest

from quantx.data import BarStore
from quantx.data.refresh import refresh, sessions_to_fetch
from quantx.types import ADJ_FACTOR, OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol, Timeframe

TF = Timeframe.D1
BENCH = Symbol("SPY.US")
NOW = datetime(2026, 3, 12, 23, 0, tzinfo=UTC)


def frame(days: list[date], close: float = 100.0) -> pd.DataFrame:
    index = pd.DatetimeIndex(
        [datetime(d.year, d.month, d.day, tzinfo=UTC) for d in days], name=TIMESTAMP_INDEX
    )
    values = {c: [close] * len(days) for c in OHLCV_COLUMNS}
    values["volume"] = [1_000.0] * len(days)
    values[ADJ_FACTOR] = [1.0] * len(days)
    return pd.DataFrame(values, index=index)


class FakeProvider:
    """Stands in for EODHD's bulk endpoints."""

    name = "eodhd"

    def __init__(
        self,
        bars: dict[date, dict[Symbol, pd.DataFrame]] | None = None,
        actions: dict[date, set[Symbol]] | None = None,
        history: dict[Symbol, pd.DataFrame] | None = None,
    ) -> None:
        self._bars = bars or {}
        self._actions = actions or {}
        self._history = history or {}
        self.bulk_calls: list[date] = []
        self.history_calls: list[Symbol] = []

    def fetch_bulk_day(self, day: date, exchange: str = "US") -> dict[Symbol, pd.DataFrame]:
        self.bulk_calls.append(day)
        return self._bars.get(day, {})

    def fetch_corporate_actions(self, day: date, exchange: str = "US") -> set[Symbol]:
        return self._actions.get(day, set())

    def fetch_ohlcv(self, symbol, timeframe, since, until):
        self.history_calls.append(symbol)

        class Result:
            bars = self._history.get(symbol, pd.DataFrame())

        return Result()


@pytest.fixture
def store(tmp_path) -> BarStore:
    return BarStore(tmp_path)


# -- which sessions ---------------------------------------------------------


def test_sessions_run_from_the_last_stored_bar_to_today(store: BarStore):
    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 10)]))

    days = sessions_to_fetch(store, "eodhd", BENCH, now=NOW)
    assert days == [date(2026, 3, 11), date(2026, 3, 12)]


def test_an_up_to_date_store_asks_for_nothing(store: BarStore):
    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 12)]))
    assert sessions_to_fetch(store, "eodhd", BENCH, now=NOW) == []


def test_a_long_gap_is_capped_rather_than_walked(store: BarStore):
    """A store months behind is a restore, not a refresh.

    Without the cap a broken watermark turns one scheduled run into thousands
    of vendor calls.
    """
    store.write("eodhd", BENCH, TF, frame([date(2025, 1, 1)]))

    days = sessions_to_fetch(store, "eodhd", BENCH, now=NOW, max_days=10)
    assert len(days) == 10
    assert days[-1] == date(2026, 3, 12), "the cap must keep the *recent* end"


def test_refusing_to_refresh_a_store_with_no_history(store: BarStore):
    with pytest.raises(ValueError, match="not in the store"):
        sessions_to_fetch(store, "eodhd", BENCH, now=NOW)


# -- the refresh ------------------------------------------------------------


def test_new_bars_are_appended_for_symbols_in_the_universe(store: BarStore):
    held = Symbol("AAPL.US")
    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 11)]))
    store.write("eodhd", held, TF, frame([date(2026, 3, 11)], close=50.0))

    provider = FakeProvider(
        bars={
            date(2026, 3, 12): {
                BENCH: frame([date(2026, 3, 12)]),
                held: frame([date(2026, 3, 12)], close=51.0),
                Symbol("NOTOURS.US"): frame([date(2026, 3, 12)]),
            }
        }
    )

    result = refresh(provider, store, [held], benchmark=BENCH, now=NOW)  # type: ignore[arg-type]

    assert result.ok
    assert result.updated == {BENCH, held}, "a symbol outside the universe was stored"
    stored = store.read("eodhd", held, TF)
    assert len(stored) == 2
    assert stored["close"].iloc[-1] == 51.0


def test_a_closed_day_costs_a_call_and_changes_nothing(store: BarStore):
    """Weekends come back empty rather than being predicted locally.

    Answering "is the NYSE open" here would mean shipping a holiday calendar
    and keeping it correct forever; one wasted call is cheaper and cannot rot.
    """
    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 11)]))
    provider = FakeProvider(bars={})

    result = refresh(provider, store, [], benchmark=BENCH, now=NOW)  # type: ignore[arg-type]

    assert provider.bulk_calls == [date(2026, 3, 12)]
    assert result.sessions == []
    assert result.ok


def test_a_split_refetches_the_whole_history(store: BarStore):
    """The one that would trade on a price move that never happened.

    ``adjusted_close`` is derived backwards from the latest price, so a split
    rewrites every historical bar at the vendor while the copy on disk keeps
    the old basis. Appending one post-split bar to pre-split history puts a 2:1
    split into the series as a 50% overnight fall — and nothing about the file
    looks wrong.
    """
    split = Symbol("SPLIT.US")
    old = frame([date(2026, 3, 9), date(2026, 3, 10), date(2026, 3, 11)], close=200.0)
    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 11)]))
    store.write("eodhd", split, TF, old)

    # What the vendor now reports for the same days, on the new basis.
    readjusted = frame(
        [date(2026, 3, 9), date(2026, 3, 10), date(2026, 3, 11), date(2026, 3, 12)], close=100.0
    )
    provider = FakeProvider(
        bars={date(2026, 3, 12): {split: frame([date(2026, 3, 12)], close=100.0)}},
        actions={date(2026, 3, 12): {split}},
        history={split: readjusted},
    )

    result = refresh(provider, store, [split], benchmark=BENCH, now=NOW)  # type: ignore[arg-type]

    assert provider.history_calls == [split]
    assert result.readjusted == {split}

    stored = store.read("eodhd", split, TF)
    assert (stored["close"] == 100.0).all(), (
        "pre-split bars survived: the series still contains a 50% gap that never happened"
    )


def test_a_symbol_without_a_corporate_action_is_not_refetched(store: BarStore):
    """The refetch is per-symbol and must stay that way — the whole universe
    every night would be 21,570 calls, which is what bulk exists to avoid."""
    quiet = Symbol("QUIET.US")
    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 11)]))
    store.write("eodhd", quiet, TF, frame([date(2026, 3, 11)]))

    provider = FakeProvider(bars={date(2026, 3, 12): {quiet: frame([date(2026, 3, 12)])}})
    refresh(provider, store, [quiet], benchmark=BENCH, now=NOW)  # type: ignore[arg-type]

    assert provider.history_calls == []


def test_one_bad_symbol_does_not_stop_the_night(store: BarStore):
    good, bad = Symbol("GOOD.US"), Symbol("BAD.US")
    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 11)]))

    broken = frame([date(2026, 3, 12)])
    broken["close"] = [float("nan")]

    provider = FakeProvider(
        bars={
            date(2026, 3, 12): {
                good: frame([date(2026, 3, 12)]),
                bad: broken.drop(columns=["open"]),  # malformed on the way in
            }
        }
    )
    result = refresh(provider, store, [good, bad], benchmark=BENCH, now=NOW)  # type: ignore[arg-type]

    assert good in result.updated
    assert bad in result.failed
    assert not result.ok, "a failed symbol must not report a clean run"


def test_refreshing_twice_stores_the_same_bars(store: BarStore):
    """Idempotent, which is what makes Persistent=true safe on the timer."""
    held = Symbol("AAPL.US")
    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 11)]))
    store.write("eodhd", held, TF, frame([date(2026, 3, 11)]))
    provider = FakeProvider(bars={date(2026, 3, 12): {held: frame([date(2026, 3, 12)])}})

    refresh(provider, store, [held], benchmark=BENCH, now=NOW)  # type: ignore[arg-type]
    first = store.read("eodhd", held, TF)

    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 11)]))  # rewind the watermark
    refresh(provider, store, [held], benchmark=BENCH, now=NOW)  # type: ignore[arg-type]

    pd.testing.assert_frame_equal(first, store.read("eodhd", held, TF))


def test_the_benchmark_is_refreshed_even_when_the_universe_omits_it(store: BarStore):
    """The cycle refuses to run without it, and it is the refresh watermark —
    leaving it behind would freeze the watermark and stall every later run."""
    store.write("eodhd", BENCH, TF, frame([date(2026, 3, 11)]))
    provider = FakeProvider(bars={date(2026, 3, 12): {BENCH: frame([date(2026, 3, 12)])}})

    refresh(provider, store, [], benchmark=BENCH, now=NOW)  # type: ignore[arg-type]

    assert len(store.read("eodhd", BENCH, TF)) == 2
    assert sessions_to_fetch(store, "eodhd", BENCH, now=NOW) == [], (
        "the watermark did not advance, so every later run would refetch the same day"
    )
