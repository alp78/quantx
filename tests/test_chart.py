"""Equity curves rendered as SVG.

Charts are easy to get subtly wrong in ways that look fine: a dropped final
bar, a curve that silently disappears because one point was non-positive on a
log axis, two runs plotted on incomparable scales. These test the parts where
being wrong would mislead rather than merely look bad.
"""

from __future__ import annotations

import re
from xml.etree import ElementTree

import numpy as np
import pandas as pd
import pytest

from quantx.web.chart import (
    PALETTE,
    POLE_HIGH,
    POLE_LOW,
    STATUS_CRITICAL,
    _edges_around_zero,
    bar_chart,
    histogram,
    line_chart,
    metric_diff,
    stacked_bar,
)


def a_curve(n: int = 100, start: float = 100.0, growth: float = 0.001) -> pd.Series:
    index = pd.date_range("2020-01-01", periods=n, freq="D", tz="UTC")
    return pd.Series(start * np.cumprod(np.full(n, 1.0 + growth)), index=index)


def points_of(svg: str) -> list[tuple[float, float]]:
    body = svg.split('<polyline points="')[1].split('"', maxsplit=1)[0]
    return [(float(x), float(y)) for x, y in (pair.split(",") for pair in body.split())]


def axis_ticks(svg: str) -> list[float]:
    """The y-axis labels, as numbers. Date labels are anchored differently."""
    root = ElementTree.fromstring(svg)
    values: list[float] = []
    for node in root.iter():
        if node.tag.endswith("text") and node.get("text-anchor") == "end" and node.text:
            try:
                values.append(float(node.text.replace(",", "")))
            except ValueError:  # the end-anchored date label
                continue
    return values


# -- the misleading failures -------------------------------------------------


def test_downsampling_keeps_the_last_point():
    """Every k-th point drops the final bar unless the length divides evenly.

    The chart would then stop short of the result the metrics were computed
    from, and the gap grows with the length of the run.
    """
    curve = a_curve(5000)
    plot = line_chart({"s": curve}, max_points=200)
    drawn = points_of(plot.svg)

    assert len(drawn) <= 200
    # The rightmost drawn point is at the right edge of the plot area.
    assert drawn[-1][0] == pytest.approx(880 - 12, abs=0.5)


def test_a_flat_curve_still_draws():
    """Zero range would divide by zero and produce NaN coordinates."""
    flat = pd.Series(
        [100.0] * 10, index=pd.date_range("2020-01-01", periods=10, freq="D", tz="UTC")
    )
    plot = line_chart({"flat": flat})
    assert "NaN" not in plot.svg
    assert len(points_of(plot.svg)) == 10


def test_a_single_point_is_not_a_line():
    one = pd.Series([100.0], index=pd.date_range("2020-01-01", periods=1, tz="UTC"))
    assert line_chart({"one": one}).empty


def test_non_positive_values_are_dropped_not_fatal_on_a_log_axis():
    """A degenerate backtest can hit zero; one bad point must not kill the chart."""
    curve = a_curve(50)
    curve.iloc[10] = 0.0
    plot = line_chart({"s": curve}, log=True)

    assert not plot.empty
    assert len(points_of(plot.svg)) == 49


def test_curves_are_normalised_so_different_scales_compare():
    """A $100,000 backtest against a $200 one otherwise just says one is bigger."""
    big = a_curve(50, start=100_000.0)
    small = a_curve(50, start=200.0)
    plot = line_chart({"big": big, "small": small})

    first, second = plot.svg.split('<polyline points="')[1:3]
    a = [(float(x), float(y)) for x, y in (p.split(",") for p in first.split('"')[0].split())]
    b = [(float(x), float(y)) for x, y in (p.split(",") for p in second.split('"')[0].split())]
    # Same shape, same growth, so after normalising they lie on top of each other.
    assert a[0][1] == pytest.approx(b[0][1], abs=0.5)
    assert a[-1][1] == pytest.approx(b[-1][1], abs=0.5)


def test_normalisation_can_be_turned_off():
    """Without it the axis carries the real equity, not an index."""
    curve = a_curve(20, start=100_000.0)
    ticks = axis_ticks(line_chart({"s": curve}, normalise=False).svg)

    assert min(ticks) == pytest.approx(float(curve.min()), rel=0.01)
    assert max(ticks) == pytest.approx(float(curve.max()), rel=0.01)


def test_normalised_axes_run_from_100():
    ticks = axis_ticks(line_chart({"s": a_curve(20, start=100_000.0)}).svg)
    assert min(ticks) == pytest.approx(100.0, rel=0.01)


def test_curves_with_different_date_ranges_share_one_axis():
    early = a_curve(50)
    late = pd.Series(
        a_curve(50).to_numpy(),
        index=pd.date_range("2021-06-01", periods=50, freq="D", tz="UTC"),
    )
    plot = line_chart({"early": early, "late": late})

    first, second = plot.svg.split('<polyline points="')[1:3]
    a = [float(p.split(",")[0]) for p in first.split('"')[0].split()]
    b = [float(p.split(",")[0]) for p in second.split('"')[0].split()]
    # The later curve starts to the right of where the earlier one ends.
    assert b[0] > a[-1]


# -- ordinary behaviour ------------------------------------------------------


def test_no_curves_is_empty_rather_than_a_broken_chart():
    assert line_chart({}).empty
    assert line_chart({}).svg == ""


def test_the_legend_names_every_curve_in_order():
    plot = line_chart({"one": a_curve(20), "four": a_curve(20, growth=0.002)})
    assert [label for label, _ in plot.legend] == ["one", "four"]
    assert [colour for _, colour in plot.legend] == [PALETTE[0], PALETTE[1]]


def test_the_svg_is_well_formed_enough_to_parse():
    plot = line_chart({"s": a_curve(30)})
    root = ElementTree.fromstring(plot.svg)
    assert root.tag.endswith("svg")


# -- metric diff -------------------------------------------------------------


def test_metric_diff_reports_the_change():
    rows = metric_diff({"cagr": 0.10}, {"cagr": 0.12})
    assert rows == [("cagr", 0.10, 0.12, pytest.approx(0.02))]


def test_a_metric_on_one_side_only_is_kept():
    """Its absence usually means the two runs are not the same experiment."""
    rows = {row[0]: row for row in metric_diff({"cagr": 0.1}, {"p_value": 0.005})}
    assert rows["cagr"][2] is None
    assert rows["p_value"][1] is None
    assert rows["cagr"][3] is None


# -- distribution, comparison, part-to-whole ------------------------------


def test_a_histogram_puts_a_bin_boundary_exactly_on_zero() -> None:
    """A bin straddling zero would hold winners and losers in one bar and paint
    it whichever colour the midpoint happened to fall on."""
    plot = histogram([-0.4, -0.1, 0.05, 0.3, 1.2], bins=8)
    assert POLE_LOW in plot.svg
    assert POLE_HIGH in plot.svg
    edges = _edges_around_zero(-0.4, 1.2, 8)
    assert any(abs(edge) < 1e-12 for edge in edges)


def test_a_histogram_of_one_sided_data_uses_one_pole() -> None:
    """All-positive returns have no negative half to draw."""
    plot = histogram([0.1, 0.2, 0.35, 0.4], bins=4)
    assert POLE_HIGH in plot.svg
    assert POLE_LOW not in plot.svg


def test_a_histogram_needs_two_points_to_be_a_distribution() -> None:
    assert histogram([]).svg == ""
    assert histogram([0.5]).svg == ""


def test_a_histogram_bins_every_value_it_was_given() -> None:
    """Counts must sum to the input, or the chart quietly drops observations."""
    values = [-0.5, -0.2, -0.2, 0.0, 0.1, 0.9]
    plot = histogram(values, bins=6)
    counted = sum(int(title.rsplit(": ", 1)[1]) for title in _titles(plot.svg))
    assert counted == len(values)


def test_bars_past_the_threshold_take_the_status_colour_and_say_so() -> None:
    """Colour never carries a status alone — the legend names it too."""
    plot = bar_chart([("A.US", 0.02), ("B.US", 0.11)], threshold=0.03, threshold_label="3%")
    assert STATUS_CRITICAL in plot.svg
    assert plot.legend == (("at or below 3%", STATUS_CRITICAL),)


def test_bars_below_the_threshold_need_no_legend() -> None:
    """One series, nothing breaching: a legend box would restate the heading.

    The threshold *line* stays in the status colour either way — it marks where
    the danger is, which is worth drawing whether or not anything is there yet.
    Only the bar fills are checked.
    """
    plot = bar_chart([("A.US", 0.2), ("B.US", 0.3)], threshold=0.03)
    assert plot.legend == ()
    assert f'fill="{STATUS_CRITICAL}"' not in plot.svg


def test_a_part_to_whole_folds_its_tail_rather_than_inventing_a_hue() -> None:
    """A generated ninth colour is indistinguishable from an existing one under
    colour-vision deficiency, so the tail folds into one neutral segment."""
    plot = stacked_bar([(f"S{i}.US", float(10 - i)) for i in range(8)])
    labels = [label for label, _ in plot.legend]
    assert len(plot.legend) == 3
    assert labels[-1].startswith("other (6)")


def test_a_part_to_whole_ignores_empty_and_negative_parts() -> None:
    assert stacked_bar([("cash", 0.0)]).svg == ""
    assert stacked_bar([]).svg == ""


def test_chart_text_is_escaped() -> None:
    """SVG is XML; a symbol or venue message can carry an ampersand."""
    plot = bar_chart([("A&B <test>", 0.5)])
    assert "A&amp;B &lt;test&gt;" in plot.svg
    assert "<test>" not in plot.svg


def _titles(svg: str) -> list[str]:
    return re.findall(r"<title>(.*?)</title>", svg)


def _viewbox(svg: str) -> tuple[int, int]:
    match = re.search(r'viewBox="0 0 (\d+) (\d+)"', svg)
    assert match is not None
    return int(match.group(1)), int(match.group(2))


def _overflows(plot) -> list[str]:  # type: ignore[no-untyped-def]
    """Anything drawn or written outside the box, measured rather than eyeballed.

    The monospace stack makes a label's width a multiplication, so this can be
    checked exactly instead of by opening the page — which is the only reason a
    text-overflow assertion is worth making at all.
    """
    width, height = _viewbox(plot.svg)
    problems: list[str] = []
    for x, y in re.findall(
        r'<(?:rect|line|text)[^>]*?\bx1?="([-\d.]+)"[^>]*?\by1?="([-\d.]+)"', plot.svg
    ):
        if not 0 <= float(x) <= width:
            problems.append(f"x={x} outside 0..{width}")
        if not 0 <= float(y) <= height:
            problems.append(f"y={y} outside 0..{height}")
    for x, anchor, text in re.findall(
        r'<text x="([-\d.]+)"[^>]*?text-anchor="(\w+)"[^>]*?>([^<]*)</text>', plot.svg
    ):
        span = len(text) * 6.7
        offset = span if anchor == "start" else span / 2
        right = float(x) if anchor == "end" else float(x) + offset
        if right > width + 0.5:
            problems.append(f"{text!r} ends at {right:.0f} > {width}")
    for x, text in re.findall(
        r'<text x="([-\d.]+)"(?![^>]*text-anchor)[^>]*>([^<]*)</text>', plot.svg
    ):
        if float(x) + len(text) * 6.7 > width + 0.5:
            problems.append(f"{text!r} overflows")
    return problems


def test_a_six_figure_value_label_stays_inside_the_chart() -> None:
    """Found by measuring rather than by looking: a fixed 64px value gutter let
    ``1,234,567.89`` run 11px past the right edge. Gutters are measured now."""
    assert _overflows(bar_chart([("BRK-B.US", 1234567.89), ("X", 1.0)], fmt="{:,.2f}")) == []


def test_a_long_symbol_does_not_push_the_plot_off_the_edge() -> None:
    assert _overflows(bar_chart([("VERYLONGSYMBOL.US", 5.0), ("X", 1.0)])) == []


def test_histograms_stay_inside_their_box() -> None:
    assert _overflows(histogram([-0.09, -0.05, 0.02, 0.19, 0.88], fmt="{:.0%}")) == []
    assert _overflows(histogram([612, -395, 46, 231, 113], fmt="{:+,.0f}")) == []


def test_a_part_to_whole_is_only_as_tall_as_its_bar() -> None:
    """The legend lives in the caption, so sizing the box for one left a band of
    dead space under every part-to-whole chart."""
    _, height = _viewbox(stacked_bar([("invested", 193.0), ("cash", 9.0)]).svg)
    assert height <= 40
