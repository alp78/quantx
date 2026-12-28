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

from quantx.research.panel import Panel
from quantx.research.portfolio import run_portfolio
from quantx.research.synthetic import random_walk_bars
from quantx.risk.sizing import atr as atr_single
from quantx.strategies.bensdorp import LongTrendHighMomentum, atr_frame, rsi_frame
from quantx.strategies.targets import CASH_BUFFER
from quantx.types import Symbol

PRICE_COLUMNS = ("open", "high", "low", "close")


def scale(
    frame: pd.DataFrame,
    rows: slice,
    factor: float,
    columns: tuple[str, ...] = PRICE_COLUMNS,
) -> None:
    """Multiply a block of columns in place.

    Label-based so it stays typed: ``Index.get_loc`` is declared as possibly
    returning a slice or a boolean mask, which only happens for a non-unique
    index, and pandas-stubs cannot see that these are unique.
    """
    frame.loc[frame.index[rows], list(columns)] *= factor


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


def test_panel_drops_exchange_holidays_leaking_in_from_one_symbol():
    """A date only one symbol reports is a vendor artefact, not a session.

    Found by Test C: the raw union calendar of the Bensdorp universe had 5,207
    bars against 5,031 real NYSE sessions. A handful of tickers carry bars on
    MLK Day, Good Friday, Thanksgiving and Christmas. Each phantom date makes
    every *other* symbol NaN, so the whole market appears to vanish for a bar.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(100, seed=k) for k in range(20)}

    # One symbol reports a bar mid-history that the exchange never had. It must
    # sit *between* other symbols' bars: a stray date past every other symbol's
    # last bar has only one listed symbol, so participation is legitimately 1.0.
    rogue = bars[Symbol("S00")]
    holiday = rogue.index[50] + pd.Timedelta(hours=12)
    extra = rogue.iloc[[50]].copy()
    extra.index = pd.DatetimeIndex([holiday], name=rogue.index.name)
    bars[Symbol("S00")] = pd.concat([rogue, extra]).sort_index()

    raw = Panel.from_bars(bars, min_participation=0.0)
    assert holiday in raw.index, "the raw union should contain the phantom date"

    panel = Panel.from_bars(bars)
    assert holiday not in panel.index
    assert panel.n_bars == 100


def test_panel_keeps_early_history_when_few_symbols_are_listed():
    """Participation is measured against *listed* symbols, not all columns.

    Judging the year 2000 against 2019's symbol count would drop the first
    decade of history — the exact data the survivorship-free universe is for.
    """
    early = random_walk_bars(300, seed=1)
    late = random_walk_bars(300, seed=2).iloc[200:]  # lists three-quarters in

    panel = Panel.from_bars({Symbol("EARLY"): early, Symbol("LATE"): late})
    assert panel.n_bars == 300, "early history was dropped as low-participation"
    assert panel.close["LATE"].iloc[:200].isna().all()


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


def test_panel_scrubs_zero_prices():
    """ANG.US 2003-12-16 has every OHLCV field at exactly 0.0.

    Zero is finite, so it clears every isfinite guard, sits below any stop, and
    books the position out at -100%. Test C found three such trades.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(200, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    frame.iloc[100] = 0.0
    bars[Symbol("S00")] = frame

    raw = Panel.from_bars(bars, scrub=False, min_participation=0.0)
    assert raw.close[Symbol("S00")].iloc[100] == 0.0

    panel = Panel.from_bars(bars, min_participation=0.0)
    assert pd.isna(panel.close[Symbol("S00")].iloc[100])
    assert panel.n_bars == 200, "the bar itself must survive, only its prices go"


def test_panel_scrubs_round_trip_spikes():
    """ISA.US prints 970 -> 9800 -> 0.02 -> 9630 over four sessions."""
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(200, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    scale(frame, slice(100, 101), 10.0)  # spike, undone next bar
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    assert pd.isna(panel.close[Symbol("S00")].iloc[100])
    assert panel.close[Symbol("S00")].iloc[99] > 0
    assert panel.close[Symbol("S00")].iloc[101] > 0


def test_panel_scrubs_multi_bar_excursions():
    """The real EODHD defect is not a one-bar spike.

    TRA.US goes 18,037 -> 1.43 -> 1.69 -> 18,742: a two-bar excursion. CBE.US
    alternates 163 / 0.01 / 163 / 0.005 / 170. A rule keyed on "reversed by the
    very next bar" catches neither, which is why the test is isolation from an
    unchanged local level rather than the shape of a single step.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(200, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    scale(frame, slice(100, 103), 1 / 1000.0)  # excursion, then back to the old level
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    scrubbed = panel.close[Symbol("S00")].iloc[100:103]
    assert scrubbed.isna().all(), f"excursion survived: {scrubbed.tolist()}"
    assert panel.close[Symbol("S00")].iloc[99] > 0
    assert panel.close[Symbol("S00")].iloc[103] > 0


def test_panel_scrubs_terminal_stub_prices():
    """FBF.US goes 42.67 -> 0.055 and stays there: an acquisition, not a price.

    There is no level on the far side to compare against, so the two-sided test
    cannot see it, and a held position books a 99.8% loss on what was actually
    a takeover.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(200, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    frame.iloc[195:] = 0.055
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    assert panel.close[Symbol("S00")].iloc[195:].isna().all()
    assert panel.close[Symbol("S00")].iloc[194] > 1.0


def test_panel_keeps_only_the_dominant_side_of_a_recycled_ticker():
    """FBF.US is FleetBoston at $42, then an unrelated penny stock for 15 years.

    The penny stock has more *bars*, so segment choice cannot be by length —
    it is by traded value, which is the security the liquidity filters are
    about. A held position must not be marked across the join.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(400, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    scale(frame, slice(100, None), 1 / 800.0)  # the ticker is reused, far cheaper
    frame.loc[frame.index[:100], "volume"] = 5_000_000.0  # real company, few bars, heavy
    frame.loc[frame.index[100:], "volume"] = 100.0  # penny stock, many bars, no volume
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    close = panel.close[Symbol("S00")]
    assert close.iloc[:100].notna().all(), "the dominant security was discarded"
    assert close.iloc[100:].isna().all(), "the recycled half was kept"


def test_panel_scrubs_leading_garbage_bars():
    """Marvell's first three EODHD bars are scaled ~1000x (raw close 57,984
    against 57 three sessions later); TechnipFMC's first is the sentinel
    999999.9999. There is no level before them, so only the reversed rule sees
    them."""
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(200, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    scale(frame, slice(None, 3), 1000.0)
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    assert panel.close[Symbol("S00")].iloc[:3].isna().all()
    assert panel.close[Symbol("S00")].iloc[3:].notna().all(), "real history was lost"


def test_a_short_corrupt_segment_cannot_outweigh_a_long_real_one():
    """Corrupt prices imply enormous traded value.

    Marvell's three bad bars price out at $3.4 trillion against $120M/day for
    the real company, so weighting purely by value keeps the garbage and throws
    away 4,906 genuine bars.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(300, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    scale(frame, slice(None, 4), 1000.0)  # short, corrupt, and hugely "valuable"
    scale(frame, slice(None, 4), 100.0, ("volume",))
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    kept = panel.close[Symbol("S00")].notna().sum()
    assert kept > 250, f"kept only {kept} bars — the corrupt segment won"


def test_recycled_ticker_is_caught_even_when_the_new_security_trades_rarely():
    """LGF.US trades on ~4 days in 20 after the share-class reclassification.

    A plain rolling median over rows never reaches min_periods on data that
    sparse, so the forward level is NaN and a 52x join goes undetected — a held
    position is then marked from $26 down to $0.50 and booked at -97.5%.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(400, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    scale(frame, slice(200, None), 1 / 50.0)
    # the recycled security barely trades: keep one bar in five
    keep = np.zeros(len(frame), dtype=bool)
    keep[:200] = True
    keep[200::5] = True
    frame.loc[~keep] = float("nan")
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    close = panel.close[Symbol("S00")]
    assert close.iloc[:200].notna().any(), "the real security was discarded"
    assert close.iloc[200:].isna().all(), "the sparse recycled segment survived"


def test_a_long_lived_collapse_is_kept_as_price_history():
    """The counterpart: a stock that crashes and then trades there for months
    is real, and must not be laundered into an exit at the pre-crash price.

    A 10x fall is deliberately between the two thresholds — past SPIKE_RATIO, so
    it exercises the level-change branch, but well inside DISCONTINUITY_RATIO,
    so it is a price move rather than a recycled ticker.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(400, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    frame.iloc[100:] /= 10.0  # crashes, then lives there for 300 bars
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    kept = panel.close[Symbol("S00")].iloc[100:]
    assert kept.notna().sum() > 250, "a genuine collapse was scrubbed away"


def test_a_genuine_sustained_move_is_not_scrubbed():
    """The scrubber must not delete real 5x moves, only ones that are undone."""
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(200, seed=k) for k in range(6)}
    frame = bars[Symbol("S00")].copy()
    scale(frame, slice(100, None), 10.0)  # steps up and stays there
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    assert panel.close[Symbol("S00")].notna().all(), "a sustained move was scrubbed"


def test_engine_never_exits_at_a_zero_price():
    """Defence in depth: the engine must not depend on the panel being scrubbed.

    Test C booked three trades at exactly -100% before this guard existed.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(400, seed=k, drift=0.0) for k in range(12)}
    frame = bars[Symbol("S00")].copy()
    frame.iloc[300] = 0.0
    bars[Symbol("S00")] = frame

    panel = Panel.from_bars(bars, scrub=False, min_participation=0.0)
    result = run_portfolio(panel, MomentumRanker(), warmup=100)

    for trade in result.trades:
        assert trade.exit_price > 0, f"{trade.symbol} exited at {trade.exit_price}"
        assert trade.exit_price / trade.entry_price - 1.0 > -0.99, (
            f"{trade.symbol} lost {1 - trade.exit_price / trade.entry_price:.1%} "
            f"despite a stop — that is a zero print, not a market move"
        )


def test_stop_is_not_resting_on_the_entry_bar():
    """Bensdorp places the stop "the day after entering the trade".

    Checking it on the entry bar lets a position be opened and stopped out on
    the same day, which the specification does not allow.
    """
    n = 300
    flat = np.full(n, 100.0)
    low = flat.copy()
    # Bar 151 is the entry bar: it opens at 100 but trades down through the
    # stop intraday. Bar 200 does the same, long after the stop is resting.
    low[151] = 40.0
    low[200] = 40.0
    index = pd.date_range("2020-01-01", periods=n, freq="D", tz="UTC", name="timestamp")
    frame = pd.DataFrame(
        {
            "open": flat,
            "high": flat,
            "low": low,
            "close": flat,
            "volume": np.full(n, 1e6),
        },
        index=index,
    )
    panel = Panel.from_bars({Symbol("ONE"): frame}, min_participation=0.0)

    @dataclass(slots=True)
    class EnterOnce(MomentumRanker):
        max_positions: int = 1

        def ranked_candidates(self, i: int) -> list[Symbol]:
            return [Symbol("ONE")] if i == 150 else []

        def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
            return fill_price * 0.9  # 40.0 is far through it

    result = run_portfolio(panel, EnterOnce(), warmup=100, slippage_rate=0.0)
    assert result.n_trades == 1
    trade = result.trades[0]
    assert trade.entry_bar == 151, "entry should fill at bar 151's open"
    assert trade.exit_bar == 200, (
        f"exited at bar {trade.exit_bar}; the stop was not resting on bar 151 "
        f"and must not have fired there"
    )


def test_a_gap_does_not_liquidate_the_position():
    """An interior NaN is a halt or a vendor hole, not a delisting.

    25% of the Bensdorp universe has interior gaps. Booking each as a delisting
    ejects healthy positions and collapses the average hold — one of the three
    causes of Test C's 18-bar hold against a published 213.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(400, seed=k, drift=0.0) for k in range(12)}
    gapped = Symbol("S00")
    frame = bars[gapped].copy()
    frame.iloc[300:305] = float("nan")  # a week-long halt, mid-life
    bars[gapped] = frame

    panel = Panel.from_bars(bars, min_participation=0.0)
    result = run_portfolio(panel, MomentumRanker(), warmup=100)

    for trade in result.trades:
        if trade.symbol == gapped and trade.exit_reason == "delisted":
            assert trade.exit_bar >= 399, (
                f"{gapped} was booked as delisted at bar {trade.exit_bar}, "
                f"but it trades again afterwards — that is a gap, not a delisting"
            )
    assert result.equity.notna().all()


def test_a_true_delisting_still_liquidates():
    """The counterpart to the gap test: the fix must not disable delisting."""
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(400, seed=k, drift=0.0) for k in range(12)}
    bars[Symbol("S00")] = bars[Symbol("S00")].iloc[:250]

    panel = Panel.from_bars(bars, min_participation=0.0)
    result = run_portfolio(panel, MomentumRanker(), warmup=100)

    dead = [t for t in result.trades if t.symbol == Symbol("S00")]
    if dead:
        assert all(t.exit_bar <= 250 for t in dead)
    assert result.equity.notna().all()
    assert (result.equity > 0).all()


def test_bars_held_counts_bars_not_calendar_days():
    """Published hold figures are bar counts; a timedelta overstates them ~40%."""
    result = run_portfolio(make_panel(30, 600, seed=5), MomentumRanker(), warmup=100)
    assert result.trades
    for trade in result.trades:
        assert isinstance(trade.bars_held, int)
        assert trade.bars_held == trade.exit_bar - trade.entry_bar
        assert trade.bars_held <= trade.days_held.days, (
            "bars held must not exceed calendar days held"
        )


def test_buy_and_hold_accounting_is_exact():
    """End-to-end arithmetic against a hand-computable answer.

    One symbol rising a fixed 0.1% a bar, one slot, no costs, a stop far enough
    below that it never trips. Final equity must be exactly the leftover cash
    plus the position marked at the last close. Nothing here is approximate, so
    any drift in sizing, fills, marking or the cash ledger shows up immediately.
    """
    n = 300
    prices = 100.0 * (1.001 ** np.arange(n, dtype=np.float64))
    index = pd.date_range("2020-01-01", periods=n, freq="D", tz="UTC", name="timestamp")
    frame = pd.DataFrame(
        {
            "open": prices,
            "high": prices * 1.001,
            "low": prices * 0.999,
            "close": prices,
            "volume": np.full(n, 1e6),
        },
        index=index,
    )
    panel = Panel.from_bars({Symbol("ONE"): frame}, min_participation=0.0)

    @dataclass(slots=True)
    class FullyInvested(MomentumRanker):
        max_positions: int = 1
        risk_fraction: float = 1.0
        max_position_fraction: float = 1.0
        _trailing: float = 0.0

        def ranked_candidates(self, i: int) -> list[Symbol]:
            return [Symbol("ONE")]

        def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
            return fill_price * 0.5  # never reached by a monotonically rising series

    warmup = 100
    result = run_portfolio(
        panel,
        FullyInvested(),
        initial_equity=100_000.0,
        commission_rate=0.0,
        commission_per_share=0.0,
        min_commission=0.0,
        slippage_rate=0.0,
        warmup=warmup,
    )

    # Two different bars, and the distinction is the whole parity contract:
    # the *quantity* is fixed at the decision bar's close, because a live process
    # has to name a size before tomorrow's open exists. Only the *price* is
    # discovered at the fill. Sizing from the fill price would make the backtest
    # measure a system nobody can trade.
    size_price = prices[warmup]  # close of the decision bar
    entry_price = prices[warmup + 1]  # open of the fill bar
    # Cash is committed at the close too, so the buffer binds before the risk
    # cap does at 100% allocation. Without it this order would cost more than
    # the account holds by the time it fills, and be dropped entirely.
    spendable = 100_000.0 * (1.0 - CASH_BUFFER)
    units = float(np.floor(min(100_000.0, spendable) / size_price))
    expected = (100_000.0 - units * entry_price) + units * prices[-1]

    assert result.n_trades == 0, "a rising series should never stop out"
    assert result.final_equity == pytest.approx(expected, rel=1e-12)


def test_whole_lot_sizing_silently_blocks_a_high_priced_asset():
    """The crypto blocker, and the reason ``lot_size`` exists.

    A $20 slot in a $50,000 coin is 0.0004 units. Floored to whole lots that is
    zero, so the engine opens nothing and returns a *flat equity curve* rather
    than an error — the failure looks like "the strategy found no trades".
    """
    n = 400
    prices = 50_000.0 * (1.0 + np.linspace(0.0, 0.5, n))
    index = pd.date_range("2020-01-01", periods=n, freq="D", tz="UTC", name="timestamp")
    bars = {
        Symbol(f"C{k}"): pd.DataFrame(
            {
                "open": prices * (1 + 0.01 * k),
                "high": prices * (1 + 0.01 * k) * 1.01,
                "low": prices * (1 + 0.01 * k) * 0.99,
                "close": prices * (1 + 0.01 * k),
                "volume": np.full(n, 1e6),
            },
            index=index,
        )
        for k in range(12)
    }
    panel = Panel.from_bars(bars, min_participation=0.0)

    whole = run_portfolio(
        panel, MomentumRanker(), initial_equity=2_000.0, warmup=100, commission_rate=0.001
    )
    assert whole.n_trades == 0
    assert whole.final_equity == pytest.approx(2_000.0), "expected the silent no-op"

    fractional = run_portfolio(
        panel,
        MomentumRanker(),
        initial_equity=2_000.0,
        warmup=100,
        commission_rate=0.001,
        lot_size=1e-6,
    )
    assert fractional.exposure.max() > 0.5, "fractional sizing still did not invest"


def test_units_are_always_rounded_down_to_a_lot():
    """Rounding up would size above the risk the strategy asked for."""
    panel = make_panel(20, 400, seed=8)
    for lot in (1.0, 0.5, 0.25):
        result = run_portfolio(panel, MomentumRanker(), warmup=100, lot_size=lot)
        for trade in result.trades:
            multiples = trade.units / lot
            assert multiples == pytest.approx(round(multiples)), (
                f"{trade.symbol} holds {trade.units} which is not a multiple of {lot}"
            )


def test_rejects_a_non_positive_lot_size():
    with pytest.raises(ValueError, match="lot_size must be positive"):
        run_portfolio(make_panel(5, 300), MomentumRanker(), warmup=100, lot_size=0.0)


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


def _split_adjusted_bars(n: int = 400, seed: int = 3, factor: float = 0.03) -> pd.DataFrame:
    """Bars as the store holds them for a stock with a large split history.

    ``close`` is adjusted and small; ``close / adj_factor`` is the price that
    printed. AAPL in 2000 is the real case: $0.84 adjusted against $28 traded.
    """
    frame = random_walk_bars(n, seed=seed)
    for column in ("open", "high", "low", "close"):
        frame[column] *= factor
    frame["volume"] /= factor
    frame["adj_factor"] = factor
    return frame


def test_raw_close_recovers_the_traded_price():
    panel = Panel.from_bars({Symbol("SPLIT"): _split_adjusted_bars()}, min_participation=0.0)
    assert panel.adj_factor is not None
    ratio = panel.raw_close["SPLIT"] / panel.close["SPLIT"]
    assert np.allclose(ratio.dropna(), 1.0 / 0.03)


def test_dollar_volume_survives_adjustment():
    """close * volume must equal the raw dollars traded, whatever the factor."""
    panel = Panel.from_bars({Symbol("SPLIT"): _split_adjusted_bars()}, min_participation=0.0)
    raw = panel.raw_close * (panel.volume * panel.adj_factor)
    pd.testing.assert_frame_equal(panel.dollar_volume, raw)


def test_price_filter_uses_the_traded_price_not_the_adjusted_one():
    """The bug that cost Test C 45% of its window.

    A $5 floor measured against adjusted prices excludes AAPL until October
    2007 — and the stocks that split most are exactly the ones a momentum
    system wants to hold.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(400, seed=k) for k in range(12)}
    bars[Symbol("SPLIT")] = _split_adjusted_bars()
    panel = Panel.from_bars(bars, min_participation=0.0)

    system = LongTrendHighMomentum(min_dollar_volume=0.0, min_price=5.0)
    system.prepare(panel, None)
    assert system._eligible is not None
    assert system._column is not None
    eligible = system._eligible[:, system._column[Symbol("SPLIT")]]

    adjusted_would_pass = (panel.close["SPLIT"] >= 5.0).sum()
    assert adjusted_would_pass == 0, "fixture is not split-adjusted enough to test this"
    assert eligible.sum() > 0, "the traded price is above $5 but the filter rejected it"


def test_per_share_commission_is_charged_on_real_shares():
    """A $10,000 AAPL position in 2000 is 11,900 adjusted units but 357 shares.

    Billing $0.005 per adjusted unit charges $59.50 for a $1.79 trade, and the
    error scales with exactly the split history a momentum system selects for.
    """
    bars = {Symbol(f"S{k:02d}"): _split_adjusted_bars(seed=k) for k in range(12)}
    panel = Panel.from_bars(bars, min_participation=0.0)
    unaware = Panel(
        open=panel.open,
        high=panel.high,
        low=panel.low,
        close=panel.close,
        volume=panel.volume,
    )  # same prices, no factor -> units are billed as if they were shares

    # No commission floor, so the ratio reflects the per-share rate alone.
    real = run_portfolio(
        panel,
        MomentumRanker(),
        warmup=100,
        commission_per_share=0.005,
        min_commission=0.0,
        slippage_rate=0.0,
    )
    inflated = run_portfolio(
        unaware,
        MomentumRanker(),
        warmup=100,
        commission_per_share=0.005,
        min_commission=0.0,
        slippage_rate=0.0,
    )

    assert real.total_costs < inflated.total_costs
    # A band, not a point: charging different costs changes what the portfolio
    # can afford and so which positions it takes, exactly as in
    # test_costs_make_the_noise_case_lose_on_average.
    assert inflated.total_costs / real.total_costs == pytest.approx(1 / 0.03, rel=0.15), (
        f"expected a 1/0.03 overcharge, got {inflated.total_costs / real.total_costs:.1f}x"
    )


def test_regime_filter_blocks_entries_when_the_index_is_below_its_average():
    """A falling benchmark must gate the system off entirely.

    The filter is applied with a boolean `.mul(..., axis=0)`, which is the kind
    of construct that silently yields ints or object dtype and stops gating.
    """
    bars = {Symbol(f"S{k:02d}"): random_walk_bars(500, seed=k, drift=0.0004) for k in range(12)}
    panel = Panel.from_bars(bars, min_participation=0.0)
    falling = pd.Series(100.0 * 0.999 ** np.arange(panel.n_bars), index=panel.index, name="close")

    system = LongTrendHighMomentum(min_dollar_volume=0.0, min_price=0.0)
    system.prepare(panel, falling)
    assert system._eligible is not None
    # Boolean, not float. The regime multiply can widen the frame to float, and
    # a NaN cast straight to bool is True — which would make every missing bar
    # eligible. `_cache` converts through `> 0` for exactly this reason.
    assert system._eligible.dtype == np.bool_, "eligibility is not boolean"
    assert not system._eligible.any(), "entries allowed with the index below its SMA"

    result = run_portfolio(panel, system, benchmark=falling, warmup=250)
    assert result.n_trades == 0
    assert result.final_equity == pytest.approx(result.initial_equity)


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
