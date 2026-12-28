"""Signal generators.

Standing rule 1: pure functions, no I/O, strictly typed. Each returns a target
weight per bar, **decided at that bar's close**. The engine shifts execution to
the next bar's open, so nothing here can trade on information it would not have
had.

Every calculation is backward-looking by construction — rolling windows over
past values only. That is the discipline that makes the null test pass.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from numpy.typing import NDArray

__all__ = ["always_long", "perfect_foresight", "sma_crossover", "zscore_reversion"]

Floats = NDArray[np.float64]


def _column(bars: pd.DataFrame, name: str) -> Floats:
    """Extract one column as a typed float array.

    pandas ships no type stubs, so every frame access is ``Unknown`` to the type
    checker. This module runs under pyright strict, so the untyped boundary is
    confined to this one function rather than leaking into every signal.
    """
    return np.asarray(bars[name].to_numpy(), dtype=np.float64)  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]


def _rolling_mean(values: Floats, window: int) -> Floats:
    """Trailing mean; NaN until the window is full."""
    n = len(values)
    out = np.full(n, np.nan, dtype=np.float64)
    if window < 1 or n < window:
        return out
    cumsum = np.cumsum(np.insert(values, 0, 0.0))
    out[window - 1 :] = (cumsum[window:] - cumsum[:-window]) / window
    return out


def _rolling_std(values: Floats, window: int) -> Floats:
    """Trailing population standard deviation; NaN until the window is full."""
    n = len(values)
    out = np.full(n, np.nan, dtype=np.float64)
    if window < 1 or n < window:
        return out
    mean = _rolling_mean(values, window)
    mean_sq = _rolling_mean(values * values, window)
    variance = np.maximum(mean_sq - mean * mean, 0.0)
    out[window - 1 :] = np.sqrt(variance[window - 1 :])
    return out


def sma_crossover(bars: pd.DataFrame, *, fast: int = 10, slow: int = 30) -> pd.Series:
    """Long when the fast mean is above the slow mean, flat otherwise.

    Deliberately ordinary. Used in the null test because it trades often enough
    to accumulate real costs while carrying no edge on a random walk.
    """
    if fast < 1 or slow < 1:
        raise ValueError(f"windows must be >= 1, got fast={fast}, slow={slow}")
    if fast >= slow:
        raise ValueError(f"fast ({fast}) must be shorter than slow ({slow})")

    close = _column(bars, "close")
    fast_ma = _rolling_mean(close, fast)
    slow_ma = _rolling_mean(close, slow)

    weight = np.where(np.isfinite(fast_ma) & np.isfinite(slow_ma) & (fast_ma > slow_ma), 1.0, 0.0)
    return pd.Series(weight, index=bars.index, name="target_weight")


def zscore_reversion(bars: pd.DataFrame, *, lookback: int = 20, entry_z: float = 1.0) -> pd.Series:
    """Fade deviations from a trailing mean.

    Long when price is ``entry_z`` standard deviations below the trailing mean,
    short when equally far above. This is the strategy Test B uses to recover a
    known injected mean-reverting component.
    """
    if lookback < 2:
        raise ValueError(f"lookback must be >= 2, got {lookback}")
    if entry_z <= 0:
        raise ValueError(f"entry_z must be positive, got {entry_z}")

    close = _column(bars, "close")
    mean = _rolling_mean(close, lookback)
    sd = _rolling_std(close, lookback)

    with np.errstate(divide="ignore", invalid="ignore"):
        z = np.where(sd > 0, (close - mean) / sd, 0.0)
    z = np.where(np.isfinite(z), z, 0.0)

    weight = np.zeros(len(close), dtype=np.float64)
    weight[z <= -entry_z] = 1.0
    weight[z >= entry_z] = -1.0
    return pd.Series(weight, index=bars.index, name="target_weight")


def always_long(bars: pd.DataFrame) -> pd.Series:
    """Buy and hold. The baseline every strategy has to beat."""
    return pd.Series(np.ones(len(bars), dtype=np.float64), index=bars.index, name="target_weight")


def perfect_foresight(bars: pd.DataFrame) -> pd.Series:
    """**A cheat, for testing only.** Uses the next bar's close.

    This exists to prove the null test has teeth. A test that cannot fail is
    worthless, so Test A also runs this: if look-ahead were possible, results
    would look like *this*, and the assertions must reject it.

    Never use in a real strategy.
    """
    close = _column(bars, "close")
    weight = np.zeros(len(close), dtype=np.float64)
    # At bar i, peek at the return from close[i] to close[i+1].
    weight[:-1] = np.sign(close[1:] - close[:-1])
    return pd.Series(weight, index=bars.index, name="target_weight")
