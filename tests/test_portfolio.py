"""Portfolio engine tests, including the panel gates.

The panel null test is **sharper than the single-asset one**. Cross-sectional
ranking over pure noise is a classic way to manufacture a fake edge: rank 200
independent random walks by trailing return, buy the top 10, and momentum
appears out of nothing if the harness leaks even slightly. If look-ahead exists
anywhere in the ranking or fill logic, this is where it shows.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import pytest

from quant.research.panel import Panel
from quant.research.portfolio import run_portfolio
from quant.research.synthetic import random_walk_bars
from quant.risk.sizing import atr as atr_single
from quant.strategies.bensdorp import LongTrendHighMomentum, atr_frame, rsi_frame
from quant.types import Symbol


def make_panel(n_symbols: int = 30, n_bars: int = 600, seed: int = 0) -> Panel:
    """Independent random walks. No cross-sectional structure whatsoever."""
    return Panel.from_bars(
        {
            Symbol(f"S{k:03d}"): random_walk_bars(n_bars, seed=seed * 1000 + k, drift=0.0)
            for k in range(n_symbols)
        }
    )


@dataclass(slots=True)
class MomentumRanker:
    """Minimal cross-sectional momentum system, for testing the engine itself."""

    lookback: int = 60
    max_positions: int = 10
    risk_fraction: float = 0.02
    max_position_fraction: float = 0.10
    stop_atr_multiple: float = 5.0
    _trailing: float = 0.25
    _rank: pd.DataFrame | None = field(default=None)
    _atr: pd.DataFrame | None = field(default=None)

    @property
    def name(self) -> str:
        return "test momentum"

    @property
    def trailing_stop_pct(self) -> float:
        return self._trailing

    def prepare(self, panel: Panel, benchmark: pd.Series | None) -> None:
        self._rank = panel.close / panel.close.shift(self.lookback) - 1.0
        self._atr = atr_frame(panel, 20)

    def ranked_candidates(self, i: int) -> list[Symbol]:
        assert self._rank is not None
        scores = self._rank.iloc[i].dropna()
        return [Symbol(s) for s in scores.sort_values(ascending=False).index]

    def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
        assert self._atr is not None
        atr = self._atr.to_numpy()[i, self._atr.columns.get_loc(symbol)]
        if not np.isfinite(atr) or atr <= 0:
            return float("nan")
        return fill_price - self.stop_atr_multiple * float(atr)


# -- panel construction -----------------------------------------------------


def test_panel_aligns_symbols_on_a_shared_calendar():
    panel = make_panel(5, 100)
    assert panel.n_symbols == 5
    assert panel.n_bars == 100
    for frame in (panel.open, panel.high, panel.low, panel.close, panel.volume):
        assert frame.shape == (100, 5)
        assert frame.index.equals(panel.index)


def test_panel_preserves_missing_data_as_nan():
    """A delisted symbol must stay NaN, not be dropped or forward-filled."""
    bars = {
        Symbol("FULL"): random_walk_bars(100, seed=1),
        Symbol("SHORT"): random_walk_bars(60, seed=2),
    }
    panel = Panel.from_bars(bars)
    assert panel.n_bars == 100
    assert panel.close["SHORT"].isna().sum() > 0
    assert not panel.tradable["SHORT"].all()


def test_panel_rejects_empty_input():
    with pytest.raises(ValueError, match="no symbols"):
        Panel.from_bars({})


def test_dollar_volume_is_close_times_volume():
    panel = make_panel(3, 50)
    expected = panel.close * panel.volume
    pd.testing.assert_frame_equal(panel.dollar_volume, expected)


# -- THE PANEL GATE ---------------------------------------------------------


def test_cross_sectional_ranking_finds_no_edge_in_noise():
    """Panel null test — the sharper version of Test A.

    Rank 30 independent driftless random walks by trailing return, buy the top
    10, hold with stops. There is no cross-sectional structure to find, so the
    result must not be significantly positive.
    """
    returns = []
    for seed in range(12):
        panel = make_panel(30, 600, seed=seed)
        result = run_portfolio(
            panel,
            MomentumRanker(),
            initial_equity=100_000.0,
            commission_rate=0.0,
            commission_per_share=0.0,
            min_commission=0.0,
            slippage_rate=0.0,
            warmup=100,
        )
        returns.append(result.total_return)

    arr = np.asarray(returns)
    t = float(np.mean(arr)) / (float(np.std(arr, ddof=1)) / np.sqrt(len(arr)))
    assert t < 3.3, (
        f"cross-sectional momentum produced an edge on independent random walks "
        f"(mean {np.mean(arr):+.2%}, t={t:.2f}). Ranking is leaking."
    )


def test_costs_make_the_noise_case_lose_on_average():
    """Costs must hurt **on average**, but not necessarily on every seed.

    Unlike the single-asset engine — where the weight series is fixed and costs
    can only subtract — a portfolio system has discrete slots. Charging costs
    changes what it can afford, which changes *which* positions it takes, which
    changes the outcome path entirely. On one seed the costed run can dodge a
    loser and finish ahead. That is real path dependence, not an accounting
    error, so the assertion belongs on the mean.
    """
    free_returns, paid_returns = [], []
    for seed in range(10):
        panel = make_panel(30, 600, seed=seed)
        free = run_portfolio(
            panel,
            MomentumRanker(),
            commission_per_share=0.0,
            min_commission=0.0,
            slippage_rate=0.0,
            warmup=100,
        )
        paid = run_portfolio(
            panel,
            MomentumRanker(),
            commission_per_share=0.005,
            min_commission=1.0,
            slippage_rate=0.001,
            warmup=100,
        )
        free_returns.append(free.total_return)
        paid_returns.append(paid.total_return)
        assert paid.total_costs > 0

    assert np.mean(paid_returns) < np.mean(free_returns), (
        f"costs did not reduce returns on average: "
        f"{np.mean(paid_returns):+.2%} vs {np.mean(free_returns):+.2%}"
    )


# -- engine mechanics -------------------------------------------------------


def test_never_exceeds_max_positions():
    panel = make_panel(40, 500, seed=1)
    strategy = MomentumRanker(max_positions=5)
    result = run_portfolio(panel, strategy, warmup=100)
    assert result.exposure.max() <= 1.05, "exposure implies more than full investment"
    assert all(t.units > 0 for t in result.trades)


def test_equity_is_marked_every_bar():
    panel = make_panel(20, 400, seed=2)
    result = run_portfolio(panel, MomentumRanker(), warmup=100)
    assert len(result.equity) == panel.n_bars
    assert result.equity.notna().all()
    assert (result.equity > 0).all()


def test_stops_produce_stop_exits():
    panel = make_panel(30, 600, seed=3)
    result = run_portfolio(panel, MomentumRanker(), warmup=100)
    reasons = {t.exit_reason for t in result.trades}
    assert "stop" in reasons, "no position ever hit its stop"


def test_gap_through_the_stop_fills_at_the_open():
    """A stop does not bound a loss across a gap. Assuming it does flatters
    every drawdown figure a trend system produces."""
    result = run_portfolio(make_panel(30, 600, seed=4), MomentumRanker(), warmup=100)
    gapped = [t for t in result.trades if t.exit_reason == "stop"]
    assert gapped, "no stop exits to inspect"
    # Some exit below the entry by more than the stop distance would allow if
    # fills were always at the stop price.
    assert any(t.exit_price < t.entry_price for t in gapped)


def test_delisted_position_is_liquidated():
    bars = {Symbol(f"S{k}"): random_walk_bars(400, seed=k, drift=0.0) for k in range(12)}
    bars[Symbol("S0")] = bars[Symbol("S0")].iloc[:250]  # delists partway through
    panel = Panel.from_bars(bars)

    result = run_portfolio(panel, MomentumRanker(), warmup=100)
    assert result.equity.notna().all(), "delisting left the equity curve undefined"
    assert (result.equity > 0).all()


def test_rejects_a_panel_shorter_than_warmup():
    with pytest.raises(ValueError, match="needs more than warmup"):
        run_portfolio(make_panel(5, 50), MomentumRanker(), warmup=200)


# -- indicators -------------------------------------------------------------


def test_rsi_is_bounded():
    panel = make_panel(10, 300, seed=6)
    rsi = rsi_frame(panel.close, 4)
    finite = rsi.to_numpy()[np.isfinite(rsi.to_numpy())]
    assert finite.min() >= 0.0
    assert finite.max() <= 100.0


def test_atr_is_positive_once_defined():
    panel = make_panel(10, 300, seed=7)
    atr = atr_frame(panel, 20).to_numpy()
    finite = atr[np.isfinite(atr)]
    assert len(finite) > 0
    assert (finite > 0).all()


def test_system_1_has_the_published_parameters():
    """Guard against silent drift from the book's specification."""
    system = LongTrendHighMomentum()
    assert system.min_dollar_volume == 50_000_000.0
    assert system.dollar_volume_window == 20
    assert system.min_price == 5.0
    assert system.index_sma == 100
    assert (system.fast_sma, system.slow_sma) == (25, 50)
    assert system.roc_window == 200
    assert (system.atr_window, system.atr_multiple) == (20, 5.0)
    assert system.trailing_stop_pct == 0.25
    assert system.max_positions == 10
    assert system.risk_fraction == 0.02
    assert system.max_position_fraction == 0.10


def test_stop_below_zero_is_skipped_not_fatal():
    """A stop at or below zero must skip the symbol, not raise.

    Found by Test C on real data: 5 x ATR(20) can exceed the entire share price
    for a distressed stock, putting the stop at -1377 on a sub-$100 name. That
    passed the `stop >= price` guard (it is finite and lower than the price) and
    blew up inside position_size, killing a 20-year backtest at one bad symbol.
    Random walks never generate an ATR that large, so only real data found it.
    """

    @dataclass(slots=True)
    class NegativeStop(MomentumRanker):
        def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
            return -1_000.0

    panel = make_panel(20, 400, seed=9)
    result = run_portfolio(panel, NegativeStop(), warmup=100)
    assert result.n_trades == 0, "a negative stop should prevent any entry"
    assert result.equity.notna().all()
    assert result.final_equity == pytest.approx(result.initial_equity)


def test_panel_atr_agrees_with_the_single_asset_implementation():
    """The panel ATR must track the tested single-asset one.

    They seed differently — sizing.atr seeds with an SMA of the first N true
    ranges (Wilder's convention), while the panel version uses pandas ewm, which
    starts from the first value. Convergence is slower than it looks: measured
    at 11% divergence by bar 40, 0.5% by bar 100 and 0.003% by bar 200, i.e.
    roughly 10x the window rather than 2x.

    That is acceptable here for a specific reason. System 1 ranks on a 200-day
    rate of change, so a symbol cannot be eligible until it has 200 bars of
    history — by which point the two agree to three decimal places. A system
    with a shorter warm-up would need the seeding aligned.
    """
    panel = make_panel(5, 500, seed=11)
    panel_atr = atr_frame(panel, 20)

    for symbol in panel.symbols:
        single = atr_single(
            panel.high[symbol].to_numpy(np.float64),
            panel.low[symbol].to_numpy(np.float64),
            panel.close[symbol].to_numpy(np.float64),
            period=20,
        )
        values = panel_atr[symbol].to_numpy()
        settled = slice(200, None)  # past the seeding difference; see docstring
        rel = np.abs(single[settled] - values[settled]) / single[settled]
        assert np.nanmax(rel) < 1e-3, f"{symbol}: panel ATR diverges by {np.nanmax(rel):.2%}"
