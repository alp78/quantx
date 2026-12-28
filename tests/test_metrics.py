"""Metrics tests, against hand-computable cases.

These are the numbers the project gates on, so each is checked against a value
worked out by hand rather than against whatever the implementation happens to
return.
"""

from __future__ import annotations

from typing import cast

import numpy as np
import pandas as pd
import pytest

from quantx.research.currency import to_home_currency
from quantx.research.engine import Trade
from quantx.research.metrics import (
    CRYPTO_PERIODS,
    cagr,
    max_drawdown,
    max_drawdown_duration,
    sharpe,
    win_loss_ratio,
    win_rate,
)
from quantx.research.panel import Panel
from quantx.research.synthetic import random_walk_bars
from quantx.strategies.indicators import atr_frame
from quantx.types import Symbol

# pandas-stubs types the Timestamp constructor as possibly returning NaT.
ENTRY = cast(pd.Timestamp, pd.Timestamp("2024-01-01", tz="UTC"))
EXIT = cast(pd.Timestamp, pd.Timestamp("2024-01-02", tz="UTC"))


def series(values: list[float]) -> pd.Series:
    return pd.Series(
        values, index=pd.date_range("2024-01-01", periods=len(values), freq="D", tz="UTC")
    )


def trade(pnl: float) -> Trade:
    return Trade(
        entry_time=ENTRY,
        exit_time=EXIT,
        entry_price=100.0,
        exit_price=100.0 + pnl,
        quantity=1.0,
        costs=0.0,
        pnl=pnl,
    )


# -- drawdown ---------------------------------------------------------------


def test_max_drawdown_is_peak_to_trough():
    # 100 -> 120 -> 60: worst is -50% from the 120 peak
    assert max_drawdown(series([100, 120, 60, 90])) == pytest.approx(-0.5)


def test_max_drawdown_of_monotonic_rise_is_zero():
    assert max_drawdown(series([100, 110, 120, 130])) == pytest.approx(0.0)


def test_max_drawdown_uses_running_peak_not_global_max():
    """A later, larger peak must not mask an earlier drawdown."""
    # -20% early, then a new high. The -20% must still be reported.
    assert max_drawdown(series([100, 80, 200, 190])) == pytest.approx(-0.2)


def test_drawdown_duration_counts_bars_underwater():
    # index:      0    1   2   3   4    (underwater at 1,2,3 -> 3 bars)
    assert max_drawdown_duration(series([100, 90, 80, 95, 105])) == 3


def test_drawdown_duration_zero_when_never_underwater():
    assert max_drawdown_duration(series([100, 110, 120])) == 0


# -- CAGR -------------------------------------------------------------------


def test_cagr_of_doubling_over_one_year():
    equity = pd.Series(
        np.linspace(100, 200, CRYPTO_PERIODS + 1),
        index=pd.date_range("2024-01-01", periods=CRYPTO_PERIODS + 1, freq="D", tz="UTC"),
    )
    assert cagr(equity, CRYPTO_PERIODS) == pytest.approx(1.0, rel=1e-6)


def test_cagr_of_flat_is_zero():
    equity = pd.Series(
        np.full(CRYPTO_PERIODS + 1, 100.0),
        index=pd.date_range("2024-01-01", periods=CRYPTO_PERIODS + 1, freq="D", tz="UTC"),
    )
    assert cagr(equity, CRYPTO_PERIODS) == pytest.approx(0.0)


def test_cagr_needs_two_points():
    assert cagr(series([100])) == 0.0


def test_cagr_of_wipeout_is_total_loss():
    assert cagr(series([100, 0])) == -1.0


# -- Sharpe -----------------------------------------------------------------


def test_sharpe_of_constant_returns_is_zero():
    """No variance means no risk-adjusted information, not division by zero."""
    assert sharpe(series([0.01] * 10)) == 0.0


def test_sharpe_annualises_by_root_periods():
    rng = np.random.default_rng(0)
    returns = pd.Series(rng.normal(0.001, 0.01, 1000))
    daily = float(np.mean(returns)) / float(np.std(returns, ddof=1))
    assert sharpe(returns, CRYPTO_PERIODS) == pytest.approx(
        daily * np.sqrt(CRYPTO_PERIODS), rel=1e-9
    )


def test_sharpe_of_losses_is_negative():
    rng = np.random.default_rng(1)
    assert sharpe(pd.Series(rng.normal(-0.002, 0.01, 500))) < 0


# -- trade statistics -------------------------------------------------------


def test_win_rate():
    assert win_rate([trade(10), trade(-5), trade(20), trade(-1)]) == pytest.approx(0.5)
    assert win_rate([]) == 0.0


def test_win_loss_ratio():
    # wins mean 15, losses mean 3 -> 5.0
    assert win_loss_ratio([trade(10), trade(20), trade(-2), trade(-4)]) == pytest.approx(5.0)


def test_win_loss_ratio_with_no_losses_is_infinite():
    assert win_loss_ratio([trade(10), trade(5)]) == float("inf")


def test_win_loss_ratio_with_no_wins_is_zero():
    assert win_loss_ratio([trade(-10), trade(-5)]) == 0.0


# -- dual currency ----------------------------------------------------------


def test_fx_drag_is_negative_when_home_currency_strengthens():
    """The CHF case: USD gains are worth less after the currency moves."""
    equity = series([100.0, 110.0, 120.0])
    fx = series([0.90, 0.88, 0.85])  # USD buys fewer CHF over time

    dual = to_home_currency(equity, fx)
    assert dual.quote_return == pytest.approx(0.20)
    assert dual.home_return < dual.quote_return
    assert dual.fx_drag < 0


def test_no_fx_drag_when_rate_is_constant():
    equity = series([100.0, 120.0])
    fx = series([0.9, 0.9])
    dual = to_home_currency(equity, fx)
    assert dual.fx_drag == pytest.approx(0.0)
    assert dual.home_return == pytest.approx(dual.quote_return)


def test_fx_is_forward_filled_onto_the_equity_index():
    """FX and the traded market do not always share a calendar."""
    equity = series([100.0, 110.0, 120.0, 130.0])
    fx = pd.Series([0.9], index=[equity.index[0]])

    dual = to_home_currency(equity, fx)
    assert dual.home.notna().all()
    assert dual.home.iloc[-1] == pytest.approx(130.0 * 0.9)


def test_atr_matches_the_unvectorised_formulation():
    """Pins the vectorisation of true range, including the first bar.

    The obvious rewrite uses ``np.maximum``, which propagates the NaN from the
    shifted previous close into bar 0 — the value the Wilder average is seeded
    from. Every later true range stayed identical, so nothing failed; the whole
    ATR series just converged from a different start. ``np.fmax`` skips NaN the
    way the ``groupby.max`` it replaced did.
    """
    bars = {Symbol(f"S{i}"): random_walk_bars(300, seed=i) for i in range(4)}
    panel = Panel.from_bars(bars, min_participation=0.0)
    window = 40

    previous_close = panel.close.shift(1)
    reference = (
        pd.concat(
            [
                panel.high - panel.low,
                (panel.high - previous_close).abs(),
                (panel.low - previous_close).abs(),
            ]
        )
        .groupby(level=0)
        .max()
        .reindex(panel.index)
        .ewm(alpha=1.0 / window, min_periods=window, adjust=False)
        .mean()
    )

    pd.testing.assert_frame_equal(atr_frame(panel, window), reference)
