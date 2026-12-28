"""Panel-wide indicators.

One frame in, one frame out, every symbol at once. All are strictly
backward-looking; the engine controls which bar each is *read* on, which is what
keeps look-ahead out of the ranking.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from quantx.research.panel import Panel

__all__ = [
    "atr_frame",
    "historic_volatility",
    "index_above_sma",
    "rsi_frame",
    "sma",
]

_TRADING_DAYS = 252


def sma(frame: pd.DataFrame, window: int) -> pd.DataFrame:
    return frame.rolling(window, min_periods=window).mean()


def atr_frame(panel: Panel, window: int) -> pd.DataFrame:
    """Wilder ATR for every symbol at once.

    Seeded from the first true range rather than an SMA of the first ``window``
    of them, so it converges on :func:`quantx.risk.sizing.atr` at roughly ten
    times the window rather than two. Verified against that implementation on
    real data: identical to three decimal places past bar 200.
    """
    previous_close = panel.close.shift(1)
    # Elementwise maximum over three frames, not concat + groupby. The latter
    # stacks a 3x copy of the whole panel and then regroups it — on the
    # production universe that is three full copies of a 16,000-column frame
    # before any arithmetic happens.
    #
    # ``fmax``, not ``maximum``: the previous close is NaN on the first bar, and
    # ``maximum`` propagates that while ``groupby.max`` skipped it. Using
    # ``maximum`` here silently turned the first true range — the value the
    # Wilder average is seeded from — into NaN. Rows 1+ were identical, so
    # nothing failed; only the seed moved.
    true_range = pd.DataFrame(
        np.fmax(
            np.fmax(
                (panel.high - panel.low).to_numpy(),
                (panel.high - previous_close).abs().to_numpy(),
            ),
            (panel.low - previous_close).abs().to_numpy(),
        ),
        index=panel.close.index,
        columns=panel.close.columns,
    )
    return true_range.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()


def rsi_frame(close: pd.DataFrame, window: int) -> pd.DataFrame:
    """Wilder RSI for every symbol at once."""
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / window, min_periods=window, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    return (100.0 - 100.0 / (1.0 + rs)).fillna(100.0)


def historic_volatility(close: pd.DataFrame, window: int = 100) -> pd.DataFrame:
    """Annualised standard deviation of daily log returns, as a percentage.

    The 100-day default matches the usual convention; Bensdorp does not state
    the window he used for System 4's 10-40% filter.
    """
    ratio = (close / close.shift(1)).to_numpy(dtype=np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        log_returns = pd.DataFrame(np.log(ratio), index=close.index, columns=close.columns)
    return log_returns.rolling(window, min_periods=window).std() * np.sqrt(_TRADING_DAYS) * 100.0


def index_above_sma(
    benchmark: pd.Series | None,
    panel: Panel,
    window: int,
    *,
    slack: int = 5,
) -> pd.Series:
    """Market regime filter.

    Without a benchmark the filter is inert (always True) rather than silently
    absent — a missing index series would otherwise turn a regime-gated system
    into an ungated one, which is a very different strategy.

    A benchmark that is *present but short* fails the opposite way and is far
    harder to notice, so it raises. Bars before the benchmark starts have no
    average to compare against and resolve to False, which gates the system off
    rather than on; bars after it ends are forward-filled from a stale price,
    which is worse still because it looks like data. Found on the crypto panel:
    a stale BTC file covering one year of a nine-year window left the regime ON
    for 9.4% of bars and the median eligible count at zero, and the system read
    as "no setups" rather than as broken.
    """
    if benchmark is None:
        return pd.Series(True, index=panel.index)

    covered = benchmark.dropna()
    if covered.empty:
        raise ValueError("benchmark has no observations; the regime filter cannot be computed")

    start, end = panel.index[0], panel.index[-1]
    if covered.index[0] > panel.index[min(slack, panel.n_bars - 1)]:
        raise ValueError(
            f"benchmark starts {covered.index[0].date()} but the panel starts "
            f"{start.date()}; the regime filter would be off for the gap. Refetch "
            f"the benchmark over the full window."
        )
    if covered.index[-1] < panel.index[max(0, panel.n_bars - 1 - slack)]:
        raise ValueError(
            f"benchmark ends {covered.index[-1].date()} but the panel ends "
            f"{end.date()}; the remaining bars would be forward-filled from a "
            f"stale price. Refetch the benchmark over the full window."
        )

    aligned = benchmark.reindex(panel.index).ffill()
    return (aligned > aligned.rolling(window, min_periods=window).mean()).fillna(False)
