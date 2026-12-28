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
from bisect import bisect_right
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

import numpy as np
import pandas as pd

__all__ = [
    "PALETTE",
    "Plot",
    "bar_chart",
    "histogram",
    "line_chart",
    "metric_diff",
    "stacked_bar",
]

#: Enough distinct hues for the comparisons this page supports, and no more.
#:
#: Validated against :data:`SURFACE` rather than chosen: lightness band, chroma
#: floor, worst adjacent pair ΔE 8.5 under colour-vision deficiency and 20.7 in
#: normal vision, all five clearing 3:1 contrast. The first three are the same
#: slots the SvelteKit app uses, so a series keeps its colour across both UIs.
#: Assigned in this order and never cycled.
PALETTE = ("#3987e5", "#d95926", "#199e70", "#d28e05", "#e24d8b")

#: The card colour the charts sit on. Gaps and rings are drawn *in this colour*
#: rather than as strokes, so touching marks are separated by surface rather
#: than by extra ink.
SURFACE = "#12141a"

GRID = "#262a35"
INK = "#eceef2"
INK_MUTED = "#8e97a6"

#: Diverging poles, for the charts whose subject is a **sign**: a return above
#: or below zero, a fill better or worse than planned.
#:
#: Blue and red rather than the page's own green and red, and that is measured
#: rather than chosen. Measured on the card surface, the page's green versus
#: its red separates by ΔE 5.2 under deuteranopia — below the 8 the method
#: requires, so roughly one man in twelve would read the two halves of a
#: distribution as one colour. Blue versus red measures 19.2 on the same test.
#:
#: Green and red survive in the *tables*, where a signed number sits beside the
#: colour and carries the meaning on its own.
POLE_LOW = "#e66767"
POLE_HIGH = "#3987e5"

#: One hue for bars over nominal categories. Colouring each bar by its own
#: height would spend the only free channel restating the length.
SERIES_1 = "#3987e5"

#: Reserved for state, never for a series. Paired with a label everywhere it is
#: used, so the colour is never the only thing saying "this one is close".
STATUS_CRITICAL = "#d03b3b"

_MARGIN_LEFT = 56
_MARGIN_RIGHT = 12
_MARGIN_TOP = 12
_MARGIN_BOTTOM = 24
_GRID_LINES = 4

#: Marks stay thin: the data is the only thing allowed to be loud.
_MAX_BAR = 24
_GAP = 2
_RADIUS = 4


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
            f'y2="{y:.1f}" stroke="{GRID}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{_MARGIN_LEFT - 8}" y="{y + 4:.1f}" fill="{INK_MUTED}" '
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
            f'<text x="{x}" y="{height - 6}" fill="{INK_MUTED}" font-size="11" '
            f'text-anchor="{anchor}">{pd.Timestamp(stamp):%Y-%m-%d}</text>'
        )

    parts.append("</svg>")
    return Plot(svg="".join(parts), legend=tuple(legend))


def _escape(text: str) -> str:
    """SVG is XML. A symbol or a venue message can carry ``&`` or ``<``."""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


#: Advance width of one character at ``font-size="11"`` in the page's monospace
#: stack. Monospace is what makes measuring a label a multiplication rather than
#: a font-metrics problem, which is the reason the labels can be placed exactly
#: rather than given a guessed gutter.
_CHAR_WIDTH = 6.7


def _text_width(text: str) -> float:
    return len(text) * _CHAR_WIDTH


def _top_rounded(x: float, y: float, w: float, h: float, r: float) -> str:
    """A column with a rounded cap and a square foot on the baseline.

    Rounding both ends would detach the mark from the axis it is measured
    against; the data-end is the end that gets the radius.
    """
    radius = max(0.0, min(r, w / 2, h))
    return (
        f"M{x:.1f},{y + h:.1f} V{y + radius:.1f} "
        f"Q{x:.1f},{y:.1f} {x + radius:.1f},{y:.1f} "
        f"H{x + w - radius:.1f} Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + radius:.1f} "
        f"V{y + h:.1f} Z"
    )


def _right_rounded(x: float, y: float, w: float, h: float, r: float) -> str:
    """The horizontal twin of :func:`_top_rounded`."""
    radius = max(0.0, min(r, h / 2, w))
    return (
        f"M{x:.1f},{y:.1f} H{x + w - radius:.1f} "
        f"Q{x + w:.1f},{y:.1f} {x + w:.1f},{y + radius:.1f} "
        f"V{y + h - radius:.1f} Q{x + w:.1f},{y + h:.1f} {x + w - radius:.1f},{y + h:.1f} "
        f"H{x:.1f} Z"
    )


def histogram(
    values: Sequence[float],
    *,
    bins: int = 12,
    width: int = 880,
    height: int = 240,
    fmt: str = "{:.1%}",
    low_is: str = "",
    high_is: str = "",
) -> Plot:
    """Distribution of a signed quantity, coloured by which side of zero it falls.

    The form is a column chart of counts, not a line: a distribution over bins
    is magnitude per class, and joining the tops of bins draws a shape the data
    does not have.

    Colour is diverging because the *sign* is the subject — a losing trade and a
    winning one are not two categories, they are two directions from a baseline
    the reader already has in mind. Bins are placed so a boundary lands exactly
    on zero whenever the data spans it; a bin straddling zero would put wins and
    losses in the same bar and colour it by whichever side happened to hold the
    midpoint.
    """
    usable = [float(v) for v in values if v is not None and math.isfinite(float(v))]
    if len(usable) < 2:
        return Plot(svg="", legend=())

    low, high = min(usable), max(usable)
    if high - low < 1e-12:
        low, high = low - 0.5, high + 0.5

    edges = _edges_around_zero(low, high, bins)
    counts = [0] * (len(edges) - 1)
    for value in usable:
        # ``bisect_right - 1`` puts a value exactly on an edge into the bin
        # above it, so the zero boundary belongs to the winners.
        index = min(max(bisect_right(edges, value) - 1, 0), len(counts) - 1)
        counts[index] += 1

    tallest = max(counts)
    plot_width = width - _MARGIN_LEFT - _MARGIN_RIGHT
    plot_height = height - _MARGIN_TOP - _MARGIN_BOTTOM
    slot = plot_width / len(counts)
    bar_width = min(_MAX_BAR, max(1.0, slot - _GAP))

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        'xmlns="http://www.w3.org/2000/svg" role="img">'
    ]
    parts += _y_grid(tallest, width, plot_height, tick=lambda v: f"{v:,.0f}")

    for index, count in enumerate(counts):
        left, right = edges[index], edges[index + 1]
        centre = _MARGIN_LEFT + (index + 0.5) * slot
        colour = POLE_LOW if right <= 0 else POLE_HIGH
        label = f"{fmt.format(left)} to {fmt.format(right)}: {count}"
        if count == 0:
            # Still hoverable, so an empty bin reads as "none here" rather than
            # as a gap in the chart.
            parts.append(
                f'<rect x="{centre - bar_width / 2:.1f}" y="{_MARGIN_TOP + plot_height - 1:.1f}" '
                f'width="{bar_width:.1f}" height="1" fill="{GRID}">'
                f"<title>{_escape(label)}</title></rect>"
            )
            continue
        bar_height = count / tallest * plot_height
        top = _MARGIN_TOP + plot_height - bar_height
        parts.append(
            f'<path d="{_top_rounded(centre - bar_width / 2, top, bar_width, bar_height, _RADIUS)}"'
            f' fill="{colour}"><title>{_escape(label)}</title></path>'
        )

    zero_x = _zero_x(edges, plot_width)
    if zero_x is not None:
        parts.append(
            f'<line x1="{_MARGIN_LEFT + zero_x:.1f}" y1="{_MARGIN_TOP}" '
            f'x2="{_MARGIN_LEFT + zero_x:.1f}" y2="{_MARGIN_TOP + plot_height}" '
            f'stroke="{INK_MUTED}" stroke-width="1"/>'
        )

    for text, anchor, x in (
        (fmt.format(edges[0]), "start", _MARGIN_LEFT),
        (fmt.format(edges[-1]), "end", width - _MARGIN_RIGHT),
    ):
        parts.append(
            f'<text x="{x}" y="{height - 6}" fill="{INK_MUTED}" font-size="11" '
            f'text-anchor="{anchor}">{_escape(text)}</text>'
        )

    parts.append("</svg>")
    legend: tuple[tuple[str, str], ...] = ()
    if low_is and high_is:
        legend = ((low_is, POLE_LOW), (high_is, POLE_HIGH))
    return Plot(svg="".join(parts), legend=legend)


def _edges_around_zero(low: float, high: float, bins: int) -> list[float]:
    """Bin edges, with one landing on zero when the range spans it."""
    if low >= 0 or high <= 0:
        step = (high - low) / bins
        return [low + i * step for i in range(bins + 1)]

    # Split the budget between the arms in proportion to their width, so both
    # sides keep resolution and the boundary is exact.
    span = high - low
    left_bins = max(1, round(bins * (-low) / span))
    right_bins = max(1, bins - left_bins)
    left_step, right_step = -low / left_bins, high / right_bins
    edges = [low + i * left_step for i in range(left_bins)]
    edges.append(0.0)
    edges += [(i + 1) * right_step for i in range(right_bins)]
    return edges


def _zero_x(edges: Sequence[float], plot_width: float) -> float | None:
    """Where the zero boundary sits, in plot pixels."""
    for index, edge in enumerate(edges):
        if abs(edge) < 1e-12:
            return index / (len(edges) - 1) * plot_width
    return None


def _y_grid(
    top_value: float, width: int, plot_height: float, *, tick: Callable[[float], str]
) -> list[str]:
    """Hairline horizontal grid with labelled ticks. Solid, never dashed."""
    parts: list[str] = []
    for i in range(_GRID_LINES + 1):
        fraction = i / _GRID_LINES
        y = _MARGIN_TOP + (1.0 - fraction) * plot_height
        parts.append(
            f'<line x1="{_MARGIN_LEFT}" y1="{y:.1f}" x2="{width - _MARGIN_RIGHT}" '
            f'y2="{y:.1f}" stroke="{GRID}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{_MARGIN_LEFT - 8}" y="{y + 4:.1f}" fill="{INK_MUTED}" '
            f'font-size="11" text-anchor="end">{tick(fraction * top_value)}</text>'
        )
    return parts


def bar_chart(
    rows: Sequence[tuple[str, float]],
    *,
    width: int = 880,
    fmt: str = "{:.1%}",
    threshold: float | None = None,
    threshold_label: str = "",
    row_height: int = 26,
) -> Plot:
    """Horizontal bars over nominal categories, sorted by the caller.

    Horizontal because the categories are symbols — names that read left to
    right and would otherwise be rotated. One hue for every bar: these are
    nominal, so a value-ramp would encode the length twice and spend the only
    free channel doing it.

    ``threshold`` marks a line that matters (a stop about to be hit, a cost
    limit). Bars past it take the reserved critical colour **and** are labelled,
    because a status must never be carried by hue alone.
    """
    usable = [(str(name), float(value)) for name, value in rows if math.isfinite(float(value))]
    if not usable:
        return Plot(svg="", legend=())

    # Measure the gutters rather than assuming them. A fixed 64px for the value
    # column is fine until a six-figure position value renders, at which point
    # the label runs off the right edge — caught by the geometry check with
    # ``1,234,567.89``, which overflowed by 11px.
    label_width = _text_width(max((name for name, _ in usable), key=len)) + 14
    value_width = _text_width(max((fmt.format(v) for _, v in usable), key=len)) + 12
    plot_width = width - label_width - value_width - _MARGIN_RIGHT
    height = _MARGIN_TOP + len(usable) * row_height + _MARGIN_BOTTOM
    widest = max(*(v for _, v in usable), threshold or 0.0)
    if widest <= 0:
        widest = 1.0

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        'xmlns="http://www.w3.org/2000/svg" role="img">'
    ]

    bar_height = min(_MAX_BAR, row_height - _GAP * 2)
    breached = False
    for index, (name, value) in enumerate(usable):
        top = _MARGIN_TOP + index * row_height + (row_height - bar_height) / 2
        length = max(1.0, value / widest * plot_width)
        at_risk = threshold is not None and value <= threshold
        breached |= at_risk
        colour = STATUS_CRITICAL if at_risk else SERIES_1
        parts.append(
            f'<text x="{label_width - 10}" y="{top + bar_height / 2 + 4:.1f}" '
            f'fill="{INK_MUTED}" font-size="11" text-anchor="end">{_escape(name)}</text>'
        )
        parts.append(
            f'<path d="{_right_rounded(label_width, top, length, bar_height, _RADIUS)}" '
            f'fill="{colour}"><title>{_escape(f"{name}: {fmt.format(value)}")}</title></path>'
        )
        # The value rides the bar's end rather than sitting inside it: at this
        # scale a short bar cannot hold text without clipping it.
        parts.append(
            f'<text x="{label_width + length + 8:.1f}" y="{top + bar_height / 2 + 4:.1f}" '
            f'fill="{INK}" font-size="11">{_escape(fmt.format(value))}</text>'
        )

    if threshold is not None:
        x = label_width + threshold / widest * plot_width
        parts.append(
            f'<line x1="{x:.1f}" y1="{_MARGIN_TOP - 4}" x2="{x:.1f}" '
            f'y2="{height - _MARGIN_BOTTOM + 4}" stroke="{STATUS_CRITICAL}" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.1f}" y="{height - 6}" fill="{INK_MUTED}" font-size="11" '
            f'text-anchor="middle">{_escape(threshold_label or fmt.format(threshold))}</text>'
        )

    parts.append("</svg>")
    legend = ((f"at or below {threshold_label}", STATUS_CRITICAL),) if breached else ()
    return Plot(svg="".join(parts), legend=legend)


def stacked_bar(
    segments: Sequence[tuple[str, float]],
    *,
    width: int = 880,
    height: int = 40,
    fmt: str = "{:,.2f}",
) -> Plot:
    """One horizontal bar split into parts of a whole.

    **Not a pie**, and the reason is in the data rather than in taste: this book
    holds ten positions sized to roughly the same amount, and slices of nearly
    equal angle are the case a pie reads worst. A single stacked bar puts every
    part on one common baseline, which is the comparison the reader is actually
    making.

    Segments are separated by a 2px gap **in the surface colour** rather than by
    a stroke, so nothing but data carries ink.
    """
    usable = [(str(name), float(value)) for name, value in segments if float(value) > 0]
    total = sum(value for _, value in usable)
    if not usable or total <= 0:
        return Plot(svg="", legend=())

    # Past the slots this palette validates for, the tail folds into one
    # neutral segment. Generating a further hue is the thing that must not
    # happen: an invented colour is indistinguishable from an existing one
    # under colour-vision deficiency, and a part-to-whole stops being readable
    # at a glance well before the hues run out anyway.
    if len(usable) > len(_SEGMENT_COLOURS):
        usable.sort(key=lambda row: row[1], reverse=True)
        head = usable[: len(_SEGMENT_COLOURS) - 1]
        tail = usable[len(_SEGMENT_COLOURS) - 1 :]
        usable = [*head, (f"other ({len(tail)})", sum(value for _, value in tail))]

    parts = [
        f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" '
        'xmlns="http://www.w3.org/2000/svg" role="img">'
    ]
    # The legend lives in the caption below, not in the SVG, so the box is only
    # as tall as the bar plus a little air. Sizing it for a legend that is not
    # there left a band of dead space under every part-to-whole.
    inset = 8.0
    bar_height = min(_MAX_BAR, height - inset * 2)
    x = 0.0
    legend: list[tuple[str, str]] = []
    for index, (name, value) in enumerate(usable):
        span = value / total * width
        colour = _SEGMENT_COLOURS[index % len(_SEGMENT_COLOURS)]
        legend.append((f"{name} {value / total:.0%}", colour))
        drawn = max(0.0, span - _GAP)
        parts.append(
            f'<rect x="{x:.1f}" y="{inset}" width="{drawn:.1f}" height="{bar_height}" '
            f'rx="2" fill="{colour}">'
            f"<title>{_escape(f'{name}: {fmt.format(value)} ({value / total:.1%})')}</title>"
            "</rect>"
        )
        x += span

    parts.append("</svg>")
    return Plot(svg="".join(parts), legend=tuple(legend))


#: Two slots is all a part-to-whole on this page needs — invested against cash.
#: Both validated against ``SURFACE``; a third would be the point to stop and
#: re-run the checker rather than reach for another hue.
_SEGMENT_COLOURS = (SERIES_1, "#d95926", "#199e70")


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
