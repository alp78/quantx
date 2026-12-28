"""Position sizing.

Pure functions, no I/O, strictly typed (standing rule 1).

The doctrine both credible sources agree on: size by **percent-risk against a
volatility-based stop**, then **cap by percent of equity**. Both, together.

The risk calculation alone assumes the stop holds. It does not survive a gap —
a stock that closes at 40 and opens at 22 fills your stop at 22, not at your
intended 38. The percent cap is what bounds that loss. Using only the risk
calculation is how a 2%-risk position becomes a 15% loss overnight.
"""

from __future__ import annotations

import numpy as np
from numpy.typing import NDArray

__all__ = ["atr", "position_size", "stop_from_atr", "true_range"]

Floats = NDArray[np.float64]


def true_range(high: Floats, low: Floats, close: Floats) -> Floats:
    """Wilder's true range.

    ``max(high-low, |high-prev_close|, |low-prev_close|)``. The first element
    falls back to ``high-low``, since there is no previous close.
    """
    if not (len(high) == len(low) == len(close)):
        raise ValueError("high, low and close must be the same length")
    if len(high) == 0:
        return np.empty(0, dtype=np.float64)

    prev_close = np.empty_like(close)
    prev_close[0] = close[0]
    prev_close[1:] = close[:-1]

    hl = high - low
    hc = np.abs(high - prev_close)
    lc = np.abs(low - prev_close)

    tr: Floats = np.maximum(hl, np.maximum(hc, lc))
    tr[0] = hl[0]
    return tr


def atr(high: Floats, low: Floats, close: Floats, period: int = 14) -> Floats:
    """Average true range, Wilder's smoothing.

    Returns an array the same length as the input, with ``NaN`` for the first
    ``period - 1`` bars where the average is not yet defined. Those NaNs are
    deliberate: a strategy that sizes off bar 3 of a 14-period ATR is using a
    number that does not exist yet, and it should fail loudly rather than size
    off a partial window.
    """
    if period < 1:
        raise ValueError(f"period must be >= 1, got {period}")

    tr = true_range(high, low, close)
    n = len(tr)
    out = np.full(n, np.nan, dtype=np.float64)
    if n < period:
        return out

    # Seed with a simple mean, then smooth: atr_t = (atr_{t-1}*(p-1) + tr_t)/p
    out[period - 1] = float(np.mean(tr[:period]))
    for i in range(period, n):
        out[i] = (out[i - 1] * (period - 1) + tr[i]) / period
    return out


def stop_from_atr(
    entry_price: float, atr_value: float, *, multiple: float = 2.0, is_long: bool = True
) -> float:
    """Stop placed ``multiple`` ATRs away from entry, on the losing side."""
    if entry_price <= 0:
        raise ValueError(f"entry_price must be positive, got {entry_price}")
    if atr_value <= 0:
        raise ValueError(f"atr_value must be positive, got {atr_value}")
    if multiple <= 0:
        raise ValueError(f"multiple must be positive, got {multiple}")

    offset = atr_value * multiple
    return entry_price - offset if is_long else entry_price + offset


def position_size(
    *,
    equity: float,
    entry_price: float,
    stop_price: float,
    risk_fraction: float = 0.02,
    max_position_fraction: float = 0.10,
) -> float:
    """Units to trade, sized by risk **and** capped by exposure.

    ``risk_fraction`` is the fraction of equity lost if the stop fills exactly.
    ``max_position_fraction`` caps the notional as a fraction of equity, which
    is the gap protection described in the module docstring.

    Returns units (fractional — the caller rounds to the venue's lot size).
    Returns ``0.0`` when equity is non-positive.
    """
    if entry_price <= 0:
        raise ValueError(f"entry_price must be positive, got {entry_price}")
    if stop_price <= 0:
        raise ValueError(f"stop_price must be positive, got {stop_price}")
    if entry_price == stop_price:
        raise ValueError("entry_price and stop_price must differ")
    if not 0 < risk_fraction <= 1:
        raise ValueError(f"risk_fraction must be in (0, 1], got {risk_fraction}")
    if not 0 < max_position_fraction <= 1:
        raise ValueError(f"max_position_fraction must be in (0, 1], got {max_position_fraction}")

    if equity <= 0:
        return 0.0

    risk_per_unit = abs(entry_price - stop_price)
    by_risk = (equity * risk_fraction) / risk_per_unit
    by_exposure = (equity * max_position_fraction) / entry_price

    return min(by_risk, by_exposure)
