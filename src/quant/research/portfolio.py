"""Portfolio backtest engine.

The single-asset engine takes a precomputed weight series. Bensdorp's systems
cannot be expressed that way: each position carries its own **stateful stops** —
an initial stop some multiple of ATR below the fill, plus a percentage trailing
stop that ratchets up with the position's high-water mark. Whether a position
exits on a given bar depends on that position's own history, not on anything
computable from the panel in advance.

So this is a genuine event loop.

**Ordering within a bar**, which is where look-ahead creeps into portfolio
backtests:

1. **Exits first**, checked against bar *i*'s low. A gap through the stop fills
   at the open, not at the stop price — assuming otherwise is the single most
   common way to flatter a trend system's drawdown.
2. Trailing stops ratchet on bar *i*'s close.
3. Entries are *decided* at bar *i*'s close and **filled at bar i+1's open**,
   the same contract the single-asset engine enforces.

A strategy therefore never sees a price it could not have seen, and never fills
at one it could not have got.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

import numpy as np
import pandas as pd

from quant.research.panel import Panel
from quant.risk.sizing import position_size
from quant.types import Symbol

__all__ = ["PortfolioResult", "PortfolioStrategy", "Position", "run_portfolio"]


class PortfolioStrategy(Protocol):
    """A cross-sectional system.

    ``prepare`` precomputes indicators once over the whole panel — that is safe
    because every indicator here is backward-looking, and the engine controls
    which bar each is *read* on.
    """

    @property
    def name(self) -> str: ...

    @property
    def max_positions(self) -> int: ...

    @property
    def risk_fraction(self) -> float: ...

    @property
    def max_position_fraction(self) -> float: ...

    @property
    def trailing_stop_pct(self) -> float: ...

    def prepare(self, panel: Panel, benchmark: pd.Series | None) -> None:
        """Precompute indicators for this panel."""
        ...

    def ranked_candidates(self, i: int) -> list[Symbol]:
        """Symbols passing filter and setup at the close of bar ``i``, best first."""
        ...

    def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
        """Stop price for a position entered at ``fill_price``."""
        ...


@dataclass(slots=True)
class Position:
    symbol: Symbol
    units: float
    entry_price: float
    entry_time: pd.Timestamp
    entry_bar: int
    stop: float
    high_water: float
    costs: float = 0.0

    def update_trailing(self, close: float, trailing_pct: float) -> None:
        """Ratchet the stop upward. It never moves down."""
        self.high_water = max(self.high_water, close)
        if trailing_pct > 0:
            trailed = self.high_water * (1.0 - trailing_pct)
            self.stop = max(self.stop, trailed)


@dataclass(frozen=True, slots=True)
class PortfolioTrade:
    symbol: Symbol
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    entry_bar: int
    exit_bar: int
    entry_price: float
    exit_price: float
    units: float
    costs: float
    pnl: float
    exit_reason: str

    @property
    def is_win(self) -> bool:
        return self.pnl > 0

    @property
    def bars_held(self) -> int:
        """Trading bars, not calendar days.

        Published "average hold" figures are bar counts — Bensdorp's 213 for
        System 1 is 213 sessions, roughly 300 calendar days. Reporting a
        timedelta against that overstates the hold by about 40%.
        """
        return self.exit_bar - self.entry_bar

    @property
    def days_held(self) -> pd.Timedelta:
        return self.exit_time - self.entry_time


@dataclass(slots=True)
class PortfolioResult:
    equity: pd.Series
    exposure: pd.Series
    trades: list[PortfolioTrade] = field(default_factory=list)
    total_costs: float = 0.0
    initial_equity: float = 0.0

    @property
    def returns(self) -> pd.Series:
        return self.equity.pct_change().fillna(0.0)

    @property
    def final_equity(self) -> float:
        return float(self.equity.iloc[-1])

    @property
    def total_return(self) -> float:
        if self.initial_equity <= 0:
            return 0.0
        return self.final_equity / self.initial_equity - 1.0

    @property
    def n_trades(self) -> int:
        return len(self.trades)

    @property
    def avg_bars_held(self) -> float:
        if not self.trades:
            return 0.0
        return float(np.mean([t.bars_held for t in self.trades]))

    @property
    def avg_days_held(self) -> float:
        """Calendar days, roughly 1.45x the bar count. Reported alongside
        ``avg_bars_held`` because published hold figures rarely state which."""
        if not self.trades:
            return 0.0
        return float(np.mean([t.days_held.days for t in self.trades]))

    @property
    def exit_reasons(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for trade in self.trades:
            counts[trade.exit_reason] = counts.get(trade.exit_reason, 0) + 1
        return counts

    def __str__(self) -> str:
        return (
            f"{self.total_return:+.2%} over {len(self.equity)} bars, "
            f"{self.n_trades} trades, avg hold {self.avg_bars_held:.0f} bars"
        )


@dataclass(slots=True)
class _Market:
    """Panel fields as numpy arrays, with a symbol -> column map.

    The event loop touches individual scalars many millions of times over a
    real universe, where pandas indexing dominates the runtime.
    """

    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    column: dict[Symbol, int]
    last_bar: np.ndarray
    """Index of each symbol's final finite close — where it genuinely stops."""
    factor: np.ndarray
    """Adjustment factor; ``units * factor`` is the real share count."""

    def shares(self, i: int, col: int, units: float) -> float:
        f = self.factor[i, col]
        return units * float(f) if np.isfinite(f) and f > 0 else units

    @classmethod
    def of(cls, panel: Panel) -> _Market:
        close = panel.close.to_numpy(dtype=np.float64)
        # Zero is finite and passes every isfinite guard, so a 0.00 print would
        # otherwise read as a real last-traded price. It is not one.
        finite = np.isfinite(close) & (close > 0)
        # argmax on the reversed mask finds the last True; symbols with no
        # finite bar at all get -1, so nothing is ever treated as still listed.
        reversed_first = np.argmax(finite[::-1], axis=0)
        last_bar = np.where(finite.any(axis=0), len(close) - 1 - reversed_first, -1)
        return cls(
            open=panel.open.to_numpy(dtype=np.float64),
            high=panel.high.to_numpy(dtype=np.float64),
            low=panel.low.to_numpy(dtype=np.float64),
            close=close,
            column={Symbol(s): k for k, s in enumerate(panel.close.columns)},
            last_bar=last_bar,
            factor=(
                np.ones_like(close)
                if panel.adj_factor is None
                else panel.adj_factor.to_numpy(dtype=np.float64)
            ),
        )

    def last_price(self, i: int, symbol: Symbol) -> float:
        """Most recent finite close at or before bar ``i``.

        A delisted symbol is NaN from its final bar onward, but an open position
        still has to be marked until it is liquidated.
        """
        col = self.column[symbol]
        value = self.close[i, col]
        if np.isfinite(value) and value > 0:
            return float(value)
        history = self.close[: i + 1, col]
        finite = np.flatnonzero(np.isfinite(history) & (history > 0))
        return float(history[finite[-1]]) if finite.size else 0.0


def _costs_for(
    value: float,
    shares: float,
    *,
    commission_rate: float,
    commission_per_share: float,
    min_commission: float,
) -> float:
    """``shares`` is the real share count, which is not the position's units.

    The engine works in adjusted prices, so its unit count is inflated by the
    split factor: a $10,000 position in AAPL in 2000 is 11,900 adjusted units
    but 357 real shares. Charging $0.005 per adjusted unit bills $59.50 for a
    trade that cost $1.79 — an error that grows with exactly the split history a
    momentum system selects for. Percentage commission is unaffected, since the
    position's *value* is the same either way.
    """
    if commission_rate > 0:
        return abs(value) * commission_rate
    return max(min_commission, abs(shares) * commission_per_share)


def run_portfolio(
    panel: Panel,
    strategy: PortfolioStrategy,
    *,
    benchmark: pd.Series | None = None,
    initial_equity: float = 100_000.0,
    commission_rate: float = 0.0,
    commission_per_share: float = 0.005,
    min_commission: float = 1.0,
    slippage_rate: float = 0.0005,
    warmup: int = 200,
    lot_size: float = 1.0,
) -> PortfolioResult:
    """Run a cross-sectional system over a panel.

    Commission defaults follow Bensdorp's stated assumption: $0.005 per share
    with a $1.00 minimum, which is Interactive Brokers' tiered structure. Set
    ``commission_rate`` instead for a percentage venue such as a crypto exchange.

    ``lot_size`` is the smallest tradeable increment. 1.0 means whole shares,
    which is right for equities and **silently fatal for crypto**: a $20 slot in
    a $50,000 coin is 0.0004 units, which floors to zero, so the engine places
    no trade at all and returns a flat equity curve rather than an error. Pass
    something like ``1e-6`` for a venue that trades fractions.
    """
    if panel.n_bars <= warmup:
        raise ValueError(f"panel has {panel.n_bars} bars, needs more than warmup={warmup}")
    if initial_equity <= 0:
        raise ValueError(f"initial_equity must be positive, got {initial_equity}")
    if lot_size <= 0:
        raise ValueError(f"lot_size must be positive, got {lot_size}")

    strategy.prepare(panel, benchmark)
    market = _Market.of(panel)
    index = panel.index

    fees = {
        "commission_rate": commission_rate,
        "commission_per_share": commission_per_share,
        "min_commission": min_commission,
    }

    cash = initial_equity
    positions: dict[Symbol, Position] = {}
    trades: list[PortfolioTrade] = []
    total_costs = 0.0
    pending: list[Symbol] = []

    equity_curve = np.empty(panel.n_bars, dtype=np.float64)
    exposure_curve = np.zeros(panel.n_bars, dtype=np.float64)

    def holdings_value(i: int) -> float:
        return sum(p.units * market.last_price(i, p.symbol) for p in positions.values())

    for i in range(panel.n_bars):
        time = index[i]

        # -- 1. fill yesterday's decisions at today's open -----------------
        for symbol in pending:
            if symbol in positions or len(positions) >= strategy.max_positions:
                continue
            opened = _try_enter(
                symbol,
                i,
                time,
                market,
                strategy,
                equity=cash + holdings_value(i),
                cash=cash,
                slippage_rate=slippage_rate,
                fees=fees,
                lot_size=lot_size,
            )
            if opened is not None:
                position, spend, cost = opened
                cash -= spend
                total_costs += cost
                positions[symbol] = position
        pending = []

        # -- 2. exits, checked against today's low -------------------------
        for symbol in list(positions):
            closed = _try_exit(
                positions[symbol],
                i,
                time,
                market,
                strategy,
                slippage_rate=slippage_rate,
                fees=fees,
            )
            if closed is not None:
                trade, proceeds, cost = closed
                cash += proceeds
                total_costs += cost
                trades.append(trade)
                del positions[symbol]

        # -- 3. mark to market ---------------------------------------------
        held = holdings_value(i)
        equity = cash + held
        equity_curve[i] = equity
        exposure_curve[i] = held / equity if equity > 0 else 0.0

        # -- 4. decide tomorrow's entries at today's close -----------------
        free_slots = strategy.max_positions - len(positions)
        if free_slots > 0 and i >= warmup and i + 1 < panel.n_bars:
            pending = [s for s in strategy.ranked_candidates(i) if s not in positions][:free_slots]

    return PortfolioResult(
        equity=pd.Series(equity_curve, index=index, name="equity"),
        exposure=pd.Series(exposure_curve, index=index, name="exposure"),
        trades=trades,
        total_costs=total_costs,
        initial_equity=initial_equity,
    )


def _try_enter(
    symbol: Symbol,
    i: int,
    time: pd.Timestamp,
    market: _Market,
    strategy: PortfolioStrategy,
    *,
    equity: float,
    cash: float,
    slippage_rate: float,
    fees: dict[str, float],
    lot_size: float = 1.0,
) -> tuple[Position, float, float] | None:
    """Open a position at bar ``i``'s open. Returns (position, cash spent, costs)."""
    price = market.open[i, market.column[symbol]]
    if not np.isfinite(price) or price <= 0:
        return None

    stop = strategy.initial_stop(symbol, i, float(price))
    # A stop at or below zero means the ATR multiple exceeds the entire share
    # price — the position cannot be risk-sized at all, so skip it. Synthetic
    # random walks never produce this; distressed real stocks do, routinely.
    if not np.isfinite(stop) or stop <= 0 or stop >= price:
        return None

    raw_units = position_size(
        equity=equity,
        entry_price=float(price),
        stop_price=float(stop),
        risk_fraction=strategy.risk_fraction,
        max_position_fraction=strategy.max_position_fraction,
    )
    # Round down to a whole lot. Never round up: that would size above the risk
    # the strategy asked for, which is the one direction that must not happen
    # silently.
    units = float(np.floor(raw_units / lot_size) * lot_size)
    if units < lot_size:
        return None

    fill = float(price) * (1.0 + slippage_rate)
    commission = _costs_for(units * fill, market.shares(i, market.column[symbol], units), **fees)
    cost = commission + units * float(price) * slippage_rate
    spend = units * fill + commission
    if cash < spend:
        return None

    position = Position(
        symbol=symbol,
        units=units,
        entry_price=float(price),
        entry_time=time,
        entry_bar=i,
        stop=float(stop),
        high_water=float(price),
        costs=cost,
    )
    return position, spend, cost


def _try_exit(
    position: Position,
    i: int,
    time: pd.Timestamp,
    market: _Market,
    strategy: PortfolioStrategy,
    *,
    slippage_rate: float,
    fees: dict[str, float],
) -> tuple[PortfolioTrade, float, float] | None:
    """Close a position if delisted or stopped. Returns (trade, proceeds, costs)."""
    col = market.column[position.symbol]
    close = market.close[i, col]

    if not (np.isfinite(close) and close > 0):
        # A missing bar is only a delisting if the symbol never trades again.
        # Otherwise it is a halt or a hole in the vendor's history, and the
        # position rides through it — 25% of this universe has such gaps, and
        # liquidating on each one turns a trend system into a day-trading one.
        if i < market.last_bar[col]:
            return None
        exit_price = market.last_price(i, position.symbol)
        reason = "delisted"
    else:
        # "The day after entering the trade, place a stop-loss below the
        # execution price of five times the ATR" — Bensdorp, System 1. The stop
        # is not resting on the entry bar, so a position cannot be stopped out
        # on the day it is opened.
        low = market.low[i, col]
        resting = i > position.entry_bar
        if not (resting and np.isfinite(low) and low > 0 and low <= position.stop):
            position.update_trailing(float(close), strategy.trailing_stop_pct)
            return None
        # A gap through the stop fills at the open, not at the stop price.
        open_ = market.open[i, col]
        valid_open = np.isfinite(open_) and open_ > 0
        exit_price = min(float(open_), position.stop) if valid_open else position.stop
        reason = "stop"

    commission = _costs_for(
        position.units * exit_price, market.shares(i, col, position.units), **fees
    )
    cost = commission + position.units * exit_price * slippage_rate
    proceeds = position.units * exit_price * (1.0 - slippage_rate) - commission

    gross = (exit_price - position.entry_price) * position.units
    trade = PortfolioTrade(
        symbol=position.symbol,
        entry_time=position.entry_time,
        exit_time=time,
        entry_bar=position.entry_bar,
        exit_bar=i,
        entry_price=position.entry_price,
        exit_price=exit_price,
        units=position.units,
        costs=position.costs + cost,
        pnl=gross - position.costs - cost,
        exit_reason=reason,
    )
    return trade, proceeds, cost
