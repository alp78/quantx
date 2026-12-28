"""Risk module tests.

``risk/`` runs under pyright strict because this is where a bug costs money.
The tests weight toward the two properties that matter: the percent cap must
actually bind, and the kill switch must escalate in the right order.
"""

from __future__ import annotations

import numpy as np
import pytest

from quantx.risk import (
    KillSwitch,
    TradingState,
    atr,
    current_drawdown,
    position_size,
    stop_from_atr,
    true_range,
)

# -- ATR --------------------------------------------------------------------


def test_true_range_uses_previous_close():
    high = np.array([10.0, 12.0], dtype=np.float64)
    low = np.array([9.0, 11.0], dtype=np.float64)
    close = np.array([9.5, 11.5], dtype=np.float64)

    tr = true_range(high, low, close)
    assert tr[0] == pytest.approx(1.0)  # first bar falls back to high-low
    # bar 2: max(12-11, |12-9.5|, |11-9.5|) = 2.5
    assert tr[1] == pytest.approx(2.5)


def test_true_range_captures_gap():
    """A gap up must produce a range larger than the bar's own high-low."""
    high = np.array([10.0, 20.0], dtype=np.float64)
    low = np.array([9.0, 19.0], dtype=np.float64)
    close = np.array([9.5, 19.5], dtype=np.float64)

    tr = true_range(high, low, close)
    assert tr[1] > (high[1] - low[1])


def test_atr_is_nan_until_window_full():
    n, period = 30, 14
    rng = np.random.default_rng(0)
    close = 100 + np.cumsum(rng.normal(0, 1, n))
    values = atr(close + 1, close - 1, close, period=period)

    assert np.all(np.isnan(values[: period - 1])), "ATR defined before its window"
    assert np.all(np.isfinite(values[period - 1 :]))


def test_atr_of_constant_range_equals_that_range():
    n = 50
    close = np.full(n, 100.0)
    values = atr(close + 1.0, close - 1.0, close, period=14)
    assert values[-1] == pytest.approx(2.0)


def test_atr_rejects_bad_period():
    a = np.ones(10, dtype=np.float64)
    with pytest.raises(ValueError, match="period must be"):
        atr(a, a, a, period=0)


def test_true_range_rejects_mismatched_lengths():
    with pytest.raises(ValueError, match="same length"):
        true_range(np.ones(3), np.ones(2), np.ones(3))


# -- stops ------------------------------------------------------------------


def test_stop_is_below_entry_for_long():
    assert stop_from_atr(100.0, 2.0, multiple=2.0, is_long=True) == pytest.approx(96.0)


def test_stop_is_above_entry_for_short():
    assert stop_from_atr(100.0, 2.0, multiple=2.0, is_long=False) == pytest.approx(104.0)


# -- sizing: the important part --------------------------------------------


def test_size_by_risk_when_stop_is_wide_enough():
    """2% of 10,000 = 200 risk; 4 per unit -> 50 units. Cap allows 100."""
    units = position_size(
        equity=10_000.0,
        entry_price=100.0,
        stop_price=96.0,
        risk_fraction=0.02,
        max_position_fraction=1.0,
    )
    assert units == pytest.approx(50.0)


def test_percent_cap_binds_when_stop_is_tight():
    """A very tight stop implies a huge position. The cap must override it.

    This is the gap-protection case: without the cap, a 0.1% stop asks for a
    20x-equity position, and one overnight gap ends the account.
    """
    # The risk rule alone asks for 200 / 0.1 = 2,000 units — $200,000 of stock
    # on $10,000 of equity, i.e. 20x leverage.
    risk_rule_alone = (10_000.0 * 0.02) / (100.0 - 99.9)
    assert risk_rule_alone == pytest.approx(2_000.0)

    at_full_exposure = position_size(
        equity=10_000.0,
        entry_price=100.0,
        stop_price=99.9,
        risk_fraction=0.02,
        max_position_fraction=1.0,
    )
    at_ten_percent = position_size(
        equity=10_000.0,
        entry_price=100.0,
        stop_price=99.9,
        risk_fraction=0.02,
        max_position_fraction=0.10,
    )

    # Even a 100% cap holds it to 100 units, a 20x reduction.
    assert at_full_exposure == pytest.approx(100.0)
    assert at_ten_percent == pytest.approx(10.0)
    assert at_ten_percent < at_full_exposure < risk_rule_alone


def test_size_is_the_minimum_of_both_rules():
    for stop in (99.0, 99.5, 99.9, 95.0, 90.0):
        units = position_size(
            equity=10_000.0,
            entry_price=100.0,
            stop_price=stop,
            risk_fraction=0.02,
            max_position_fraction=0.10,
        )
        by_risk = (10_000.0 * 0.02) / (100.0 - stop)
        by_cap = (10_000.0 * 0.10) / 100.0
        assert units == pytest.approx(min(by_risk, by_cap))


def test_size_scales_with_equity():
    small = position_size(equity=10_000.0, entry_price=100.0, stop_price=96.0)
    large = position_size(equity=20_000.0, entry_price=100.0, stop_price=96.0)
    assert large == pytest.approx(small * 2)


def test_size_is_zero_when_broke():
    assert position_size(equity=0.0, entry_price=100.0, stop_price=96.0) == 0.0
    assert position_size(equity=-500.0, entry_price=100.0, stop_price=96.0) == 0.0


def test_short_side_sizes_symmetrically():
    long_units = position_size(equity=10_000.0, entry_price=100.0, stop_price=96.0)
    short_units = position_size(equity=10_000.0, entry_price=100.0, stop_price=104.0)
    assert long_units == pytest.approx(short_units)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"entry_price": 0.0, "stop_price": 96.0}, "entry_price must be positive"),
        ({"entry_price": 100.0, "stop_price": 0.0}, "stop_price must be positive"),
        ({"entry_price": 100.0, "stop_price": 100.0}, "must differ"),
        ({"entry_price": 100.0, "stop_price": 96.0, "risk_fraction": 0.0}, "risk_fraction"),
        ({"entry_price": 100.0, "stop_price": 96.0, "risk_fraction": 1.5}, "risk_fraction"),
        (
            {"entry_price": 100.0, "stop_price": 96.0, "max_position_fraction": 0.0},
            "max_position_fraction",
        ),
    ],
)
def test_sizing_rejects_nonsense(kwargs: dict[str, float], match: str):
    with pytest.raises(ValueError, match=match):
        position_size(equity=10_000.0, **kwargs)  # type: ignore[arg-type]


# -- kill switch ------------------------------------------------------------


def test_kill_switch_escalates_in_order():
    ks = KillSwitch(reduce_at=0.05, halt_entries_at=0.08, flatten_at=0.10)
    peak = 10_000.0

    assert ks.evaluate(10_000.0, peak).state is TradingState.NORMAL
    assert ks.evaluate(9_600.0, peak).state is TradingState.NORMAL  # -4%
    assert ks.evaluate(9_500.0, peak).state is TradingState.REDUCED  # -5%
    assert ks.evaluate(9_200.0, peak).state is TradingState.NO_NEW_ENTRIES  # -8%
    assert ks.evaluate(9_000.0, peak).state is TradingState.FLATTEN  # -10%
    assert ks.evaluate(5_000.0, peak).state is TradingState.FLATTEN


def test_kill_switch_gates_new_entries():
    ks = KillSwitch()
    assert ks.evaluate(10_000.0, 10_000.0).allows_new_entries
    assert ks.evaluate(9_500.0, 10_000.0).allows_new_entries  # reduced, still trading
    assert not ks.evaluate(9_200.0, 10_000.0).allows_new_entries
    assert not ks.evaluate(9_000.0, 10_000.0).allows_new_entries


def test_size_multiplier_steps_down():
    ks = KillSwitch()
    assert ks.evaluate(10_000.0, 10_000.0).size_multiplier == 1.0
    assert ks.evaluate(9_500.0, 10_000.0).size_multiplier == 0.5
    assert ks.evaluate(9_000.0, 10_000.0).size_multiplier == 0.0


def test_kill_switch_reports_reason():
    state = KillSwitch().evaluate(9_000.0, 10_000.0)
    assert "10.00%" in state.reason
    assert state.is_tripped
    assert state.drawdown == pytest.approx(0.10)


def test_equity_above_peak_is_not_a_drawdown():
    state = KillSwitch().evaluate(11_000.0, 10_000.0)
    assert state.drawdown == 0.0
    assert state.state is TradingState.NORMAL


def test_kill_switch_rejects_unordered_thresholds():
    with pytest.raises(ValueError, match="thresholds must satisfy"):
        KillSwitch(reduce_at=0.10, halt_entries_at=0.05, flatten_at=0.20)


def test_current_drawdown_uses_running_peak():
    equity = np.array([100.0, 120.0, 90.0], dtype=np.float64)
    assert current_drawdown(equity) == pytest.approx(0.25)  # from the 120 peak
    assert current_drawdown(np.array([], dtype=np.float64)) == 0.0
    assert current_drawdown(np.array([100.0, 120.0], dtype=np.float64)) == 0.0
