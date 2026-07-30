"""Equity curves, as inline SVG.

**Why not a charting library.** A JS chart would mean either a build toolchain
or a CDN fetch. The build toolchain is the thing the dashboard was explicitly
kept free of, and the CDN fetch would make the page depend on the network — on
a box whose systemd unit is ``IPAddressDeny=any`` — to render data that is
already on disk. Server-rendered SVG has no dependency, works offline, and is
testable: the path data is a string a test can assert on.

**Log scale by default.** A twenty-five year equity curve on a linear axis is a
flat line followed by a spike, and the flat part is where the drawdowns that
matter live. Log makes equal *proportional* moves equal distances, which is the
only way two systems with different starting equity can be compared by eye.

**Curves are normalised to 100.** Comparing a $100,000 backtest against a $200
one on the same axis otherwise says nothing except that one number is bigger.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np
import pandas as pd

__all__ = ["PALETTE", "Plot", "line_chart", "metric_diff"]

#: Enough distinct hues for the comparisons this page supports, and no more.
PALETTE = ("#7aa2d6", "#d8a24a", "#4fb477", "#d1626b", "#a882d5")

_MARGIN_LEFT = 56
_MARGIN_RIGHT = 12
_MARGIN_TOP = 12
_MARGIN_BOTTOM = 24
_GRID_LINES = 4


@dataclass(frozen=True, slots=True)
class Plot:
    """A rendered chart and the legend that explains it."""

    svg: str
    legend: tuple[tuple[str, str], ...]
    """``(label, colour)`` pairs, in the order the curves were given."""

    @property
    def empty(self) -> bool:
        return not self.legend


def _downsample(series: pd.Series, limit: int) -> pd.Series:
    """At most ``limit`` points, always keeping the first and the last.

    Taking every k-th point would drop the final bar whenever the length is not
    a multiple of k, which silently truncates the curve short of the result the
    metrics were computed from.
    """
    if len(series) <= limit:
        return series
    positions = np.unique(np.linspace(0, len(series) - 1, limit).astype(int))
    return series.iloc[positions]


def _finite(series: pd.Series, *, log: bool) -> pd.Series:
    """Drop points a log axis cannot represent.

    Equity should never be zero or negative, but a degenerate backtest can
    produce it, and one bad point would otherwise take the whole chart out.
    """
    values = pd.to_numeric(series, errors="coerce")
    usable = values.notna() & np.isfinite(values)
    if log:
        usable &= values > 0
    return values[usable]


def line_chart(
    curves: Mapping[str, pd.Series],
    *,
    width: int = 880,
    height: int = 300,
    log: bool = True,
    normalise: bool = True,
    max_points: int = 800,
) -> Plot:
    """Draw one or more equity curves on a shared axis."""
    prepared: list[tuple[str, pd.Series]] = []
    for label, raw in curves.items():
        series = _finite(_downsample(raw.sort_index(), max_points), log=log)
        if len(series) < 2:
            continue
        if normalise:
            first = float(series.iloc[0])
            if first == 0:
                continue
            series = series / first * 100.0
        prepared.append((label, series))

    if not prepared:
        return Plot(svg="", legend=())

    x_min = min(float(s.index[0].value) for _, s in prepared)
    x_max = max(float(s.index[-1].value) for _, s in prepared)
    lows = [float(s.min()) for _, s in prepared]
    highs = [float(s.max()) for _, s in prepared]
    y_min, y_max = min(lows), max(highs)

    to_axis = math.log10 if log else float
    y_low, y_high = to_axis(y_min), to_axis(y_max)
    if y_high - y_low < 1e-12:  # a flat curve still deserves a line
        y_low, y_high = y_low - 0.5, y_high + 0.5
    if x_max - x_min < 1e-12:
        x_max = x_min + 1.0

    plot_width = width - _MARGIN_LEFT - _MARGIN_RIGHT
    plot_height = height - _MARGIN_TOP - _MARGIN_BOTTOM

    def x_of(stamp: pd.Timestamp) -> float:
        return _MARGIN_LEFT + (float(stamp.value) - x_min) / (x_max - x_min) * plot_width

    def y_of(value: float) -> float:
        fraction = (to_axis(value) - y_low) / (y_high - y_low)
        return _MARGIN_TOP + (1.0 - fraction) * plot_height

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        'xmlns="http://www.w3.org/2000/svg" role="img">'
    ]

    for i in range(_GRID_LINES + 1):
        fraction = i / _GRID_LINES
        y = _MARGIN_TOP + (1.0 - fraction) * plot_height
        value = y_low + fraction * (y_high - y_low)
        shown = 10**value if log else value
        parts.append(
            f'<line x1="{_MARGIN_LEFT}" y1="{y:.1f}" x2="{width - _MARGIN_RIGHT}" '
            f'y2="{y:.1f}" stroke="#2b303a" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{_MARGIN_LEFT - 8}" y="{y + 4:.1f}" fill="#8b93a3" '
            f'font-size="11" text-anchor="end">{_tick(shown)}</text>'
        )

    legend: list[tuple[str, str]] = []
    for index, (label, series) in enumerate(prepared):
        colour = PALETTE[index % len(PALETTE)]
        legend.append((label, colour))
        points = " ".join(
            f"{x_of(stamp):.1f},{y_of(float(value)):.1f}"
            for stamp, value in series.items()
            if isinstance(stamp, pd.Timestamp)
        )
        parts.append(
            f'<polyline points="{points}" fill="none" stroke="{colour}" '
            'stroke-width="1.5" stroke-linejoin="round"/>'
        )

    for label, stamp in (("start", prepared[0][1].index[0]), ("end", prepared[0][1].index[-1])):
        anchor = "start" if label == "start" else "end"
        x = _MARGIN_LEFT if label == "start" else width - _MARGIN_RIGHT
        parts.append(
            f'<text x="{x}" y="{height - 6}" fill="#8b93a3" font-size="11" '
            f'text-anchor="{anchor}">{pd.Timestamp(stamp):%Y-%m-%d}</text>'
        )

    parts.append("</svg>")
    return Plot(svg="".join(parts), legend=tuple(legend))


def _tick(value: float) -> str:
    if value >= 1000:
        return f"{value:,.0f}"
    if value >= 10:
        return f"{value:.0f}"
    return f"{value:.2f}"


def metric_diff(
    left: Mapping[str, float], right: Mapping[str, float]
) -> list[tuple[str, float | None, float | None, float | None]]:
    """``(metric, left, right, right - left)`` over the union of both sets.

    A metric present in only one run yields ``None`` rather than being dropped:
    its absence is usually the interesting part, because it means the two runs
    are not the same kind of experiment.
    """
    rows: list[tuple[str, float | None, float | None, float | None]] = []
    for key in sorted(set(left) | set(right)):
        a = left.get(key)
        b = right.get(key)
        delta = b - a if a is not None and b is not None else None
        rows.append((key, a, b, delta))
    return rows
