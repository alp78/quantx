"""The bridge: a strategy and some persisted state become target positions.

:class:`~quantx.execution.cycle.TradingCycle` consumes a ``dict[Symbol, Decimal]``
of target quantities and knows nothing about strategies. This module is what
produces that dict, and it produces it by calling exactly the functions in
:mod:`quantx.strategies.targets` that the backtest calls. There is no second
implementation of the rules anywhere.

**One cycle, in order:**

1. Exits — which positions the stop policy says to close.
2. Ratchet — advance the survivors' trailing stops on today's close.
3. Entries — size the best candidates into whatever slots are free.
4. Targets — what the book should look like, as quantities.

Steps 1-3 return updated :class:`~quantx.strategies.targets.PositionState`, which
is the thing that must be journalled. Losing it silently resets every trailing
stop to its initial level and hands back gains already locked in — a failure
with no error message and no log line, which is the worst kind.

**What this module deliberately does not do.** It does not submit, reconcile,
or check the kill switch; ``TradingCycle`` owns all of that, and inverting the
dependency would put strategy logic upstream of risk logic. It also does not
decide *when* to run — the caller supplies the bar.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal

import numpy as np
from loguru import logger

from quantx.research.panel import Panel
from quantx.research.portfolio import PortfolioStrategy
from quantx.strategies.targets import (
    Entry,
    EntryFunnel,
    Exit,
    PositionState,
    Quote,
    SizingRules,
    StopPolicy,
    evaluate_exits,
    plan_entries_with_funnel,
    ratchet_stops,
)
from quantx.types import Symbol

__all__ = ["Plan", "SystemPlanner", "quotes_at", "rules_for"]


def rules_for(strategy: PortfolioStrategy, *, lot_size: float = 1.0) -> SizingRules:
    """Read a strategy's sizing parameters into the shared rule object."""
    return SizingRules(
        max_positions=strategy.max_positions,
        risk_fraction=strategy.risk_fraction,
        max_position_fraction=strategy.max_position_fraction,
        trailing_stop_pct=strategy.trailing_stop_pct,
        lot_size=lot_size,
    )


def _price(value: float) -> float:
    """A price, or 0.0 when there is not one. NaN and zero mean the same here."""
    return float(value) if np.isfinite(value) and value > 0 else 0.0


def quotes_at(panel: Panel, bar: int, symbols: Iterable[Symbol]) -> dict[Symbol, Quote]:
    """Bar ``bar`` for the named symbols, as the decision layer expects it.

    Reads the panel directly rather than through the backtest's numpy cache:
    a live run touches a handful of symbols once a day, where building the
    cache costs more than it saves.
    """
    known = set(panel.close.columns)
    quotes: dict[Symbol, Quote] = {}
    for symbol in symbols:
        if symbol not in known:
            continue
        # One column at a time. Converting whole frames would be 755 MB per
        # field on the production panel, to read four numbers.
        closes = panel.close[symbol].to_numpy(dtype=np.float64)
        traded = np.flatnonzero(np.isfinite(closes) & (closes > 0))
        quotes[symbol] = Quote(
            open=_price(panel.open[symbol].to_numpy(dtype=np.float64)[bar]),
            high=_price(panel.high[symbol].to_numpy(dtype=np.float64)[bar]),
            low=_price(panel.low[symbol].to_numpy(dtype=np.float64)[bar]),
            close=_price(closes[bar]),
            is_final=bar >= (int(traded[-1]) if traded.size else -1),
        )
    return quotes


@dataclass(frozen=True, slots=True)
class Plan:
    """What to hold after this bar, and the state that has to survive a restart."""

    targets: dict[Symbol, Decimal]
    """Quantities for :meth:`TradingCycle.run`. Symbols being closed appear
    with a target of zero rather than being omitted, so the cycle emits an
    explicit sell instead of silently leaving the position alone."""

    positions: dict[Symbol, PositionState]
    """Post-decision state, including entries that have not filled yet."""

    exits: list[Exit] = field(default_factory=list)
    entries: list[Entry] = field(default_factory=list)

    funnel: EntryFunnel = field(default_factory=EntryFunnel)
    """Why the candidates that did not become entries did not become entries.

    Carried on the plan rather than logged and dropped, because the caller is
    the only thing that can tell a quiet market from a misconfiguration, and it
    needs the counts to do it.
    """

    @property
    def does_nothing(self) -> bool:
        return not self.exits and not self.entries

    def __str__(self) -> str:
        return (
            f"{len(self.exits)} exit(s), {len(self.entries)} entry(ies), "
            f"{len(self.targets)} target(s)"
        )


@dataclass(slots=True)
class SystemPlanner:
    """Turns one bar of a prepared panel into a :class:`Plan`.

    ``prepare`` must have been called on the strategy for this panel — the
    caller owns that, because preparing indicators over a 15,000-symbol panel is
    expensive and a live process does it once per run, not once per bar.
    """

    strategy: PortfolioStrategy
    rules: SizingRules
    stop_policy: StopPolicy = StopPolicy.RESTING
    lot_size_for: Callable[[Symbol], float] | None = None
    """Per-symbol tradeable increment, when the venue's differs by symbol.

    ``None`` uses ``rules.lot_size`` for everything, which is what a backtest
    wants: historical fractionability is not in the data, so a backtest can
    only assume one rule for the whole panel. Live, this is the venue's answer.
    """

    def plan(
        self,
        panel: Panel,
        bar: int,
        positions: Mapping[Symbol, PositionState],
        *,
        equity: float,
        cash: float,
        also_exit: Collection[Symbol] = (),
    ) -> Plan:
        """Decide the book for the bar after ``bar``.

        ``also_exit`` names positions to close whatever their stops say: the
        ones a person has taken off their list of picks. It is how a human
        decision to sell reaches the plan, and it goes through the same exit
        path as a stop so that it is journalled, reported and never bought
        back in the same cycle. A backtest never passes it.
        """
        book = dict(positions)

        # 1. exits
        exits = evaluate_exits(book, quotes_at(panel, bar, book), bar, policy=self.stop_policy)
        stopped = {closing.symbol for closing in exits}
        exits += [
            Exit(symbol, "removed", None)
            for symbol in sorted(also_exit, key=str)
            if symbol in book and symbol not in stopped
        ]
        exiting = {closing.symbol for closing in exits}
        for closing in exits:
            logger.info("exit {} — {}", closing.symbol, closing.reason)

        # 2. ratchet the survivors on today's close
        survivors = {s: p for s, p in book.items() if s not in exiting}
        held = ratchet_stops(
            survivors, quotes_at(panel, bar, survivors), self.rules.trailing_stop_pct
        )

        # 3. entries, sized from today's close.
        #
        # `book` still carries the exiting positions so a symbol on its way out
        # cannot be bought back in the same cycle; `exiting` tells the sizer
        # their slots are already free, because the sell and the replacement buy
        # go to the venue together.
        ranked = self.strategy.ranked_candidates(bar)
        candidates = quotes_at(panel, bar, ranked)
        stops = {
            symbol: self.strategy.initial_stop(symbol, bar, quote.close)
            for symbol, quote in candidates.items()
            if quote.close > 0
        }
        entries, funnel = plan_entries_with_funnel(
            ranked,
            book,
            candidates,
            stops,
            equity=equity,
            cash=cash,
            rules=self.rules,
            lot_size_for=self.lot_size_for,
            exiting=exiting,
        )

        # 4. what the book should be
        targets: dict[Symbol, Decimal] = {
            symbol: Decimal(str(state.units)) for symbol, state in held.items()
        }
        for entry in entries:
            targets[entry.symbol] = Decimal(str(entry.units))
            held[entry.symbol] = PositionState(
                symbol=entry.symbol,
                units=entry.units,
                # Not yet filled. The reference close stands in until the fill
                # is collected and the real price is known; a stop is needed
                # from the moment the order exists, because the process may not
                # get another chance to set one before the position does.
                entry_price=entry.reference_price,
                entry_bar=bar + 1,
                stop=entry.stop,
                high_water=entry.reference_price,
            )
        for closing in exits:
            targets[closing.symbol] = Decimal(0)

        plan = Plan(targets=targets, positions=held, exits=exits, entries=entries, funnel=funnel)
        logger.info("bar {}: {}", bar, plan)
        # Say why nothing was entered whenever there was room to enter
        # something. "0 entries" alone cannot distinguish a market with no
        # setups from a lot size that makes every setup unaffordable, and that
        # ambiguity has now hidden three separate defects.
        if not entries and funnel.slots_free > 0 and funnel.ranked > 0:
            logger.warning("bar {}: no entries — {}", bar, funnel)
        return plan
