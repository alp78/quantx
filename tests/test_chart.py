"""Equity curves rendered as SVG.

Charts are easy to get subtly wrong in ways that look fine: a dropped final
bar, a curve that silently disappears because one point was non-positive on a
log axis, two runs plotted on incomparable scales. These test the parts where
being wrong would mislead rather than merely look bad.
"""

from __future__ import annotations

from xml.etree import ElementTree

import numpy as np
import pandas as pd
import pytest

from quant.web.chart import PALETTE, line_chart, metric_diff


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
