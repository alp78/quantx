"""Crypto port tests.

The cross-sectional volatility quantile is the one genuinely new mechanism here,
and it is the kind that leaks: a threshold computed over the wrong axis, or over
the whole frame instead of one bar, would let tomorrow decide what was eligible
today. That gets its own look-ahead test rather than a shape assertion.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant.research.panel import Panel
from quant.research.portfolio import run_portfolio
from quant.research.synthetic import random_walk_bars
from quant.strategies.crypto import BINANCE_TAKER_FEE, CRYPTO_LOT_SIZE, CryptoTrendLowVolatility
from quant.strategies.indicators import index_above_sma
from quant.types import Symbol


def crypto_bars(
    n_symbols: int = 24, n_bars: int = 700, seed: int = 0
) -> dict[Symbol, pd.DataFrame]:
    """Coin-like series: high volatility, wide price range, always trading."""
    bars = {}
    for k in range(n_symbols):
        frame = random_walk_bars(n_bars, seed=seed * 100 + k, drift=0.0002, volatility=0.05)
        frame[["open", "high", "low", "close"]] *= 10.0 ** (k % 5 - 2)  # $0.01 to $1000
        frame["volume"] = 1e9 / frame["close"]  # ~$1bn/day, comfortably liquid
        bars[Symbol(f"C{k:02d}/USDT")] = frame
    return bars


def crypto_panel(n_symbols: int = 24, n_bars: int = 700, seed: int = 0, **kw: object) -> Panel:
    return Panel.from_bars(crypto_bars(n_symbols, n_bars, seed), min_participation=0.0, **kw)  # type: ignore[arg-type]


def rising(index: pd.DatetimeIndex) -> pd.Series:
    return pd.Series(100.0 * 1.001 ** np.arange(len(index)), index=index, name="close")


# -- the new mechanism ------------------------------------------------------


def test_volatility_quantile_does_not_look_ahead():
    """Eligibility at bar i must not change when bars after i change.

    ``quantile(axis=1)`` is per-row and so cannot leak, but the axis is a single
    character and getting it wrong would compute one threshold from the whole
    history — silently selecting the coins that turn out calm later.

    Scrubbing is off on both panels. It is a data-cleaning pass that reads the
    whole series by design — a discontinuity at bar 450 legitimately blanks the
    segment before it — and leaving it on would test the scrubber rather than
    the quantile.
    """
    bars = crypto_bars()
    panel = Panel.from_bars(bars, min_participation=0.0, scrub=False)
    benchmark = rising(panel.index)

    system = CryptoTrendLowVolatility()
    system.prepare(panel, benchmark)
    assert system._eligible is not None
    before = system._eligible.iloc[:400].copy()

    # Rewrite the future beyond recognition, keep the past byte-identical.
    tampered = {s: f.copy() for s, f in bars.items()}
    for frame in tampered.values():
        frame.iloc[450:] *= 50.0

    later = CryptoTrendLowVolatility()
    later.prepare(Panel.from_bars(tampered, min_participation=0.0, scrub=False), benchmark)
    assert later._eligible is not None
    pd.testing.assert_frame_equal(before, later._eligible.iloc[:400])


def test_volatility_filter_keeps_roughly_the_calm_half():
    panel = crypto_panel()
    system = CryptoTrendLowVolatility(volatility_quantile=0.5)
    system.prepare(panel, rising(panel.index))
    assert system._eligible is not None

    eligible = system._eligible.iloc[-1]
    assert 0 < int(eligible.sum()) <= panel.n_symbols // 2 + 1


def test_a_tighter_quantile_admits_fewer_coins():
    panel = crypto_panel()
    counts = []
    for q in (0.25, 0.5, 0.9):
        system = CryptoTrendLowVolatility(volatility_quantile=q)
        system.prepare(panel, rising(panel.index))
        assert system._eligible is not None
        counts.append(int(system._eligible.to_numpy().sum()))
    assert counts[0] <= counts[1] <= counts[2], f"not monotonic in the quantile: {counts}"


# -- the regime benchmark ---------------------------------------------------


def test_a_short_benchmark_is_rejected_rather_than_silently_gating_the_system_off():
    """The bug this caught: a stale BTC file covering one year of a nine-year
    window left the regime filter on for 9.4% of bars, and the system read as
    "no setups" instead of as broken."""
    panel = crypto_panel(n_bars=700)
    late = rising(panel.index).iloc[600:]

    with pytest.raises(ValueError, match="benchmark starts"):
        index_above_sma(late, panel, 200)


def test_a_benchmark_that_stops_early_is_rejected():
    """Forward-filling past the end is worse than a gap: it looks like data."""
    panel = crypto_panel(n_bars=700)
    truncated = rising(panel.index).iloc[:400]

    with pytest.raises(ValueError, match="benchmark ends"):
        index_above_sma(truncated, panel, 200)


def test_an_empty_benchmark_is_rejected():
    panel = crypto_panel(n_bars=400)
    empty = pd.Series(np.nan, index=panel.index, dtype="float64")
    with pytest.raises(ValueError, match="no observations"):
        index_above_sma(empty, panel, 200)


def test_no_benchmark_remains_inert_rather_than_raising():
    """Explicitly passing None is a documented choice, not a mistake."""
    panel = crypto_panel(n_bars=400)
    assert bool(index_above_sma(None, panel, 200).all())


# -- venue mechanics --------------------------------------------------------


def test_the_system_trades_a_thousand_dollar_coin_at_a_two_hundred_dollar_account():
    """The whole point of ``lot_size``: $200 cannot buy a whole unit of anything
    expensive, and whole-lot rounding would silently trade nothing."""
    panel = crypto_panel()
    result = run_portfolio(
        panel,
        CryptoTrendLowVolatility(),
        benchmark=rising(panel.index),
        initial_equity=200.0,
        commission_rate=BINANCE_TAKER_FEE,
        commission_per_share=0.0,
        min_commission=0.0,
        slippage_rate=0.001,
        warmup=250,
        lot_size=CRYPTO_LOT_SIZE,
    )
    assert result.n_trades > 0, "no trade opened at a realistic account size"
    assert result.equity.notna().all()
    assert (result.equity > 0).all()


def test_percentage_commission_scales_with_position_value():
    panel = crypto_panel()
    benchmark = rising(panel.index)
    cheap, dear = (
        run_portfolio(
            panel,
            CryptoTrendLowVolatility(),
            benchmark=benchmark,
            initial_equity=10_000.0,
            commission_rate=rate,
            commission_per_share=0.0,
            min_commission=0.0,
            slippage_rate=0.0,
            warmup=250,
            lot_size=CRYPTO_LOT_SIZE,
        )
        for rate in (0.001, 0.004)
    )
    assert dear.total_costs > cheap.total_costs
