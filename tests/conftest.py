"""Shared fixtures.

Everything here is deterministic — no network, no clock dependence, seeded RNG.
Tests that need the network are marked ``network`` and deselected by default.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from quant.data import BarStore
from quant.types import OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol, Timeframe

SYMBOL = Symbol("BTC/USDT")
PROVIDER = "testvenue"


def make_bars(
    n: int = 200,
    *,
    start: datetime | None = None,
    timeframe: Timeframe = Timeframe.D1,
    seed: int = 0,
) -> pd.DataFrame:
    """A clean, gapless, internally consistent OHLCV frame."""
    start = start or datetime(2024, 1, 1, tzinfo=UTC)
    rng = np.random.default_rng(seed)

    close = 100.0 * np.cumprod(1.0 + rng.normal(0.0003, 0.01, n))
    spread = np.abs(rng.normal(0.0, 0.004, n)) * close

    open_ = np.empty(n)
    open_[0] = close[0]
    open_[1:] = close[:-1]

    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread

    idx = pd.DatetimeIndex(
        [start + i * timeframe.delta for i in range(n)], tz="UTC", name=TIMESTAMP_INDEX
    )
    values = {
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": np.abs(rng.normal(1000, 100, n)),
    }
    return pd.DataFrame({c: values[c] for c in OHLCV_COLUMNS}, index=idx)


@pytest.fixture
def bars() -> pd.DataFrame:
    return make_bars()


@pytest.fixture
def store(tmp_path):
    return BarStore(tmp_path / "parquet")


@pytest.fixture
def window() -> tuple[datetime, datetime]:
    since = datetime(2024, 1, 1, tzinfo=UTC)
    return since, since + timedelta(days=199)
