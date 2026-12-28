"""Kill switches.

Standing rule 4: pre-committed, in code, checked before every submission, with
hard stops. Pre-committed matters more than the numbers — a threshold chosen
while in a drawdown is not a risk limit, it is a rationalisation.

Tiered, because not every breach deserves the same response: reduce, then halt
new entries, then flatten everything.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

import numpy as np
from numpy.typing import NDArray

__all__ = ["KillSwitch", "KillSwitchState", "TradingState", "current_drawdown"]

Floats = NDArray[np.float64]


class TradingState(IntEnum):
    """Ordered by severity so states can be compared and combined with ``max``."""

    NORMAL = 0
    REDUCED = 1  # size new entries down
    NO_NEW_ENTRIES = 2  # manage existing positions only
    FLATTEN = 3  # close everything, stop

    @property
    def allows_new_entries(self) -> bool:
        return self < TradingState.NO_NEW_ENTRIES


@dataclass(frozen=True, slots=True)
class KillSwitchState:
    state: TradingState
    drawdown: float
    reason: str

    @property
    def is_tripped(self) -> bool:
        return self.state is not TradingState.NORMAL

    @property
    def allows_new_entries(self) -> bool:
        return self.state.allows_new_entries

    @property
    def size_multiplier(self) -> float:
        """Fraction of normal size permitted for new entries."""
        if self.state is TradingState.NORMAL:
            return 1.0
        if self.state is TradingState.REDUCED:
            return 0.5
        return 0.0


@dataclass(frozen=True, slots=True)
class KillSwitch:
    """Drawdown thresholds, as fractions of peak equity.

    Set these against the drawdown you will actually sit through. The advice
    that used to live here — pick a number and then halve it — is wrong for a
    system whose own equity curve draws down more than the halved figure, and
    that is the usual case: System 4 loses 20.8-25.9% at its worst, so a 10%
    flatten fires on ordinary losing streaks. Measured over 1995-2019 it would
    have fired eleven times and halted the account on 22% of all trading days.

    A threshold below the strategy's own drawdown is not caution. It converts
    every ordinary drawdown into a realised loss plus a manual restart, and the
    restart resets the peak, so the loss is locked in on the way out.
    """

    reduce_at: float = 0.05
    halt_entries_at: float = 0.08
    flatten_at: float = 0.10

    def __post_init__(self) -> None:
        if not 0 < self.reduce_at < self.halt_entries_at < self.flatten_at <= 1:
            raise ValueError(
                "thresholds must satisfy 0 < reduce < halt_entries < flatten <= 1, got "
                f"{self.reduce_at}, {self.halt_entries_at}, {self.flatten_at}"
            )

    @classmethod
    def from_max_drawdown(cls, limit: float) -> KillSwitch:
        """All three thresholds from the one number that gets configured.

        Overriding ``flatten_at`` alone leaves the other two at their defaults,
        so any limit at or below the default 8% halt threshold raises at
        construction — the entry point crashes for exactly the operator who set
        a *tighter* limit than the default. Scaling all three keeps the ordering
        valid for any limit.

        Reduce at half the limit and halt entries at four fifths of it, so there
        is room to slow down before stopping and stop before flattening.
        """
        if not 0 < limit <= 1:
            raise ValueError(f"limit must be a fraction in (0, 1], got {limit}")
        return cls(reduce_at=limit * 0.5, halt_entries_at=limit * 0.8, flatten_at=limit)

    def evaluate(self, equity: float, peak_equity: float) -> KillSwitchState:
        if peak_equity <= 0:
            raise ValueError(f"peak_equity must be positive, got {peak_equity}")

        drawdown = max(0.0, (peak_equity - equity) / peak_equity)

        if drawdown >= self.flatten_at:
            return KillSwitchState(
                TradingState.FLATTEN,
                drawdown,
                f"drawdown {drawdown:.2%} >= flatten threshold {self.flatten_at:.2%}",
            )
        if drawdown >= self.halt_entries_at:
            return KillSwitchState(
                TradingState.NO_NEW_ENTRIES,
                drawdown,
                f"drawdown {drawdown:.2%} >= halt threshold {self.halt_entries_at:.2%}",
            )
        if drawdown >= self.reduce_at:
            return KillSwitchState(
                TradingState.REDUCED,
                drawdown,
                f"drawdown {drawdown:.2%} >= reduce threshold {self.reduce_at:.2%}",
            )
        return KillSwitchState(TradingState.NORMAL, drawdown, "within limits")


def current_drawdown(equity: Floats) -> float:
    """Drawdown of the final point from the running peak."""
    if len(equity) == 0:
        return 0.0
    peak = float(np.maximum.accumulate(equity)[-1])
    if peak <= 0:
        return 0.0
    return max(0.0, (peak - float(equity[-1])) / peak)
