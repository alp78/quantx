"""Quality suite tests.

The other half of the week 1-2 gate: **the suite must fail loudly on
deliberately corrupted input.** Each test here corrupts one thing and asserts
the corresponding check catches it. A check that never fires is worse than no
check, because it reads as assurance.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from quantx.data import DataQualityError, Severity, check_frame, check_result
from quantx.data.provider import FetchResult
from quantx.types import Symbol, Timeframe
from tests.conftest import make_bars

TF = Timeframe.D1
SYM = "BTC/USDT"


def codes(report) -> set[str]:
    return {i.check for i in report.issues}


def errors(report) -> set[str]:
    return {i.check for i in report.errors}


# -- the happy path ---------------------------------------------------------


def test_clean_frame_passes(bars):
    report = check_frame(bars, SYM, TF)
    assert report.ok
    assert not report.errors
    report.raise_if_failed()  # must not raise


# -- THE GATE: every corruption must be caught ------------------------------


def test_catches_duplicate_timestamps(bars):
    corrupt = pd.concat([bars, bars.iloc[10:12]]).sort_index()
    report = check_frame(corrupt, SYM, TF)
    assert "duplicate_timestamps" in errors(report)
    assert not report.ok


def test_catches_unsorted_index(bars):
    corrupt = bars.iloc[::-1]
    report = check_frame(corrupt, SYM, TF)
    assert "monotonic" in errors(report)


def test_catches_naive_timestamps(bars):
    corrupt = bars.copy()
    corrupt.index = corrupt.index.tz_localize(None)
    report = check_frame(corrupt, SYM, TF)
    assert "index_tz" in errors(report)


def test_catches_non_utc_timezone(bars):
    corrupt = bars.copy()
    corrupt.index = corrupt.index.tz_convert("Europe/Zurich")
    report = check_frame(corrupt, SYM, TF)
    assert "index_tz" in errors(report)


def test_catches_nan(bars):
    corrupt = bars.copy()
    corrupt.iloc[5, corrupt.columns.get_loc("close")] = np.nan
    report = check_frame(corrupt, SYM, TF)
    assert "nan" in errors(report)


def test_catches_infinite(bars):
    corrupt = bars.copy()
    corrupt.iloc[5, corrupt.columns.get_loc("high")] = np.inf
    report = check_frame(corrupt, SYM, TF)
    assert "infinite" in errors(report)


def test_catches_non_positive_price(bars):
    corrupt = bars.copy()
    corrupt.iloc[7, corrupt.columns.get_loc("low")] = 0.0
    report = check_frame(corrupt, SYM, TF)
    assert "non_positive_price" in errors(report)


def test_catches_negative_volume(bars):
    corrupt = bars.copy()
    corrupt.iloc[3, corrupt.columns.get_loc("volume")] = -1.0
    report = check_frame(corrupt, SYM, TF)
    assert "negative_volume" in errors(report)


def test_catches_high_below_close(bars):
    """high < close is impossible and means the feed or a join is broken."""
    corrupt = bars.copy()
    corrupt.iloc[9, corrupt.columns.get_loc("high")] = corrupt.iloc[9]["close"] - 1.0
    report = check_frame(corrupt, SYM, TF)
    assert "ohlc_consistency" in errors(report)


def test_catches_low_above_open(bars):
    corrupt = bars.copy()
    corrupt.iloc[9, corrupt.columns.get_loc("low")] = corrupt.iloc[9]["open"] + 1.0
    report = check_frame(corrupt, SYM, TF)
    assert "ohlc_consistency" in errors(report)


def test_catches_missing_column(bars):
    report = check_frame(bars.drop(columns="volume"), SYM, TF)
    assert "schema" in errors(report)


def test_catches_empty_frame(bars):
    report = check_frame(bars.iloc[:0], SYM, TF)
    assert "empty" in errors(report)


def test_catches_off_grid_timestamps(bars):
    corrupt = bars.copy()
    idx = corrupt.index.to_list()
    idx[50] = idx[50] + timedelta(hours=7)  # not on the daily grid
    corrupt.index = pd.DatetimeIndex(idx, tz="UTC", name="timestamp")
    report = check_frame(corrupt.sort_index(), SYM, TF)
    assert "grid_alignment" in errors(report)


def test_flags_gaps_as_warning(bars):
    corrupt = bars.drop(bars.index[40:45])
    report = check_frame(corrupt, SYM, TF)
    assert "gaps" in codes(report)
    # A gap is suspicious, not disqualifying — real outages produce real gaps.
    assert report.ok


def test_gaps_not_flagged_when_not_continuous(bars):
    corrupt = bars.drop(bars.index[40:45])
    report = check_frame(corrupt, SYM, TF, expect_continuous=False)
    assert "gaps" not in codes(report)


def test_flags_outlier_as_warning(bars):
    """A 4:1 split in unadjusted data reads as -75% and must be surfaced."""
    corrupt = bars.copy()
    corrupt.iloc[100:, corrupt.columns.get_loc("close")] /= 4.0
    report = check_frame(corrupt, SYM, TF)
    assert "outlier" in codes(report)
    assert any(i.severity is Severity.WARNING for i in report.issues)


def test_raise_if_failed_raises_on_error(bars):
    corrupt = bars.copy()
    corrupt.iloc[5, corrupt.columns.get_loc("close")] = np.nan
    with pytest.raises(DataQualityError, match="error"):
        check_frame(corrupt, SYM, TF).raise_if_failed()


# -- coverage: the Kraken trap ---------------------------------------------


def _result(bars, requested_since, requested_until, provider="testvenue"):
    return FetchResult(
        bars=bars,
        symbol=Symbol(SYM),
        timeframe=TF,
        requested_since=requested_since,
        requested_until=requested_until,
        provider=provider,
    )


def test_catches_venue_ignoring_since():
    """The Kraken failure: ask for 2013, receive 2024, no error from the venue.

    The frame itself is internally perfect — every other check passes. Only the
    comparison against what was *requested* catches it.
    """
    recent = make_bars(720, start=datetime(2024, 8, 9, tzinfo=UTC))
    result = _result(
        recent,
        requested_since=datetime(2013, 1, 1, tzinfo=UTC),
        requested_until=datetime(2026, 7, 30, tzinfo=UTC),
    )

    frame_only = check_frame(recent, SYM, TF)
    assert frame_only.ok, "the frame is internally clean — that is the trap"

    report = check_result(result)
    assert "coverage" in errors(report)
    assert not report.ok
    with pytest.raises(DataQualityError, match="coverage"):
        report.raise_if_failed()


def test_coverage_passes_when_range_is_honoured(bars):
    result = _result(
        bars,
        requested_since=bars.index[0].to_pydatetime(),
        requested_until=bars.index[-1].to_pydatetime(),
    )
    assert check_result(result).ok


def test_coverage_slack_allows_listing_date(bars):
    """Starting a few days late is normal (listing dates, venue quirks)."""
    result = _result(
        bars,
        requested_since=bars.index[0].to_pydatetime() - timedelta(days=3),
        requested_until=bars.index[-1].to_pydatetime(),
    )
    assert check_result(result).ok


def test_trailing_shortfall_is_only_a_warning(bars):
    result = _result(
        bars,
        requested_since=bars.index[0].to_pydatetime(),
        requested_until=bars.index[-1].to_pydatetime() + timedelta(days=60),
    )
    report = check_result(result)
    assert "coverage" in codes(report)
    assert report.ok, "stale tail is worth flagging, not fatal"


def test_a_frozen_price_run_is_flagged():
    """Found by audit. A repeated close passes every other check.

    A vendor repeating its last known value produces bars with zero volatility
    and zero return — internally consistent, correctly ordered, positive, and
    entirely fabricated. Nothing else in this module can see it.
    """
    frame = make_bars(40)
    frame.loc[frame.index[10:20], "close"] = 100.0
    report = check_frame(frame, SYM, TF, expect_continuous=False)

    frozen = [i for i in report.warnings if i.check == "frozen_price"]
    assert frozen, "a ten-bar frozen run went unreported"


def test_ordinary_bars_are_not_called_frozen():
    """A warning that fires on clean data is a warning nobody reads."""
    report = check_frame(make_bars(200), SYM, TF, expect_continuous=False)
    assert not [i for i in report.warnings if i.check == "frozen_price"]


def test_a_short_flat_patch_is_tolerated():
    """Thin real names print the same close for a day or two legitimately."""
    frame = make_bars(40)
    frame.loc[frame.index[10:13], "close"] = 100.0
    report = check_frame(frame, SYM, TF, expect_continuous=False)
    assert not [i for i in report.warnings if i.check == "frozen_price"]
