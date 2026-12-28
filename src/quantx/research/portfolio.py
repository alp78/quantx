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

from collections.abc import Collection, Iterable
from dataclasses import dataclass, field
from typing import Protocol

import numpy as np
import pandas as pd

from quantx.research.panel import Panel
from quantx.strategies.targets import (
    Entry,
    Exit,
    PositionState,
    Quote,
    SizingRules,
    StopPolicy,
    evaluate_exits,
    plan_entries,
    ratchet_stops,
)
from quantx.types import Symbol

__all__ = ["PortfolioResult", "PortfolioStrategy", "run_portfolio"]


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
class _Book:
    """Backtest-only bookkeeping alongside a position's shared state.

    Kept separate from :class:`~quantx.strategies.targets.PositionState` on
    purpose: that class is exactly what a live process has to journal, and
    padding it with accounting the venue already tracks would mean persisting
    fields nobody reads back.
    """

    entry_time: pd.Timestamp
    costs: float = 0.0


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

    @property
    def entry_value(self) -> float:
        return abs(self.units) * self.entry_price

    @property
    def exit_value(self) -> float:
        return abs(self.units) * self.exit_price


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

    def quote(self, i: int, symbol: Symbol) -> Quote:
        """Bar ``i`` for one symbol, as the shared decision layer expects it.

        Built per symbol rather than per bar: a bar spans 15,000 columns, and
        only the ten held plus the ten ranked are ever asked about.
        """
        col = self.column[symbol]

        def price(field: np.ndarray) -> float:
            value = field[i, col]
            return float(value) if np.isfinite(value) and value > 0 else 0.0

        return Quote(
            open=price(self.open),
            high=price(self.high),
            low=price(self.low),
            close=price(self.close),
            is_final=i >= int(self.last_bar[col]),
        )

    def quotes(self, i: int, symbols: Iterable[Symbol]) -> dict[Symbol, Quote]:
        return {s: self.quote(i, s) for s in symbols if s in self.column}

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


def run_portfolio(  # noqa: PLR0915 — a five-phase event loop, documented as one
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
    stop_policy: StopPolicy = StopPolicy.RESTING,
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

    ``stop_policy`` selects whether the venue holds the stop or this process
    evaluates it — see :class:`~quantx.strategies.targets.StopPolicy`. It
    defaults to ``RESTING``, which is what whole-share equity trading supports;
    a venue that cannot hold a stop on the position size being traded must be
    backtested with ``EVALUATED`` or its drawdowns are fiction.

    Every decision this makes comes from :mod:`quantx.strategies.targets`, which
    is the same module the live cycle uses. That shared path is what
    ``tests/test_parity.py`` gates on.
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

    rules = SizingRules(
        max_positions=strategy.max_positions,
        risk_fraction=strategy.risk_fraction,
        max_position_fraction=strategy.max_position_fraction,
        trailing_stop_pct=strategy.trailing_stop_pct,
        lot_size=lot_size,
    )

    cash = initial_equity
    positions: dict[Symbol, PositionState] = {}
    books: dict[Symbol, _Book] = {}
    trades: list[PortfolioTrade] = []
    total_costs = 0.0
    pending_entries: list[Entry] = []
    pending_exits: list[Exit] = []

    equity_curve = np.empty(panel.n_bars, dtype=np.float64)
    exposure_curve = np.zeros(panel.n_bars, dtype=np.float64)

    def holdings_value(i: int) -> float:
        return sum(p.units * market.last_price(i, p.symbol) for p in positions.values())

    def close_out(symbol: Symbol, i: int, time: pd.Timestamp, price: float, reason: str) -> None:
        nonlocal cash, total_costs
        position, book = positions.pop(symbol), books.pop(symbol)
        trade, proceeds, cost = _settle_exit(
            position,
            book,
            market,
            i=i,
            time=time,
            price=price,
            reason=reason,
            slippage_rate=slippage_rate,
            fees=fees,
        )
        cash += proceeds
        total_costs += cost
        trades.append(trade)

    def execute_pending(i: int, time: pd.Timestamp) -> None:
        """Yesterday's decisions, executed at today's open.

        Deferred exits go first: they free both a slot and the cash a deferred
        entry may need, which is the order a real morning has.
        """
        nonlocal cash, total_costs
        for closing in pending_exits:
            if closing.symbol not in positions:
                continue
            quote = market.quote(i, closing.symbol)
            price = quote.open if quote.open > 0 else market.last_price(i, closing.symbol)
            close_out(closing.symbol, i, time, price, closing.reason)

        for entry in pending_entries:
            if entry.symbol in positions or len(positions) >= rules.max_positions:
                continue
            opened = _fill_entry(
                entry, i, market, cash=cash, slippage_rate=slippage_rate, fees=fees
            )
            if opened is None:
                continue
            position, spend, cost = opened
            cash -= spend
            total_costs += cost
            positions[entry.symbol] = position
            books[entry.symbol] = _Book(entry_time=time, costs=cost)

    def take_exits(i: int, time: pd.Timestamp) -> list[Exit]:
        """Close what the policy says to close; defer what it cannot price yet."""
        deferred: list[Exit] = []
        quotes = market.quotes(i, positions)
        for closing in evaluate_exits(positions, quotes, i, policy=stop_policy):
            if closing.price is not None:
                close_out(closing.symbol, i, time, closing.price, closing.reason)
            elif closing.reason == "delisted":
                # Nothing left to trade against, so the mark *is* the exit.
                close_out(
                    closing.symbol, i, time, market.last_price(i, closing.symbol), closing.reason
                )
            else:
                deferred.append(closing)
        return deferred

    for i in range(panel.n_bars):
        time = index[i]

        # -- 1. yesterday's decisions execute at today's open ---------------
        execute_pending(i, time)
        pending_exits = []
        pending_entries = []

        # -- 2. exits, per the stop policy ----------------------------------
        pending_exits = take_exits(i, time)

        # -- 3. ratchet trailing stops on today's close ---------------------
        positions = ratchet_stops(positions, market.quotes(i, positions), rules.trailing_stop_pct)

        # -- 4. mark to market ----------------------------------------------
        held = holdings_value(i)
        equity = cash + held
        equity_curve[i] = equity
        exposure_curve[i] = held / equity if equity > 0 else 0.0

        # -- 5. decide tomorrow's entries at today's close ------------------
        if i >= warmup and i + 1 < panel.n_bars:
            pending_entries = _plan_next(
                strategy,
                market,
                i,
                positions,
                equity=equity,
                cash=cash,
                rules=rules,
                # A position decided out this bar no longer holds a slot: its
                # sell and the replacement buy are submitted together.
                exiting={closing.symbol for closing in pending_exits},
            )

    return PortfolioResult(
        equity=pd.Series(equity_curve, index=index, name="equity"),
        exposure=pd.Series(exposure_curve, index=index, name="exposure"),
        trades=trades,
        total_costs=total_costs,
        initial_equity=initial_equity,
    )


def _plan_next(
    strategy: PortfolioStrategy,
    market: _Market,
    i: int,
    positions: dict[Symbol, PositionState],
    *,
    equity: float,
    cash: float,
    rules: SizingRules,
    exiting: Collection[Symbol] = (),
) -> list[Entry]:
    """Rank, stop, and size tomorrow's entries using only bar ``i``'s close."""
    ranked = strategy.ranked_candidates(i)
    candidates = market.quotes(i, ranked)
    stops = {
        symbol: strategy.initial_stop(symbol, i, quote.close)
        for symbol, quote in candidates.items()
        if quote.close > 0
    }
    return plan_entries(
        ranked,
        positions,
        candidates,
        stops,
        equity=equity,
        cash=cash,
        rules=rules,
        exiting=exiting,
    )


def _fill_entry(
    entry: Entry,
    i: int,
    market: _Market,
    *,
    cash: float,
    slippage_rate: float,
    fees: dict[str, float],
) -> tuple[PositionState, float, float] | None:
    """Execute a planned entry at bar ``i``'s open.

    The *quantity* was fixed last night by ``plan_entries``; only the price is
    discovered here. That split is the whole point of the bridge: a live process
    has to name a quantity before the open exists, so a backtest that sizes from
    the open is measuring a system nobody can trade.
    """
    price = market.open[i, market.column[entry.symbol]]
    if not np.isfinite(price) or price <= 0:
        return None

    fill = float(price) * (1.0 + slippage_rate)
    commission = _costs_for(
        entry.units * fill, market.shares(i, market.column[entry.symbol], entry.units), **fees
    )
    cost = commission + entry.units * float(price) * slippage_rate
    spend = entry.units * fill + commission
    if cash < spend:
        return None

    position = PositionState(
        symbol=entry.symbol,
        units=entry.units,
        entry_price=float(price),
        entry_bar=i,
        stop=entry.stop,
        high_water=float(price),
    )
    return position, spend, cost


def _settle_exit(
    position: PositionState,
    book: _Book,
    market: _Market,
    *,
    i: int,
    time: pd.Timestamp,
    price: float,
    reason: str,
    slippage_rate: float,
    fees: dict[str, float],
) -> tuple[PortfolioTrade, float, float]:
    """Book the accounting for a decided exit. The decision was made elsewhere."""
    col = market.column[position.symbol]
    commission = _costs_for(position.units * price, market.shares(i, col, position.units), **fees)
    cost = commission + position.units * price * slippage_rate
    proceeds = position.units * price * (1.0 - slippage_rate) - commission

    gross = (price - position.entry_price) * position.units
    trade = PortfolioTrade(
        symbol=position.symbol,
        entry_time=book.entry_time,
        exit_time=time,
        entry_bar=position.entry_bar,
        exit_bar=i,
        entry_price=position.entry_price,
        exit_price=price,
        units=position.units,
        costs=book.costs + cost,
        pnl=gross - book.costs - cost,
        exit_reason=reason,
    )
    return trade, proceeds, cost
