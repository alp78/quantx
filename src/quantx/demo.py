"""A synthetic market and a simulated account, for looking at the dashboard.

    quantx web --demo

A fresh clone has no broker account, no data subscription and no history, so
every page of the dashboard would open empty. This builds something to look at:
an invented universe, three years of daily bars for it, and nineteen months of
the nightly cycle run against those bars.

**Everything here is made up.** The tickers are invented and any resemblance to
a listed symbol is coincidental; the prices come from a seeded random walk; no
order was ever sent anywhere. The dataset records ``venue = "demo"``, and the
dashboard shows a "Demo data" badge for as long as that is what it is reading.

What is *not* made up is the bookkeeping. The simulation follows the traded
system's own rules — eligibility above the 200-day average and inside the
volatility band, lowest RSI first, a stop 1.5 x ATR below the fill, a trailing
stop that only moves up, decisions at the close and fills at the next open —
using the same indicator functions the strategy calls. Orders, fills and equity
go into a real :class:`~quantx.execution.journal.OrderJournal` schema; execution
cost, closed trades and excursions come out of the real
:class:`~quantx.ops.metrics.MetricsStore` and the real FIFO matcher. So a number
on the page is derived the way it would be for a real account, which is what
makes the demo worth reading rather than merely pretty.

It is a simulator and not the live planner: sizing is simplified, there is no
kill-switch action, and the synthetic market trades every weekday with no
holidays. It demonstrates the dashboard, and says nothing about the strategy.

**It only ever writes inside the directory it is given**, refuses a directory
it did not create, and on a rebuild removes two folders with names of its own
and nothing else: see :func:`_refuse`.
"""

from __future__ import annotations

import shutil
import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from loguru import logger

from quantx.ai.recommend import Recommendation
from quantx.ai.recommend import facts as measure
from quantx.ai.recommend import save as save_recommendation
from quantx.config import settings
from quantx.data.store import BarStore
from quantx.execution.ids import client_order_id
from quantx.execution.journal import OrderJournal
from quantx.ops.metrics import (
    CycleMetrics,
    ExitReasonRow,
    MetricsStore,
    PositionMetric,
    ShortfallRow,
)
from quantx.ops.trades import closed_trades
from quantx.picks import PickBook
from quantx.research.panel import Panel
from quantx.research.runs import RunStore
from quantx.research.synthetic import ou_process
from quantx.strategies.bensdorp import LongTrendLowVolatility
from quantx.strategies.indicators import atr_frame, historic_volatility, rsi_frame, sma
from quantx.strategies.targets import EntryFunnel
from quantx.types import ADJ_FACTOR, OrderSide, Symbol, Timeframe

__all__ = ["DEMO_VENUE", "DemoPaths", "build_demo"]

#: What the demo records as its venue. The dashboard keys its "Demo data" badge
#: off this, so a real journal can never be mistaken for the demo or the
#: reverse.
DEMO_VENUE = "demo"

#: The same string the live cycle records for System 4 (``--system`` default).
_SYSTEM = "system4"

#: Written into a directory this module created, so a rebuild can tell its own
#: directory from somebody else's.
_MARKER = ".quantx-demo"

#: The only two things a rebuild ever removes. Deliberately *not* ``state`` and
#: ``data``: those are the names of the real directories, and a demo that
#: deleted folders by those names would be one wrong path away from the journal.
_STATE = "demo-state"
_DATA = "demo-data"

_TICKERS = (
    "AVIX", "BRYX", "CALD", "DELQ", "DWEN", "ELVO", "FYRO", "GRUV", "HYLO", "IXEL",
    "JORV", "KYTO", "LOMU", "MORV", "MYZO", "NUVI", "OKSA", "PRYM", "QUOR", "RYZO",
    "SYLO", "TUVA", "UMBR", "VYNO", "WEXL", "XOLA", "YUGO", "ZENT",
)  # fmt: skip

_BARS = 780  # about three years of weekdays
_CYCLES = 400  # about nineteen months of nightly runs
_START_EQUITY = 10_000.0
_SLOTS = 10
_RISK_PER_TRADE = 0.02
_POSITION_CAP = 0.10
_MIN_NOTIONAL = 1.0
_TRAILING = 0.20


@dataclass(frozen=True, slots=True)
class DemoPaths:
    """Where the pieces of a built demo live. Pass these to ``create_app``."""

    root: Path
    journal: Path
    metrics: Path
    runs: Path
    parquet: Path


@dataclass(slots=True)
class _Held:
    units: float
    entry_price: float
    entry_bar: int
    stop: float
    high_water: float


@dataclass(slots=True)
class _Order:
    """One decision, from the close it was made on to the open it filled at."""

    order_id: str
    cycle_id: str
    symbol: str
    side: OrderSide
    units: float
    planned: float
    decided_at: datetime
    reason: str
    atr: float = 0.0
    fill: float | None = None
    filled_at: datetime | None = None


@dataclass(slots=True)
class _Simulation:
    cash: float = _START_EQUITY
    orders: list[_Order] = field(default_factory=list[_Order])
    pending: list[_Order] = field(default_factory=list[_Order])
    book: dict[str, _Held] = field(default_factory=dict[str, _Held])
    last_ran_at: datetime | None = None


# -- the market ---------------------------------------------------------------


def _calendar(today: date) -> pd.DatetimeIndex:
    """Weekdays, ending on the last one *before* ``today``.

    Before, not on: the cycle runs late in the evening, so "last night's run" is
    yesterday's session. Anchoring to today would put the newest cycle in the
    future for most of the day, and the page would say it ran in minus six hours.
    """
    end = pd.Timestamp(today, tz="UTC") - pd.Timedelta(days=1)
    return pd.bdate_range(end=end, periods=_BARS, tz="UTC", name="timestamp")


def _bars(rng: np.random.Generator, calendar: pd.DatetimeIndex) -> dict[str, pd.DataFrame]:
    """A panel of random walks with characters.

    Pure noise would give a trend system nothing to hold and the dashboard
    nothing to show, so each symbol is given a temperament — a riser, a fader, a
    chopper, a late starter — and the whole market shares one factor with a
    scripted sell-off in it. The sell-off is what puts a drawdown on the equity
    curve; a demo account that only ever goes up would be advertising.
    """
    n = len(calendar)
    market = rng.normal(0.00022, 0.0055, n)
    dip = n - 96
    market[dip : dip + 13] -= 0.0062  # roughly eight percent off in under three weeks
    market[dip + 13 : dip + 40] += 0.0024  # and most of it back

    frames: dict[str, pd.DataFrame] = {}
    for i, ticker in enumerate(_TICKERS):
        kind = ("riser", "fader", "riser", "chopper", "fader", "late", "riser")[i % 7]
        drift = np.full(n, 0.0)
        if kind == "riser":
            drift[:] = rng.uniform(0.0003, 0.0008)
        elif kind == "fader":
            # Runs hard, then rolls over somewhere inside the traded window: these
            # are the trades that close as winners on a trailing stop.
            turn = n - int(rng.integers(40, 330))
            drift[:turn] = rng.uniform(0.0010, 0.0017)
            drift[turn:] = -rng.uniform(0.0015, 0.0028)
        elif kind == "late":
            turn = n - int(rng.integers(120, 300))
            drift[:turn] = rng.uniform(-0.0002, 0.0002)
            drift[turn:] = rng.uniform(0.0009, 0.0015)
        beta = rng.uniform(0.6, 1.25)
        sigma = rng.uniform(0.0045, 0.0095)
        # Pullbacks that recover. The system buys the most oversold name in an
        # uptrend, which is a bet that a dip inside a trend reverts; on a pure
        # random walk that bet has no edge, every entry is stopped within days,
        # and the trades page shows a system the real one does not resemble.
        swing = ou_process(n, half_life=6.0, amplitude=0.018, rng=rng)
        steps = drift + beta * market + rng.normal(0.0, sigma, n) + np.diff(swing, prepend=swing[0])
        close = float(rng.uniform(18.0, 260.0)) * np.exp(np.cumsum(steps))

        previous = np.concatenate(([close[0]], close[:-1]))
        open_ = previous * np.exp(rng.normal(0.0, 0.0032, n))
        top = np.maximum(open_, close) * (1.0 + np.abs(rng.normal(0.0, 0.0042, n)))
        bottom = np.minimum(open_, close) * (1.0 - np.abs(rng.normal(0.0, 0.0042, n)))
        dollars = rng.lognormal(np.log(rng.uniform(1.4e8, 7.0e8)), 0.28, n)
        dollars *= 1.0 + 9.0 * np.abs(steps)  # volume turns up on the big days

        frame = pd.DataFrame(
            {
                "open": np.round(open_, 2),
                "high": np.round(top, 2),
                "low": np.round(bottom, 2),
                "close": np.round(close, 2),
                "volume": np.round(dollars / close),
                ADJ_FACTOR: 1.0,
            },
            index=calendar,
        )
        # Rounding to cents can leave a high a cent under the body it brackets.
        frame["high"] = frame[["open", "high", "close"]].max(axis=1)
        frame["low"] = frame[["open", "low", "close"]].min(axis=1)
        frames[f"{ticker}.US"] = frame
    return frames


# -- the account --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Market:
    """The panel as arrays, with the strategy's own indicators beside it."""

    symbols: list[str]
    column: dict[str, int]
    opens: np.ndarray[Any, Any]
    closes: np.ndarray[Any, Any]
    trend: np.ndarray[Any, Any]
    rsi: np.ndarray[Any, Any]
    atr: np.ndarray[Any, Any]
    vol: np.ndarray[Any, Any]
    market_up: np.ndarray[Any, Any]
    delisted: dict[str, int]
    """Symbol -> the last bar it trades on."""

    def close(self, t: int, symbol: str) -> float:
        return float(self.closes[t, self.column[symbol]])

    def trades_on(self, t: int, symbol: str) -> bool:
        return self.delisted.get(symbol, len(self.closes)) >= t


@dataclass(slots=True)
class _Recorder:
    """Where a recorded run puts what it sees. A rehearsal has none."""

    store: MetricsStore
    equity_rows: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    cycle_rows: list[tuple[str, str, str, str]] = field(
        default_factory=list[tuple[str, str, str, str]]
    )


@dataclass(slots=True)
class _Night:
    """One cycle's clock and its decisions."""

    t: int
    cycle_id: str
    ran_at: datetime
    opened_at: datetime
    duration_ms: int
    settled: dict[str, tuple[Decimal, datetime]] = field(
        default_factory=dict[str, tuple[Decimal, datetime]]
    )
    exits: list[_Order] = field(default_factory=list[_Order])
    entries: list[_Order] = field(default_factory=list[_Order])
    reasons: list[ExitReasonRow] = field(default_factory=list[ExitReasonRow])
    funnel: EntryFunnel = field(default_factory=EntryFunnel)


def _market(frames: dict[str, pd.DataFrame], delisted: dict[str, int]) -> _Market:
    strategy = LongTrendLowVolatility()
    symbols = list(frames)
    close = pd.DataFrame({s: frames[s]["close"] for s in symbols})
    panel = Panel(
        open=pd.DataFrame({s: frames[s]["open"] for s in symbols}),
        high=pd.DataFrame({s: frames[s]["high"] for s in symbols}),
        low=pd.DataFrame({s: frames[s]["low"] for s in symbols}),
        close=close,
        volume=pd.DataFrame({s: frames[s]["volume"] for s in symbols}),
    )
    index = (close / close.iloc[0]).mean(axis=1)
    # The strategy's own functions, so the gates the Inspect page draws for a
    # symbol are the gates this simulation actually applied to it.
    return _Market(
        symbols=symbols,
        column={s: i for i, s in enumerate(symbols)},
        opens=panel.open.to_numpy(),
        closes=close.to_numpy(),
        trend=sma(close, strategy.trend_sma).to_numpy(),
        rsi=rsi_frame(close, strategy.rsi_window).to_numpy(),
        atr=atr_frame(panel, strategy.atr_window).to_numpy(),
        vol=historic_volatility(close).to_numpy(),
        market_up=(index > index.rolling(strategy.index_sma).mean()).to_numpy(),
        delisted=delisted,
    )


def _fill(sim: _Simulation, night: _Night, market: _Market, rng: np.random.Generator) -> None:
    """Yesterday's decisions fill at today's open, plus a little slippage
    against the order: a buy pays up, a sell gives up."""
    multiple = LongTrendLowVolatility().atr_multiple
    for order in sim.pending:
        price = float(market.opens[night.t, market.column[order.symbol]])
        slip = 0.0004 + abs(float(rng.normal(0.0, 0.0004)))
        fill = round(price * (1.0 + slip * order.side.sign), 4)
        order.fill = fill
        order.filled_at = night.opened_at + timedelta(seconds=int(rng.integers(5, 90)))
        if order.side is OrderSide.BUY:
            sim.cash -= order.units * fill
            sim.book[order.symbol] = _Held(
                units=order.units,
                entry_price=fill,
                entry_bar=night.t,
                stop=round(fill - multiple * order.atr, 4),
                high_water=fill,
            )
        else:
            sim.cash += order.units * fill
            del sim.book[order.symbol]
        night.settled[order.order_id] = (Decimal(str(fill)), order.filled_at)
    sim.pending = []


def _decide_exits(sim: _Simulation, night: _Night, market: _Market) -> None:
    """A close below the stop sells at the next open. A delisting has no next
    open, so it closes tonight, at the last mark there is."""
    for symbol, held in list(sim.book.items()):
        mark = market.close(night.t, symbol)
        gone = market.delisted.get(symbol) == night.t
        # No stop on the entry bar: the fill and the close are the same session.
        if not gone and (held.entry_bar == night.t or mark >= held.stop):
            continue
        sell = client_order_id(night.cycle_id, _SYSTEM, Symbol(symbol), OrderSide.SELL)
        order = _Order(
            order_id=str(sell),
            cycle_id=night.cycle_id,
            symbol=symbol,
            side=OrderSide.SELL,
            units=held.units,
            planned=mark,
            decided_at=night.ran_at,
            reason="delisted" if gone else "stop",
        )
        if gone:
            order.fill, order.filled_at = mark, night.ran_at
            sim.cash += held.units * mark
            del sim.book[symbol]
            night.settled[order.order_id] = (Decimal(str(mark)), night.ran_at)
        else:
            sim.pending.append(order)
        night.exits.append(order)
        night.reasons.append(
            ExitReasonRow(
                client_order_id=order.order_id,
                cycle_id=night.cycle_id,
                symbol=Symbol(symbol),
                reason=order.reason,
                decided_at=night.ran_at,
            )
        )


def _candidates(market: _Market, t: int) -> list[str]:
    """Eligible symbols, most oversold first — System 4's setup and ranking."""
    if not market.market_up[t]:
        return []
    strategy = LongTrendLowVolatility()
    ranked: list[tuple[float, str]] = []
    for symbol, i in market.column.items():
        if not market.trades_on(t, symbol) or not np.isfinite(market.trend[t, i]):
            continue
        in_band = strategy.min_volatility <= market.vol[t, i] <= strategy.max_volatility
        if market.closes[t, i] > market.trend[t, i] and in_band and np.isfinite(market.rsi[t, i]):
            ranked.append((float(market.rsi[t, i]), symbol))
    return [symbol for _, symbol in sorted(ranked)]


def _decide_entries(
    sim: _Simulation, night: _Night, market: _Market, rng: np.random.Generator
) -> None:
    """Fill the free slots from the ranking, and count where the rest went."""
    t = night.t
    multiple = LongTrendLowVolatility().atr_multiple
    equity = sim.cash + sum(h.units * market.close(t, s) for s, h in sim.book.items())
    budget = sim.cash + sum(o.units * o.planned for o in sim.pending)
    slots = _SLOTS - len(sim.book) + len(sim.pending)
    exiting = {o.symbol for o in night.exits}
    ranked = _candidates(market, t)
    seen = dict.fromkeys(("already_held", "already_exiting", "no_quote", "no_usable_stop"), 0)
    small = 0
    free = slots
    for symbol in ranked:
        if symbol in exiting:
            seen["already_exiting"] += 1
        elif symbol in sim.book:
            seen["already_held"] += 1
        elif free > 0:
            price = market.close(t, symbol)
            band = float(market.atr[t, market.column[symbol]])
            reach = band * multiple
            if not np.isfinite(reach) or reach <= 0 or reach >= price:
                seen["no_usable_stop"] += 1
            elif not market.trades_on(t + 1, symbol) or rng.random() < 0.012:
                seen["no_quote"] += 1
            else:
                notional = min(
                    _RISK_PER_TRADE * equity / reach * price,
                    _POSITION_CAP * equity,
                    budget * 0.97,
                )
                if notional < _MIN_NOTIONAL:
                    small += 1
                    continue
                units = round(notional / price, 4)
                budget -= units * price
                free -= 1
                buy = client_order_id(night.cycle_id, _SYSTEM, Symbol(symbol), OrderSide.BUY)
                night.entries.append(
                    _Order(
                        order_id=str(buy),
                        cycle_id=night.cycle_id,
                        symbol=symbol,
                        side=OrderSide.BUY,
                        units=units,
                        planned=price,
                        decided_at=night.ran_at,
                        reason="entry",
                        atr=band,
                    )
                )
    sim.pending.extend(night.entries)
    night.funnel = EntryFunnel(
        ranked=len(ranked),
        slots_free=slots,
        taken=len(night.entries),
        below_one_lot=small,
        no_cash=slots <= 0 or budget < _MIN_NOTIONAL,
        **seen,
    )


def _record(
    recorder: _Recorder,
    night: _Night,
    market: _Market,
    snapshot: dict[str, _Held],
    *,
    equity: float,
    cash: float,
    peak: float,
) -> None:
    """What the live cycle writes at the end of a run, through the same store."""
    t, ran_at, store = night.t, night.ran_at, recorder.store
    decided = [*night.exits, *night.entries]
    ended = ran_at + timedelta(milliseconds=night.duration_ms)
    recorder.equity_rows.append((ran_at.isoformat(), f"{equity:.2f}"))
    recorder.cycle_rows.append((night.cycle_id, ran_at.isoformat(), ended.isoformat(), "ok"))
    store.record_cycle(
        CycleMetrics(
            cycle_id=night.cycle_id,
            observed_at=ran_at,
            venue=DEMO_VENUE,
            system=_SYSTEM,
            equity=Decimal(f"{equity:.2f}"),
            cash=Decimal(f"{cash:.2f}"),
            peak_equity=Decimal(f"{peak:.2f}"),
            drawdown=max(0.0, 1.0 - equity / peak),
            state="NORMAL",
            n_positions=len(snapshot),
            n_targets=len(snapshot) - len(night.exits) + len(night.entries),
            n_exits=len(night.exits),
            n_entries=len(night.entries),
            n_submitted=len(decided),
            panel_symbols=sum(1 for s in market.symbols if market.trades_on(t, s)),
            panel_bars=t + 1,
            panel_last_bar=f"{ran_at:%Y-%m-%d}",
            duration_ms=night.duration_ms,
            outcome="ok",
        )
    )
    store.record_positions(
        night.cycle_id,
        ran_at,
        [
            PositionMetric(
                symbol=Symbol(symbol),
                units=Decimal(str(held.units)),
                entry_price=Decimal(str(held.entry_price)),
                stop=Decimal(str(held.stop)),
                high_water=Decimal(str(held.high_water)),
                price=Decimal(str(market.close(t, symbol))),
            )
            for symbol, held in snapshot.items()
        ],
    )
    store.record_funnel(night.cycle_id, ran_at, night.funnel)
    store.record_intents(
        [
            ShortfallRow(
                client_order_id=o.order_id,
                cycle_id=night.cycle_id,
                symbol=Symbol(o.symbol),
                side=o.side.value,
                quantity=Decimal(str(o.units)),
                planned_price=Decimal(str(o.planned)),
                planned_at=ran_at,
            )
            for o in decided
        ]
    )
    # After the intents: last night's orders settle against rows written then,
    # and a delisting settles against the row written two lines up.
    store.settle_fills(night.settled)
    store.record_exits(night.reasons)


def _simulate(
    rng: np.random.Generator,
    market: _Market,
    calendar: pd.DatetimeIndex,
    recorder: _Recorder | None = None,
) -> _Simulation:
    """Run the nightly cycle over the last :data:`_CYCLES` sessions.

    With a ``recorder`` the run is written down; without one it is a rehearsal,
    which is how the symbols to delist are chosen — see :func:`build_demo`.
    Both draw from ``rng`` in exactly the same order, so a rehearsal and the
    recorded run that follows it are the same history up to the first bar on
    which they were given different markets.
    """
    sim = _Simulation()
    peak = _START_EQUITY
    last = len(calendar) - 1
    for t in range(len(calendar) - _CYCLES, len(calendar)):
        day = calendar[t].date()
        night = _Night(
            t=t,
            cycle_id=f"{day:%Y%m%d}",
            ran_at=datetime.combine(day, time(23, 45), UTC)
            + timedelta(seconds=int(rng.integers(300))),
            opened_at=datetime.combine(day, time(13, 30), UTC),
            duration_ms=int(rng.integers(1_100, 3_900)),
        )
        _fill(sim, night, market, rng)

        # Mark the book and ratchet each stop. A stop never moves down.
        for symbol, held in sim.book.items():
            held.high_water = max(held.high_water, market.close(t, symbol))
            held.stop = max(held.stop, round(held.high_water * (1.0 - _TRAILING), 4))
        snapshot = dict(sim.book)  # the book as the dashboard sees it tonight

        # Decide — except on the last night. An order decided tonight would
        # still be resting when the page is opened, and a demo that greets a
        # first-time visitor with "1 order unresolved" teaches the wrong thing.
        if t < last:
            _decide_exits(sim, night, market)
            _decide_entries(sim, night, market, rng)
        sim.orders.extend([*night.exits, *night.entries])
        sim.last_ran_at = night.ran_at

        equity = sim.cash + sum(h.units * market.close(t, s) for s, h in sim.book.items())
        peak = max(peak, equity)
        if recorder is not None:
            _record(recorder, night, market, snapshot, equity=equity, cash=sim.cash, peak=peak)
    return sim


def _write_journal(
    path: Path, sim: _Simulation, calendar: pd.DatetimeIndex, recorder: _Recorder
) -> None:
    """Put the simulation into a journal with the live schema.

    The schema comes from :class:`OrderJournal` itself, so a demo database can
    never drift from the real one. The rows go in directly rather than through
    its methods because those stamp ``now()``: a journal whose every cycle
    started this second is not nine months of history.
    """
    OrderJournal(path)
    filled = [o for o in sim.orders if o.fill is not None and o.filled_at is not None]
    stamp = (sim.last_ran_at or datetime.now(UTC)).isoformat()
    with sqlite3.connect(path) as conn:
        conn.executemany(
            "INSERT INTO cycles (cycle_id, started_at, ended_at, outcome) VALUES (?,?,?,?)",
            recorder.cycle_rows,
        )
        conn.executemany(
            "INSERT INTO equity (observed_at, equity) VALUES (?,?)", recorder.equity_rows
        )
        conn.executemany(
            "INSERT INTO orders (client_order_id, cycle_id, symbol, side, quantity, order_type, "
            "state, broker_order_id, filled_quantity, avg_fill_price, reason, created_at, "
            "updated_at, venue) VALUES (?,?,?,?,?,'market','filled',?,?,?,?,?,?,?)",
            [
                (
                    o.order_id,
                    o.cycle_id,
                    o.symbol,
                    o.side.value,
                    str(o.units),
                    f"demo-{n:05d}",
                    str(o.units),
                    str(o.fill),
                    o.reason,
                    o.decided_at.isoformat(),
                    o.filled_at.isoformat() if o.filled_at else stamp,
                    DEMO_VENUE,
                )
                for n, o in enumerate(filled, start=1)
            ],
        )
        conn.executemany(
            "INSERT INTO fills (fill_key, client_order_id, quantity, price, fee, timestamp) "
            "VALUES (?,?,?,?,'0',?)",
            [
                (
                    f"{o.order_id}:1",
                    o.order_id,
                    str(o.units),
                    str(o.fill),
                    o.filled_at.isoformat() if o.filled_at else stamp,
                )
                for o in filled
            ],
        )
        conn.executemany(
            "INSERT INTO positions (symbol, units, entry_price, entry_time, stop, high_water, "
            "updated_at) VALUES (?,?,?,?,?,?,?)",
            [
                (
                    symbol,
                    repr(held.units),
                    repr(held.entry_price),
                    calendar[held.entry_bar].isoformat(),
                    repr(held.stop),
                    repr(held.high_water),
                    stamp,
                )
                for symbol, held in sorted(sim.book.items())
            ],
        )
    conn.close()


def _record_trades(journal: Path, store: MetricsStore, unrecorded: int) -> None:
    """Closed round trips, by the same path the live cycle takes.

    The FIFO matcher reads the journal's fills; excursions come from the daily
    position snapshots; the exit reason rejoins its trade by order id. One
    trade is deliberately left without a reason, so the page has an example of
    what an exit this system did not decide looks like.
    """
    matched = closed_trades(journal)
    reasons = store.exit_reasons([t.exit_order_id for t in matched if t.exit_order_id])
    rows: list[dict[str, Any]] = []
    for n, trade in enumerate(matched):
        mfe, mae = store.excursions(trade.symbol, trade.entry_at, trade.exit_at)
        reason = None if n == unrecorded else reasons.get(trade.exit_order_id)
        rows.append(dict(trade.as_row(mfe=mfe, mae=mae, exit_reason=reason)))
    store.record_trades(rows)


def _research_runs(root: Path, seed: int, today: date) -> None:
    """Three saved backtests, so the research pages have something to compare.

    Random walks with a drift, labelled as synthetic in the one place a label
    is shown. They are not results and are not presented as results.
    """
    runs = RunStore(root)
    days = pd.bdate_range(end=pd.Timestamp(today, tz="UTC"), periods=252 * 8, tz="UTC")
    specs = (
        ("4", "evaluated", 0.00048, 0.0078),
        ("4", "resting", 0.00042, 0.0082),
        ("1", "evaluated", 0.00062, 0.0138),
    )
    for n, (system, policy, drift, sigma) in enumerate(specs):
        rng = np.random.default_rng(seed + 100 + n)
        steps = rng.normal(drift, sigma, len(days))
        curve = pd.Series(100_000.0 * np.exp(np.cumsum(steps)), index=days)
        returns = curve.pct_change().dropna()
        wins = float(rng.uniform(0.30, 0.46))
        runs.save(
            "backtest",
            f"System {system} — {policy} stops (synthetic demo)",
            {"system": system, "stop_policy": policy, "synthetic": True, "seed": seed},
            {
                "cagr": float((curve.iloc[-1] / curve.iloc[0]) ** (252 / len(curve)) - 1.0),
                "max_drawdown": float((curve / curve.cummax() - 1.0).min()),
                "volatility": float(returns.std() * np.sqrt(252)),
                "win_rate": wins,
                "win_loss_ratio": float(rng.uniform(2.4, 5.8)),
                "n_trades": float(int(rng.integers(320, 640))),
            },
            equity=curve,
            now=datetime.combine(today, time(9, n), UTC),
        )


# -- entry point --------------------------------------------------------------


def _protected() -> list[Path]:
    """Directories a demo build must never be, or contain."""
    return [settings.state_dir.resolve(), settings.data_dir.resolve(), Path.cwd().resolve()]


def _refuse(root: Path) -> None:
    """Stop before writing anywhere that is not ours.

    Three independent things stand between ``--demo-dir state`` and an order
    journal that no longer exists, because any one of them could be wrong:

    1. this check — the target may not be, or contain, the real state
       directory, the real data directory or the working directory;
    2. the marker — a directory with anything in it is only accepted if a
       previous build left :data:`_MARKER` there;
    3. the names — a rebuild removes :data:`_STATE` and :data:`_DATA` and
       nothing else, and those names are the demo's own. Even pointed at the
       wrong place, there is nothing called ``demo-state`` to lose.
    """
    resolved = root.resolve()
    for path in _protected():
        if resolved == path or resolved in path.parents:
            raise ValueError(
                f"refusing to build the demo in {resolved}: it is, or contains, {path}. "
                "Give the demo a directory of its own."
            )
    if resolved.exists() and not resolved.is_dir():
        raise ValueError(f"refusing to build the demo in {resolved}: it is not a directory")
    if resolved.is_dir() and any(resolved.iterdir()) and not (resolved / _MARKER).is_file():
        raise ValueError(
            f"refusing to build the demo in {resolved}: it is not empty and was not created "
            "by a previous demo build."
        )


def build_demo(root: Path, *, seed: int = 52, today: date | None = None) -> DemoPaths:
    """Build the demo dataset in ``root``, replacing a previous build.

    Deterministic for a given ``(seed, today)``. ``today`` anchors the calendar,
    so the newest cycle is always last night's and the dashboard reports nothing
    stale; it defaults to the real date.

    Raises :class:`ValueError` rather than touch a directory that is the real
    state or data directory, contains one, or holds anything this function did
    not put there. A rebuild removes its own two folders and leaves anything
    else in ``root`` alone — see :func:`_refuse`.
    """
    _refuse(root)
    root = root.resolve()
    for own in (_STATE, _DATA):
        shutil.rmtree(root / own, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    (root / _MARKER).write_text(
        "Synthetic demo data. Rebuilt on every `quantx demo`.\n", encoding="utf-8"
    )
    paths = DemoPaths(
        root=root,
        journal=root / _STATE / "orders.sqlite",
        metrics=root / _STATE / "metrics.sqlite",
        runs=root / _STATE / "runs",
        parquet=root / _DATA / "parquet",
    )
    paths.journal.parent.mkdir(parents=True)

    anchor = today or datetime.now(UTC).date()
    calendar = _calendar(anchor)
    frames = _bars(np.random.default_rng(seed), calendar)

    # Two symbols stop trading part-way through, so the trades page has
    # delistings to show. Which two is decided by a rehearsal: the first run
    # says what was held and when, and the two longest holdings that were still
    # open a couple of months in are the ones the second run takes away. The
    # simulation is causal, so everything before each delisting replays
    # identically.
    rehearsal = _simulate(np.random.default_rng(seed + 1), _market(frames, {}), calendar)
    delisted = _choose_delistings(rehearsal, calendar)
    for symbol, last_bar in delisted.items():
        frames[symbol] = frames[symbol].iloc[: last_bar + 1]

    store = BarStore(paths.parquet)
    for symbol, frame in frames.items():
        store.write("eodhd", Symbol(symbol), Timeframe.D1, frame)

    # The simulation indexes by calendar position, so a delisted symbol's frame
    # is padded back to full length for it and masked by `delisted` instead.
    padded = {s: f.reindex(calendar).ffill() for s, f in frames.items()}
    recorder = _Recorder(MetricsStore(paths.metrics))
    sim = _simulate(np.random.default_rng(seed + 1), _market(padded, delisted), calendar, recorder)
    _write_journal(paths.journal, sim, calendar, recorder)
    _record_trades(paths.journal, recorder.store, unrecorded=5)
    _research_runs(paths.runs, seed, anchor)
    _sample_picks(paths.journal.parent, sorted(sim.book), frames, anchor)

    logger.info(
        "demo: {} symbols, {} cycles, {} orders, {} held — in {}",
        len(frames),
        len(recorder.cycle_rows),
        len(sim.orders),
        len(sim.book),
        root,
    )
    return paths


def _sample_picks(
    state: Path, held: Sequence[str], frames: Mapping[str, pd.DataFrame], anchor: date
) -> None:
    """A list of picks and one shortlist, so the Picks page has something to show.

    **No model is asked.** The measured numbers beside each suggestion are
    computed from the invented bars by the same function a real run uses; the
    words are placeholders that say they are placeholders, and the model is
    named ``demo``. A demo that showed invented prose as Claude's would be the
    one page of this dashboard that lied.
    """
    if len(held) < 3:
        return
    picked, stopped = held[:3], next((s for s in sorted(frames) if s not in held), None)
    book = PickBook(state / "picks.json")
    for place, symbol in enumerate(picked):
        book.add(
            Symbol(symbol),
            today=anchor - timedelta(days=40 - 9 * place),
            source="you" if place == 2 else "ai",
            note="sample pick" if place == 2 else "",
        )
    if stopped is not None:
        book.add(Symbol(stopped), today=anchor - timedelta(days=70), source="ai")
        book.settle({Symbol(stopped): "stop"}, today=anchor - timedelta(days=12))
    book.save()

    # Two that were picked and the two strongest that were not, so the sample
    # reads like an answer to its own brief and not like a random draw.
    facts = {s: measure(Symbol(s), frames[s]) for s in sorted(frames) if s != stopped}
    spare = sorted(
        (s for s, f in facts.items() if s not in held and f is not None and f.vs200 is not None),
        key=lambda s: -(getattr(facts[s], "vs200", 0.0) or 0.0),
    )
    choices: list[dict[str, Any]] = []
    for symbol in [*picked[:2], *spare[:2]]:
        measured = facts[symbol]
        if measured is None:
            continue
        choices.append(
            {
                "symbol": symbol.removesuffix(".US"),
                "name": "An invented company",
                "why": "Sample text. In a real run, Claude says here why this stock fits "
                "your brief, using only the measured numbers shown beside it.",
                "risk": "Sample text. And here, the main risk it sees.",
                "facts": asdict(measured),
            }
        )
    save_recommendation(
        state / "recommendations.json",
        Recommendation(
            when=f"{anchor - timedelta(days=3):%Y-%m-%d}T08:00:00Z",
            brief="Established companies in a steady uptrend, suited to being held for months.",
            model="demo",
            summary="This is the built-in demo: no model was asked, and the tickers are "
            "invented. In your own folder, `quantx recommend` asks Claude and checks each "
            "candidate against real prices.",
            choices=choices,
            dropped=[
                {"symbol": "XMPL", "reason": "too thinly traded, or listed too recently to tell"}
            ],
        ),
    )


def _choose_delistings(rehearsal: _Simulation, calendar: pd.DatetimeIndex) -> dict[str, int]:
    """Two symbols to delist, and the bar each last trades on."""
    first = len(calendar) - _CYCLES
    position = {stamp.date(): i for i, stamp in enumerate(calendar)}
    spans: list[tuple[int, str, int]] = []
    opened: dict[str, int] = {}
    for order in rehearsal.orders:
        if order.filled_at is None:
            continue
        bar = position[order.filled_at.date()]
        if order.side is OrderSide.BUY:
            opened[order.symbol] = bar
        elif order.symbol in opened:
            start = opened.pop(order.symbol)
            spans.append((bar - start, order.symbol, start))
    chosen: dict[str, int] = {}
    for length, symbol, start in sorted(spans, reverse=True):
        if symbol in chosen or length < 12 or not first + 20 <= start <= first + 300:
            continue
        chosen[symbol] = start + length // 2
        if len(chosen) == 2:
            break
    return chosen
