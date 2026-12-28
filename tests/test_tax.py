"""Circular 36 safe-harbour measurement.

These numbers decide whether gains are tax-free private capital or taxable
professional income, so they are worth the same scepticism as a return metric —
arguably more, because an error here is invisible in the equity curve.
"""

from __future__ import annotations

from dataclasses import dataclass

import pandas as pd
import pytest

from quantx.research.tax import (
    SAFE_HARBOUR_TURNOVER,
    annual_turnover,
    assess_safe_harbour,
    fraction_held_to_term,
)


@dataclass(frozen=True, slots=True)
class Trip:
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    entry_value: float
    exit_value: float


def flat_equity(start: str = "2020-01-01", periods: int = 800, value: float = 100_000.0):
    index = pd.date_range(start, periods=periods, freq="D", tz="UTC")
    return pd.Series(value, index=index, name="equity")


def trip(entry: str, exit_: str, value: float = 10_000.0) -> Trip:
    return Trip(
        entry_time=pd.Timestamp(entry, tz="UTC"),
        exit_time=pd.Timestamp(exit_, tz="UTC"),
        entry_value=value,
        exit_value=value,
    )


# -- turnover ---------------------------------------------------------------


def test_turnover_counts_both_the_purchase_and_the_sale():
    """The criterion is transaction *volume*, not net exposure."""
    turnover = annual_turnover([trip("2020-03-01", "2020-09-01")], flat_equity())
    # 10,000 bought plus 10,000 sold against 100,000 opening value.
    assert turnover[2020] == pytest.approx(0.2)


def test_a_position_spanning_new_year_counts_in_both_years():
    turnover = annual_turnover([trip("2020-11-01", "2021-06-01")], flat_equity())
    assert turnover[2020] == pytest.approx(0.1), "the purchase belongs to 2020"
    assert turnover[2021] == pytest.approx(0.1), "the sale belongs to 2021"


def test_turnover_is_measured_against_the_opening_valuation():
    """Five times the value *at the start of the year*, not at the end.

    A year that doubles the account would otherwise halve its own measured
    turnover, which is the wrong direction: the growth came from the trading
    being counted.
    """
    index = pd.date_range("2020-01-01", periods=800, freq="D", tz="UTC")
    equity = pd.Series(100_000.0, index=index, name="equity")
    equity.loc[equity.index >= pd.Timestamp("2021-01-01", tz="UTC")] = 200_000.0

    turnover = annual_turnover([trip("2021-03-01", "2021-09-01", value=20_000.0)], equity)
    # Opening value for 2021 is 31 December 2020's 100,000, not 2021's 200,000.
    assert turnover[2021] == pytest.approx(0.4)


def test_no_trades_gives_an_empty_series_not_a_zero():
    assert annual_turnover([], flat_equity()).empty


# -- holding period ---------------------------------------------------------


def test_six_months_is_calendar_months_not_182_days():
    """``DateOffset``, because 182 days is not six months in every window."""
    # 1 Jan -> 1 Jul is exactly six months and 182 days in a leap year.
    assert fraction_held_to_term([trip("2020-01-01", "2020-07-01")]) == 1.0
    assert fraction_held_to_term([trip("2020-01-01", "2020-06-30")]) == 0.0


def test_held_to_term_is_a_fraction_of_closed_positions():
    trades = [
        trip("2020-01-01", "2020-02-01"),  # one month
        trip("2020-01-01", "2020-08-01"),  # seven months
        trip("2020-01-01", "2021-08-01"),  # nineteen months
    ]
    assert fraction_held_to_term(trades) == pytest.approx(2 / 3)


# -- the assessment ---------------------------------------------------------


def test_a_slow_book_sits_inside_the_safe_harbour():
    trades = [trip("2020-01-02", "2020-09-01"), trip("2020-02-01", "2020-10-01")]
    harbour = assess_safe_harbour(trades, flat_equity())

    assert harbour.ok
    assert harbour.breached_years == ()
    assert harbour.held_to_term == 1.0


def test_a_breach_names_the_year():
    """One bad year is one lost year, so the years are reported individually."""
    trades = [trip(f"2020-0{m}-01", f"2020-0{m + 1}-15", value=40_000.0) for m in range(1, 9)]
    harbour = assess_safe_harbour(trades, flat_equity())

    assert not harbour.turnover_ok
    assert harbour.breached_years == (2020,)
    assert harbour.worst_turnover > SAFE_HARBOUR_TURNOVER
    assert "OUTSIDE" in str(harbour)


def test_a_long_mean_hold_can_hide_a_short_median_one():
    """The finding that makes this module worth having.

    A trend system cuts losses fast and lets winners run, so its *mean* hold is
    long while most of its exits happen inside six months. Reporting the mean —
    which is what published "average hold" figures are — says the safe harbour
    is comfortable when it is not.
    """
    trades = [trip("2020-01-01", "2020-02-15") for _ in range(9)]  # 45 days each
    trades.append(trip("2020-01-01", "2024-01-01"))  # one four-year winner

    harbour = assess_safe_harbour(trades, flat_equity(periods=1600))
    mean_days = sum((t.exit_time - t.entry_time).days for t in trades) / len(trades)

    assert mean_days > 180, "the fixture should look comfortable on the mean"
    assert harbour.median_hold_days == pytest.approx(45)
    assert harbour.held_to_term == pytest.approx(0.1)
    assert not harbour.ok


def test_assessment_of_an_empty_book_is_not_a_breach():
    harbour = assess_safe_harbour([], flat_equity())
    assert harbour.breached_years == ()
    assert harbour.worst_turnover == 0.0
    assert harbour.median_hold_days == 0.0
