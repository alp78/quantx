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
    """

    __slots__ = ("_costs", "_entry_price", "_entry_time", "_units")

    def __init__(self) -> None:
        self._entry_time: pd.Timestamp | None = None
        self._entry_price = 0.0
        self._units = 0.0
        self._costs = 0.0

    def on_change(
        self,
        *,
        time: pd.Timestamp,
        fill_price: float,
        old_units: float,
        new_units: float,
        step_costs: float,
    ) -> Trade | None:
        """Record a position change; return a Trade if a round trip closed."""
        was_flat = abs(old_units) <= _MIN_TRADE_UNITS
        now_flat = abs(new_units) <= _MIN_TRADE_UNITS

        if was_flat and not now_flat:
            self._entry_time = time
            self._entry_price = fill_price
            self._units = new_units
            self._costs = step_costs
            return None

        if not was_flat and now_flat and self._entry_time is not None:
            gross = (fill_price - self._entry_price) * self._units
            costs = self._costs + step_costs
            trade = Trade(
                entry_time=self._entry_time,
                exit_time=time,
                entry_price=self._entry_price,
                exit_price=fill_price,
                quantity=self._units,
                costs=costs,
                pnl=gross - costs,
            )
            self._entry_time = None
            self._costs = 0.0
            return trade

        # Size change or flip: accumulate cost against the open position. A flip
        # stays one continuing trade rather than being split, which keeps the
        # trade count honest.
        self._costs += step_costs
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
                        fill_price=fill_price,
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
