"""Event-driven backtest engine.

**The execution contract, which is the whole point of this module:**

    ``target_weight[i]`` is the position decided at the **close of bar i**.
    The engine executes it at the **open of bar i+1**.

The shift is applied here, not by the caller. A strategy therefore cannot
execute on the bar it made the decision from, no matter how it is written —
that is a structural guarantee rather than a convention someone has to remember.
The last element of ``target_weight`` is never executed, because there is no
bar after it.

Costs are charged on every change in position: commission on the traded
notional, plus slippage that always moves the fill price against you.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import cast

import numpy as np
import pandas as pd

__all__ = ["BacktestResult", "Trade", "run_backtest"]

#: Position changes smaller than this fraction of a unit are ignored, so
#: floating-point dust does not generate an endless stream of tiny trades.
_MIN_TRADE_UNITS = 1e-12


@dataclass(frozen=True, slots=True)
class Trade:
    """One completed round trip."""

    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    entry_price: float
    exit_price: float
    quantity: float  # signed: negative is short
    costs: float
    pnl: float  # net of costs

    @property
    def is_long(self) -> bool:
        return self.quantity > 0

    @property
    def is_win(self) -> bool:
        return self.pnl > 0

    @property
    def bars_held(self) -> pd.Timedelta:
        return self.exit_time - self.entry_time

    @property
    def entry_value(self) -> float:
        """Absolute notional bought or sold to open. Unsigned: a short sale is
        still transaction volume for the purposes of ``research.tax``."""
        return abs(self.quantity) * self.entry_price

    @property
    def exit_value(self) -> float:
        return abs(self.quantity) * self.exit_price


@dataclass(slots=True)
class BacktestResult:
    equity: pd.Series
    weight: pd.Series
    trades: list[Trade] = field(default_factory=list)
    total_costs: float = 0.0
    initial_equity: float = 0.0

    @property
    def returns(self) -> pd.Series:
        return self.equity.pct_change().fillna(0.0)

    @property
    def total_return(self) -> float:
        if self.initial_equity <= 0:
            return 0.0
        return float(self.equity.iloc[-1]) / self.initial_equity - 1.0

    @property
    def final_equity(self) -> float:
        return float(self.equity.iloc[-1])

    @property
    def n_trades(self) -> int:
        return len(self.trades)

    def __str__(self) -> str:
        return (
            f"{self.total_return:+.2%} over {len(self.equity)} bars, "
            f"{self.n_trades} trades, {self.total_costs:,.2f} costs"
        )


class _PositionTracker:
    """Turns a stream of position changes into completed round trips.

    Kept separate from the execution loop so each does one job: the loop moves
    cash and units, this decides when a trade started and finished.

    P&L is **realised incrementally**, which the naive version got wrong. Since
    ``target_weight`` is a fraction of *current* equity, the position is resized
    on almost every bar, and a signal flipping from +1 to -1 reverses it without
    ever passing through flat. Computing P&L as ``(exit - entry) * entry_units``
    silently ignores both: a losing round trip could be booked as a win, which
    corrupts win rate and win/loss ratio while leaving the equity curve correct
    and therefore looking fine.

    P&L is booked at the **reference price**, not the slipped fill price, with
    slippage charged explicitly in ``costs``. Booking at the fill price would
    count slippage twice — once inside the fill and again in the cost line — and
    the trade log would then disagree with the equity curve by exactly the
    accumulated slippage.

    So ``Trade.entry_price`` and ``exit_price`` are reference prices; the total
    friction paid is in ``Trade.costs``.

    The invariant that matters, asserted in the tests: when a position ends
    flat, the trade P&Ls must sum to the actual change in equity.
    """

    __slots__ = ("_costs", "_entry_price", "_entry_time", "_entry_units", "_realised", "_units")

    def __init__(self) -> None:
        self._entry_time: pd.Timestamp | None = None
        self._entry_price = 0.0  # weighted-average entry
        self._entry_units = 0.0  # size at first entry, for reporting
        self._units = 0.0  # current signed size
        self._costs = 0.0
        self._realised = 0.0

    def _open(self, time: pd.Timestamp, price: float, units: float, costs: float) -> None:
        self._entry_time = time
        self._entry_price = price
        self._entry_units = units
        self._units = units
        self._costs = costs
        self._realised = 0.0

    def _close(self, time: pd.Timestamp, price: float) -> Trade:
        trade = Trade(
            entry_time=self._entry_time or time,
            exit_time=time,
            entry_price=self._entry_price,
            exit_price=price,
            quantity=self._entry_units,
            costs=self._costs,
            pnl=self._realised - self._costs,
        )
        self._entry_time = None
        return trade

    def on_change(
        self,
        *,
        time: pd.Timestamp,
        price: float,
        old_units: float,
        new_units: float,
        step_costs: float,
    ) -> Trade | None:
        """Record a position change; return a Trade if a round trip closed."""
        was_flat = abs(old_units) <= _MIN_TRADE_UNITS
        now_flat = abs(new_units) <= _MIN_TRADE_UNITS

        if was_flat and now_flat:
            return None

        if was_flat:
            self._open(time, price, new_units, step_costs)
            return None

        self._costs += step_costs
        flipped = not now_flat and (old_units > 0) != (new_units > 0)

        if now_flat or flipped:
            # Realise the whole remaining position at this fill.
            self._realised += (price - self._entry_price) * self._units
            trade = self._close(time, price)
            if flipped:
                # Costs for this fill were charged to the trade just closed.
                self._open(time, price, new_units, 0.0)
            return trade

        if abs(new_units) > abs(old_units):
            # Scaling in: blend the entry price, realise nothing yet.
            added = new_units - old_units
            self._entry_price = (self._entry_price * old_units + price * added) / new_units
        else:
            # Scaling out: realise P&L on the portion closed.
            self._realised += (price - self._entry_price) * (old_units - new_units)

        self._units = new_units
        return None


def run_backtest(
    bars: pd.DataFrame,
    target_weight: pd.Series,
    *,
    initial_equity: float = 10_000.0,
    commission_rate: float = 0.001,
    slippage_rate: float = 0.0005,
) -> BacktestResult:
    """Simulate ``target_weight`` over ``bars``.

    ``target_weight`` is the fraction of current equity to hold, decided at each
    bar's close and executed at the next bar's open. ``1.0`` is fully long,
    ``-1.0`` fully short, ``0.0`` flat. Values outside [-1, 1] imply leverage
    and are permitted, but nothing here models a margin call.
    """
    if len(bars) != len(target_weight):
        raise ValueError(
            f"bars and target_weight must be the same length, "
            f"got {len(bars)} and {len(target_weight)}"
        )
    if initial_equity <= 0:
        raise ValueError(f"initial_equity must be positive, got {initial_equity}")
    if not bars.index.equals(target_weight.index):
        raise ValueError("bars and target_weight must share an index")

    n = len(bars)
    opens = bars["open"].to_numpy(dtype=np.float64)
    closes = bars["close"].to_numpy(dtype=np.float64)
    weights = target_weight.to_numpy(dtype=np.float64)

    equity_curve = np.empty(n, dtype=np.float64)
    held_weight = np.zeros(n, dtype=np.float64)

    cash = initial_equity
    units = 0.0
    total_costs = 0.0
    trades: list[Trade] = []
    tracker = _PositionTracker()

    for i in range(n):
        if i > 0:
            desired = weights[i - 1]  # decided at close of bar i-1
            price = opens[i]  # executed at open of bar i

            if np.isfinite(desired) and price > 0:
                equity_at_open = cash + units * price
                target_units = desired * equity_at_open / price if equity_at_open > 0 else 0.0
                delta = target_units - units

                if abs(delta) > _MIN_TRADE_UNITS:
                    direction = 1.0 if delta > 0 else -1.0
                    fill_price = price * (1.0 + slippage_rate * direction)
                    commission = abs(delta) * fill_price * commission_rate
                    step_costs = commission + abs(delta) * price * slippage_rate

                    cash -= delta * fill_price + commission
                    total_costs += step_costs

                    closed = tracker.on_change(
                        time=cast(pd.Timestamp, bars.index[i]),
                        price=price,
                        old_units=units,
                        new_units=target_units,
                        step_costs=step_costs,
                    )
                    if closed is not None:
                        trades.append(closed)

                    units = target_units

        marked = cash + units * closes[i]
        equity_curve[i] = marked
        held_weight[i] = (units * closes[i] / marked) if marked > 0 else 0.0

    return BacktestResult(
        equity=pd.Series(equity_curve, index=bars.index, name="equity"),
        weight=pd.Series(held_weight, index=bars.index, name="weight"),
        trades=trades,
        total_costs=total_costs,
        initial_equity=initial_equity,
    )
