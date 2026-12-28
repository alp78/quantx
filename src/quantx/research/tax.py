"""Swiss safe-harbour criteria as a backtest gate.

Circular No. 36 (*Kreisschreiben Nr. 36, Gewerbsmässiger Wertschriftenhandel*)
sets out when the Swiss tax authorities treat private securities dealing as a
**profession** rather than private wealth management. It matters enormously:
private capital gains on movable assets are tax-free, professional trading gains
are taxed as income **and** attract AHV social contributions.

The circular gives five cumulative criteria. Meet all five and the safe harbour
applies automatically. Two of them are properties of the strategy itself and can
therefore be measured by a backtest:

1. **Holding period** — securities sold were held at least six months.
2. **Transaction volume** — the sum of all purchases and sales in a calendar
   year does not exceed **five times** the portfolio value at the start of that
   year.

The other three (capital gains under half of net income, no debt financing,
derivatives only for hedging) are properties of the person and the account, not
of the signal, so they belong in an annual review rather than in code.

**Why this is a gate and not a report.** A parameter set that wins on CAGR while
breaching either criterion is worse after tax, and no return metric can see that
— the difference does not appear anywhere in the equity curve. Optimising
without this constraint optimises the wrong objective.

Failing the safe harbour is not automatically fatal; it moves the decision to a
cantonal assessment weighed on the whole picture. But it should be a decision,
not an accident, which is what an unmeasured constraint guarantees.

.. warning::

   This is a modelling aid, not tax advice. The thresholds encoded here are the
   published bright lines; how any cantonal authority applies them to a
   particular person is a question for a fiduciary.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

import numpy as np
import pandas as pd

__all__ = [
    "SAFE_HARBOUR_HOLD_MONTHS",
    "SAFE_HARBOUR_TURNOVER",
    "RoundTrip",
    "SafeHarbour",
    "annual_turnover",
    "assess_safe_harbour",
    "fraction_held_to_term",
]

#: Criterion 1: minimum holding period for securities sold.
SAFE_HARBOUR_HOLD_MONTHS = 6

#: Criterion 2: annual transaction volume as a multiple of the portfolio value
#: at the start of the year. Purchases *and* sales both count toward it.
SAFE_HARBOUR_TURNOVER = 5.0


class RoundTrip(Protocol):
    """A closed position, as both trade types in this codebase express one."""

    @property
    def entry_time(self) -> pd.Timestamp: ...

    @property
    def exit_time(self) -> pd.Timestamp: ...

    @property
    def entry_value(self) -> float: ...

    @property
    def exit_value(self) -> float: ...


def annual_turnover(trades: Sequence[RoundTrip], equity: pd.Series) -> pd.Series:
    """Transaction volume per calendar year, as a multiple of opening value.

    Reporting view of :func:`_turnover_by_year`.

    Purchases are dated by entry, sales by exit, so a position opened in one
    year and closed in the next contributes to both — which is how the circular
    counts it.

    The opening value is the last equity observation *before* 1 January, which
    is the 31 December closing valuation the tax period actually starts from.
    The first year has no prior observation and uses the initial equity.

    .. note::

       ``trades`` holds closed round trips only, so purchases of positions still
       open at the end of the backtest are not counted. With a bounded position
       limit and hundreds of trades the understatement is small, but it is an
       understatement — the true figure is never lower than this one.
    """
    ratios = _turnover_by_year(trades, equity)
    if not ratios:
        return pd.Series(dtype=float, name="turnover")
    return pd.Series(ratios, name="turnover")


def _turnover_by_year(trades: Sequence[RoundTrip], equity: pd.Series) -> dict[int, float]:
    """The same numbers, keyed by ``int`` so callers can compare them as years.

    A pandas index is ``Hashable`` to a type checker, and a tax year is not a
    hashable — it is an integer that gets printed in a warning.
    """
    if len(equity) == 0:
        return {}

    volume: dict[int, float] = {}
    for trade in trades:
        entry_year = int(pd.Timestamp(trade.entry_time).year)
        exit_year = int(pd.Timestamp(trade.exit_time).year)
        volume[entry_year] = volume.get(entry_year, 0.0) + abs(trade.entry_value)
        volume[exit_year] = volume.get(exit_year, 0.0) + abs(trade.exit_value)

    ratios: dict[int, float] = {}
    for year in sorted(volume):
        opening = _opening_value(equity, year)
        if opening > 0:
            ratios[year] = volume[year] / opening
    return ratios


def _opening_value(equity: pd.Series, year: int) -> float:
    """Portfolio value at the start of ``year``'s tax period."""
    index = pd.DatetimeIndex(equity.index)
    start = pd.Timestamp(year=year, month=1, day=1, tz=index.tz)
    prior = equity.loc[index < start]
    return float(prior.iloc[-1]) if len(prior) else float(equity.iloc[0])


def fraction_held_to_term(
    trades: Sequence[RoundTrip], months: int = SAFE_HARBOUR_HOLD_MONTHS
) -> float:
    """Share of closed positions held at least ``months``.

    Calendar months via ``DateOffset``, not a fixed day count: the criterion is
    stated in months, and 182 days is not six months in every window.
    """
    if not trades:
        return 0.0
    offset = pd.DateOffset(months=months)
    held = sum(
        1
        for trade in trades
        if pd.Timestamp(trade.exit_time) >= pd.Timestamp(trade.entry_time) + offset
    )
    return held / len(trades)


@dataclass(frozen=True, slots=True)
class SafeHarbour:
    """Whether a strategy's own behaviour keeps it inside the safe harbour."""

    worst_turnover: float
    """The highest annual turnover multiple. One bad year is one lost year."""

    median_turnover: float

    breached_years: tuple[int, ...]
    """Years whose transaction volume exceeded the threshold."""

    held_to_term: float
    """Fraction of closed positions held at least six months."""

    median_hold_days: float
    """Calendar days held by the middle trade.

    Reported next to the *mean* hold deliberately: for a trend system the two
    are very different numbers and only one of them is relevant here. Cutting
    losses quickly and letting winners run produces a long mean and a short
    median, so a system advertising a 300-day average hold can still sell the
    majority of its positions inside six months — which is what the criterion
    asks about.
    """

    @property
    def turnover_ok(self) -> bool:
        return not self.breached_years

    @property
    def holding_ok(self) -> bool:
        """Every *sold* security must have been held to term, so this is 1.0.

        Reported as a fraction rather than a boolean because the distance from
        1.0 is the useful number: 0.98 is a parameter tweak away, 0.4 is a
        different strategy.
        """
        return self.held_to_term >= 1.0

    @property
    def ok(self) -> bool:
        return self.turnover_ok and self.holding_ok

    def __str__(self) -> str:
        verdict = "within safe harbour" if self.ok else "OUTSIDE safe harbour"
        breached = ", ".join(str(y) for y in self.breached_years) or "none"
        return (
            f"{verdict}: worst turnover {self.worst_turnover:.2f}x "
            f"(limit {SAFE_HARBOUR_TURNOVER:.0f}x, breached: {breached}), "
            f"{self.held_to_term:.1%} of exits held {SAFE_HARBOUR_HOLD_MONTHS}m+, "
            f"median hold {self.median_hold_days:.0f}d"
        )


def assess_safe_harbour(
    trades: Sequence[RoundTrip],
    equity: pd.Series,
    *,
    turnover_limit: float = SAFE_HARBOUR_TURNOVER,
    months: int = SAFE_HARBOUR_HOLD_MONTHS,
) -> SafeHarbour:
    """Measure both strategy-side criteria of Circular 36."""
    turnover = _turnover_by_year(trades, equity)
    breached = tuple(year for year, ratio in sorted(turnover.items()) if ratio > turnover_limit)
    ratios = list(turnover.values())
    holds = [(pd.Timestamp(t.exit_time) - pd.Timestamp(t.entry_time)).days for t in trades]
    return SafeHarbour(
        worst_turnover=max(ratios) if ratios else 0.0,
        median_turnover=float(np.median(ratios)) if ratios else 0.0,
        breached_years=breached,
        held_to_term=fraction_held_to_term(trades, months),
        median_hold_days=float(np.median(holds)) if holds else 0.0,
    )
