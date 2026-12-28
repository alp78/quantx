"""Synthetic price series with known properties.

The point of synthetic data is that **you know the ground truth**, which you
never do with market data. That is what makes Tests A and B possible:

* :func:`random_walk_bars` contains no exploitable structure, by construction.
  Anything that profits on it after costs is a bug in the harness.
* :func:`mean_reverting_bars` contains a known, tunable edge. A harness that
  cannot find it cannot find a real one either.

Prices are built in log space with zero drift, so the expected log return of
buy-and-hold is exactly zero. Using ``price * (1 + r)`` instead would introduce
a ``-sigma^2/2`` drift and quietly bias the null.
"""

from __future__ import annotations

from datetime import UTC, datetime

import numpy as np
import pandas as pd
from numpy.typing import NDArray

from quantx.types import OHLCV_COLUMNS, TIMESTAMP_INDEX, Timeframe

__all__ = ["mean_reverting_bars", "ou_process", "random_walk_bars"]

Floats = NDArray[np.float64]


def _bars_from_log_price(
    log_price: Floats,
    rng: np.random.Generator,
    *,
    start: datetime,
    timeframe: Timeframe,
    intrabar_range: float,
) -> pd.DataFrame:
    """Wrap a close-price path in OHLCV bars that satisfy the quality checks."""
    n = len(log_price)
    close = np.exp(log_price)

    open_ = np.empty(n, dtype=np.float64)
    open_[0] = close[0]
    open_[1:] = close[:-1]

    # Half-spread beyond the bar body, so high/low always bracket open/close.
    spread = np.abs(rng.normal(0.0, intrabar_range, n)) * close
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    low = np.maximum(low, close * 0.01)  # never touch zero

    idx = pd.DatetimeIndex(
        [start + i * timeframe.delta for i in range(n)], tz="UTC", name=TIMESTAMP_INDEX
    )
    values: dict[str, Floats] = {
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": np.abs(rng.normal(1_000.0, 100.0, n)),
    }
    return pd.DataFrame({c: values[c] for c in OHLCV_COLUMNS}, index=idx)


def random_walk_bars(
    n: int = 1_000,
    *,
    seed: int = 0,
    volatility: float = 0.01,
    drift: float = 0.0,
    start_price: float = 100.0,
    start: datetime | None = None,
    timeframe: Timeframe = Timeframe.D1,
    intrabar_range: float = 0.003,
) -> pd.DataFrame:
    """A geometric random walk. **No exploitable structure.**

    ``drift`` defaults to zero so buy-and-hold has exactly zero expected log
    return. Leave it there for Test A — a non-zero drift makes "always long"
    profitable and the null test meaningless.
    """
    if n < 2:
        raise ValueError(f"n must be at least 2, got {n}")

    rng = np.random.default_rng(seed)
    steps: Floats = rng.normal(drift, volatility, n)
    log_price: Floats = np.log(start_price) + np.cumsum(steps)

    return _bars_from_log_price(
        log_price,
        rng,
        start=start or datetime(2020, 1, 1, tzinfo=UTC),
        timeframe=timeframe,
        intrabar_range=intrabar_range,
    )


def ou_process(n: int, *, half_life: float, amplitude: float, rng: np.random.Generator) -> Floats:
    """Ornstein-Uhlenbeck path: mean-reverting, zero long-run mean.

    ``half_life`` is in bars — the time for a deviation to decay by half.
    ``amplitude`` is the standard deviation of the stationary distribution.
    """
    if half_life <= 0:
        raise ValueError(f"half_life must be positive, got {half_life}")

    phi = float(np.exp(-np.log(2.0) / half_life))
    # Scale innovations so the stationary sd equals `amplitude`.
    innovation_sd = amplitude * np.sqrt(1.0 - phi**2)

    x = np.empty(n, dtype=np.float64)
    x[0] = rng.normal(0.0, amplitude)
    shocks = rng.normal(0.0, innovation_sd, n)
    for i in range(1, n):
        x[i] = phi * x[i - 1] + shocks[i]
    return x


def mean_reverting_bars(
    n: int = 1_000,
    *,
    seed: int = 0,
    half_life: float = 10.0,
    amplitude: float = 0.05,
    volatility: float = 0.005,
    start_price: float = 100.0,
    start: datetime | None = None,
    timeframe: Timeframe = Timeframe.D1,
    intrabar_range: float = 0.003,
) -> pd.DataFrame:
    """A random walk **plus a known mean-reverting component**.

    The OU component is the injected edge. Raise ``amplitude`` or lower
    ``volatility`` to make it easier to find; the defaults give an edge that is
    real but not trivial.
    """
    if n < 2:
        raise ValueError(f"n must be at least 2, got {n}")

    rng = np.random.default_rng(seed)
    walk: Floats = np.cumsum(rng.normal(0.0, volatility, n))
    reverting = ou_process(n, half_life=half_life, amplitude=amplitude, rng=rng)
    log_price: Floats = np.log(start_price) + walk + reverting

    return _bars_from_log_price(
        log_price,
        rng,
        start=start or datetime(2020, 1, 1, tzinfo=UTC),
        timeframe=timeframe,
        intrabar_range=intrabar_range,
    )
