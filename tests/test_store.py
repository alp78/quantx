"""Store tests.

``test_write_is_byte_identical`` is one half of the week 1-2 gate: re-running an
ingest must produce byte-identical output. If it does not, re-running an ingest
is not a safe operation and the whole pipeline becomes something you are afraid
to touch.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from quantx.data import BarStore
from quantx.data.store import STORED_COLUMNS
from quantx.types import TIMESTAMP_INDEX, Timeframe
from tests.conftest import PROVIDER, SYMBOL, make_bars

TF = Timeframe.D1


def test_round_trip_preserves_data(store, bars):
    store.write(PROVIDER, SYMBOL, TF, bars)
    out = store.read(PROVIDER, SYMBOL, TF)

    assert len(out) == len(bars)
    assert list(out.columns) == list(STORED_COLUMNS)
    assert out.index.name == TIMESTAMP_INDEX
    assert str(out.index.tz) == "UTC"
    pd.testing.assert_frame_equal(out, store.normalise(bars), check_freq=False)


# -- THE GATE ---------------------------------------------------------------


def test_write_is_byte_identical(store, bars):
    """Same input, written twice -> identical bytes. Week 1-2 gate."""
    store.write(PROVIDER, SYMBOL, TF, bars)
    first = store.checksum(PROVIDER, SYMBOL, TF)

    store.write(PROVIDER, SYMBOL, TF, bars)
    second = store.checksum(PROVIDER, SYMBOL, TF)

    assert first == second, "write is not deterministic; re-ingest is unsafe"


def test_upsert_is_idempotent(store, bars):
    """Upserting the same bars repeatedly converges. Week 1-2 gate."""
    store.upsert(PROVIDER, SYMBOL, TF, bars)
    first = store.checksum(PROVIDER, SYMBOL, TF)
    n_first = len(store.read(PROVIDER, SYMBOL, TF))

    for _ in range(3):
        store.upsert(PROVIDER, SYMBOL, TF, bars)

    assert store.checksum(PROVIDER, SYMBOL, TF) == first
    assert len(store.read(PROVIDER, SYMBOL, TF)) == n_first


def test_upsert_order_does_not_matter(tmp_path, bars):
    """Ingesting [early, late] and [late, early] must converge to the same file."""
    early, late = bars.iloc[:120], bars.iloc[80:]  # deliberately overlapping

    a = BarStore(tmp_path / "a")
    a.upsert(PROVIDER, SYMBOL, TF, early)
    a.upsert(PROVIDER, SYMBOL, TF, late)

    b = BarStore(tmp_path / "b")
    b.upsert(PROVIDER, SYMBOL, TF, late)
    b.upsert(PROVIDER, SYMBOL, TF, early)

    assert a.checksum(PROVIDER, SYMBOL, TF) == b.checksum(PROVIDER, SYMBOL, TF)


# ---------------------------------------------------------------------------


def test_upsert_extends_range(store, bars):
    store.upsert(PROVIDER, SYMBOL, TF, bars.iloc[:100])
    store.upsert(PROVIDER, SYMBOL, TF, bars.iloc[100:])
    assert len(store.read(PROVIDER, SYMBOL, TF)) == len(bars)


def test_upsert_newer_value_wins(store, bars):
    store.write(PROVIDER, SYMBOL, TF, bars)

    corrected = bars.iloc[:5].copy()
    corrected["close"] = 999.0
    store.upsert(PROVIDER, SYMBOL, TF, corrected)

    out = store.read(PROVIDER, SYMBOL, TF)
    assert (out["close"].iloc[:5] == 999.0).all()
    assert len(out) == len(bars), "correction must not duplicate rows"


def test_read_missing_returns_empty_frame(store):
    out = store.read(PROVIDER, SYMBOL, TF)
    assert out.empty
    assert list(out.columns) == list(STORED_COLUMNS)
    assert str(out.index.tz) == "UTC"


def test_read_window(store, bars):
    store.write(PROVIDER, SYMBOL, TF, bars)
    since = datetime(2024, 2, 1, tzinfo=UTC)
    until = since + timedelta(days=9)

    out = store.read(PROVIDER, SYMBOL, TF, since=since, until=until)
    assert len(out) == 10
    assert out.index[0] >= since
    assert out.index[-1] <= until


def test_normalise_localises_naive_index():
    naive = make_bars(10)
    naive.index = pd.DatetimeIndex(naive.index).tz_localize(None)

    out = BarStore.normalise(naive)
    assert str(pd.DatetimeIndex(out.index).tz) == "UTC"


def test_normalise_sorts_and_dedupes():
    bars = make_bars(10)
    scrambled = pd.concat([bars.iloc[5:], bars.iloc[:6]])  # unsorted + overlap

    out = BarStore.normalise(scrambled)
    assert out.index.is_monotonic_increasing
    assert not out.index.duplicated().any()
    assert len(out) == 10


def test_normalise_rejects_missing_columns():
    with pytest.raises(ValueError, match="missing required columns"):
        BarStore.normalise(make_bars(5).drop(columns="volume"))


def test_symbol_with_slash_is_path_safe(store, bars):
    store.write(PROVIDER, SYMBOL, TF, bars)
    path = store.path_for(PROVIDER, SYMBOL, TF)
    assert path.exists()
    assert "/" not in path.parent.name
    assert path.parent.name == "BTC-USDT"


def test_a_crashed_write_leaves_the_previous_file_intact(tmp_path, monkeypatch):
    """Found by audit. A truncated parquet used to brick the whole store.

    `bulk._plan` reads every stored file to check coverage, so one corrupt
    footer raised ArrowInvalid out of the planning phase and *no* symbol got
    downloaded on any subsequent run.
    """
    store = BarStore(tmp_path)
    good = make_bars(50)
    store.upsert(PROVIDER, SYMBOL, Timeframe.D1, good)
    before = store.read(PROVIDER, SYMBOL, Timeframe.D1)

    def explode(*args, **kwargs):
        raise OSError("no space left on device")

    monkeypatch.setattr("quantx.data.store.pq.write_table", explode)
    with pytest.raises(OSError, match="no space"):
        store.upsert(PROVIDER, SYMBOL, Timeframe.D1, make_bars(80, seed=1))

    pd.testing.assert_frame_equal(store.read(PROVIDER, SYMBOL, Timeframe.D1), before)
    assert not list(tmp_path.rglob("*.tmp")), "temporary file left behind"
