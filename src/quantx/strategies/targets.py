"""The one place a position decision is made.

Backtests and live trading have historically been two implementations of the
same rules — ``research.portfolio`` simulating position management and
``execution.cycle`` performing it. Two implementations of one rule set diverge,
silently, and always in the direction that flatters the backtest.

So the rules live here, once, and both callers import them. Everything in this
module is **pure**: it reads prices and position state and returns decisions. No
I/O, no panel, no broker, no clock. That is what makes it testable against
itself, and it is what the replay gate in ``tests/test_parity.py`` checks — the
live path driven over historical bars must produce the same positions as the
backtest over the same bars.

**Position state is the thing that has to persist.** A trailing stop is a
high-water mark, which is history, not a function of today's price. A process
that restarts without it silently resets every stop to its initial level and
gives back gains it had already locked in. :class:`PositionState` is that
state, and it is small enough to journal.

**Two stop policies, because the venue decides which is available.**

``RESTING`` — the venue holds a stop order. It fills intraday at the stop
price, or at the open when the bar gaps through it. This is what a backtest
naturally models and what whole-share equity trading supports.

``EVALUATED`` — this process compares the close against the stop once a day and
exits at the next open. Slower and worse, and **not a choice**: Alpaca does not
support bracket or OCO orders on fractional positions, and fractional is not
optional at small account sizes. A system that cannot hold a resting stop must
be *backtested* without one, or its drawdowns are fiction.

Choosing the policy is a research decision with a real cost, not an
implementation detail. Both are implemented here so the cost can be measured.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import StrEnum

from quantx.risk.sizing import position_size
from quantx.types import Symbol

__all__ = [
    "CASH_BUFFER",
    "Entry",
    "EntryFunnel",
    "Exit",
    "PositionState",
    "Quote",
    "SizingRules",
    "StopPolicy",
    "evaluate_exits",
    "plan_entries",
    "plan_entries_with_funnel",
    "ratchet_stops",
]


#: Default fraction of cash held back when sizing. See :attr:`SizingRules.cash_buffer`.
#:
#: **7%, measured against a live venue rather than chosen.** It was 0.5%, which
#: is smaller than the amount a broker sets aside for an unfilled market order.
#: On the first real submission Alpaca reserved $189.54 against nine orders
#: whose notional was $179.00 — a 5.9% markup, because the fill price of a
#: market order is not yet known and the venue protects itself against the gap.
#: The tenth order was rejected for insufficient buying power.
#:
#: Ten slots at a 10% cap target 100% of equity, so with any venue markup at all
#: the last order can never fit. 7% covers the observed 5.9% with headroom for a
#: more volatile open. It is not free — it is 7% of the book permanently in cash.
CASH_BUFFER = 0.07


class StopPolicy(StrEnum):
    RESTING = "resting"
    """The venue holds the stop. Fills intraday, or at the open on a gap."""

    EVALUATED = "evaluated"
    """This process checks the close and exits at the next open."""


@dataclass(frozen=True, slots=True)
class Quote:
    """One symbol's prices on one bar."""

    open: float
    high: float
    low: float
    close: float
    is_final: bool = False
    """This is the last bar this symbol will ever have — a delisting, not a gap.

    The distinction is not cosmetic: 25% of a real US equity universe has
    interior holes, and treating each as a delisting turns a trend system into a
    day-trading one.
    """

    @property
    def is_tradable(self) -> bool:
        return self.close > 0 and self.open > 0


@dataclass(frozen=True, slots=True)
class PositionState:
    """An open position and the history its stop depends on.

    Journalled rather than held in memory. ``high_water`` is the field that
    makes this necessary: it is the running maximum close since entry, so it
    cannot be recomputed from today's prices alone.
    """

    symbol: Symbol
    units: float
    entry_price: float
    entry_bar: int
    stop: float
    high_water: float

    def __post_init__(self) -> None:
        if self.units <= 0:
            raise ValueError(f"{self.symbol}: units must be positive, got {self.units}")
        if self.entry_price <= 0:
            raise ValueError(f"{self.symbol}: entry_price must be positive")


@dataclass(frozen=True, slots=True)
class SizingRules:
    """Everything needed to turn a ranked candidate into a quantity."""

    max_positions: int
    risk_fraction: float
    max_position_fraction: float
    trailing_stop_pct: float
    lot_size: float = 1.0

    cash_buffer: float = CASH_BUFFER
    """Fraction of cash held back when sizing, as headroom for the open.

    Sizing happens at the decision bar's close; the order fills at the next
    open. If the open gaps up, an order sized to the last cent of cash costs
    more than there is and the venue rejects it — so the trade is simply lost,
    silently, and preferentially on gap-up days, which for a momentum system are
    exactly the days it wanted to be in. Half a percent of headroom absorbs an
    ordinary gap. It is a modelling parameter with a real cost, not a fudge:
    raising it gives up exposure, lowering it gives up fills.
    """


@dataclass(frozen=True, slots=True)
class Exit:
    symbol: Symbol
    reason: str
    price: float | None
    """Fill price when the policy fixes it — a resting stop, or a delisting mark.

    ``None`` means "close at the next opportunity", which is what an evaluated
    stop can promise and no more.
    """


@dataclass(frozen=True, slots=True)
class Entry:
    symbol: Symbol
    units: float
    stop: float
    reference_price: float
    """The close the size was computed from.

    Sizing happens at the *decision* bar's close, not at the fill bar's open,
    because live trading has to submit a quantity before the open exists. Both
    paths therefore size from the same number and can be compared; the gap
    between this and the realised fill is execution slippage, which is a thing
    to measure rather than a thing to hide.
    """


def evaluate_exits(
    positions: Mapping[Symbol, PositionState],
    quotes: Mapping[Symbol, Quote],
    bar: int,
    *,
    policy: StopPolicy = StopPolicy.RESTING,
) -> list[Exit]:
    """Which positions should close, and at what price if that is knowable.

    Ordered by symbol so that two runs over the same state produce the same
    sequence — a replay gate cannot assert equality against dictionary order.
    """
    exits: list[Exit] = []
    for symbol in sorted(positions, key=str):
        position = positions[symbol]
        quote = quotes.get(symbol)

        if quote is None or quote.close <= 0:
            # A missing bar is a delisting only if the symbol never trades
            # again. Otherwise the position rides through the hole.
            if quote is not None and quote.is_final:
                exits.append(Exit(symbol, "delisted", None))
            continue

        # "The day after entering the trade, place a stop-loss..." — Bensdorp.
        # The stop is not resting on the entry bar, so a position cannot be
        # stopped out on the day it was opened.
        if bar <= position.entry_bar:
            continue

        if policy is StopPolicy.RESTING:
            if quote.low > 0 and quote.low <= position.stop:
                # A gap through the stop fills at the open, not at the stop.
                fill = min(quote.open, position.stop) if quote.open > 0 else position.stop
                exits.append(Exit(symbol, "stop", fill))
        elif quote.close <= position.stop:
            exits.append(Exit(symbol, "stop", None))

    return exits


def ratchet_stops(
    positions: Mapping[Symbol, PositionState],
    quotes: Mapping[Symbol, Quote],
    trailing_pct: float,
) -> dict[Symbol, PositionState]:
    """Advance each position's high-water mark and trailing stop on the close.

    Stops only ever move up. Returns a new mapping rather than mutating, so a
    caller that crashes midway has not half-applied a ratchet.
    """
    if trailing_pct < 0:
        raise ValueError(f"trailing_pct must not be negative, got {trailing_pct}")

    updated: dict[Symbol, PositionState] = {}
    for symbol, position in positions.items():
        quote = quotes.get(symbol)
        if quote is None or quote.close <= 0:
            updated[symbol] = position
            continue
        high_water = max(position.high_water, quote.close)
        stop = position.stop
        if trailing_pct > 0:
            stop = max(stop, high_water * (1.0 - trailing_pct))
        updated[symbol] = replace(position, high_water=high_water, stop=stop)
    return updated


@dataclass(frozen=True, slots=True)
class EntryFunnel:
    """Where the candidates went.

    Three separate defects in one day shared a shape: a stage produced nothing
    and reported success. Whole-share sizing floored every candidate on a $200
    account to zero units; the execution layer floored the fractions the sizer
    had planned; an empty target book was read as "sell everything". None
    raised, none logged, and all three are indistinguishable from a quiet day
    on which the strategy simply did not want to trade.

    That ambiguity is the bug. This makes "no entries" say *why* there were no
    entries, so a configuration fault cannot masquerade as market conditions.
    """

    ranked: int = 0
    """Candidates the strategy offered."""

    slots_free: int = 0
    already_held: int = 0
    already_exiting: int = 0
    """Held, but decided out this cycle — the slot is free, the symbol is not."""

    no_quote: int = 0
    """No bar, or a bar that is not tradable."""

    no_usable_stop: int = 0
    """The stop was missing, or not below the price — routine on distressed
    names where the ATR multiple exceeds the whole share price."""

    untradeable: int = 0
    """The venue will not open this symbol at all."""

    below_one_lot: int = 0
    """Sized to less than the smallest increment the venue accepts. **This is
    the one that means a misconfiguration rather than a market state**: it fires
    for every candidate at once when the lot size does not suit the account."""

    no_cash: bool = False
    """Sizing never started: no free slots, no equity, or no cash.

    Without this the early return produced a funnel of all zeros — the same
    unexplained silence the funnel exists to remove."""

    taken: int = 0

    @property
    def reached_sizing(self) -> int:
        return self.untradeable + self.below_one_lot + self.taken

    @property
    def starved_by_lot_size(self) -> bool:
        """Nothing was taken, and everything that got as far as sizing died there.

        A cycle in this state is not declining to trade; it cannot trade.
        """
        return self.taken == 0 and self.reached_sizing > 0 and self.below_one_lot > 0

    def __str__(self) -> str:
        return (
            f"{self.ranked:,} ranked, {self.slots_free} slot(s) free -> "
            f"{self.taken} taken "
            f"({self.already_held:,} held, {self.no_quote:,} no quote, "
            f"{self.no_usable_stop:,} no usable stop, "
            f"{self.untradeable:,} untradeable, {self.below_one_lot:,} below one lot"
            + (", no cash or no free slot" if self.no_cash else "")
            + ")"
        )


def plan_entries(
    ranked: Sequence[Symbol],
    positions: Mapping[Symbol, PositionState],
    quotes: Mapping[Symbol, Quote],
    stops: Mapping[Symbol, float],
    *,
    equity: float,
    cash: float,
    rules: SizingRules,
    exiting: Collection[Symbol] = (),
    lot_size_for: Callable[[Symbol], float] | None = None,
) -> list[Entry]:
    """Size the best candidates into the free slots.

    See :func:`plan_entries_with_funnel` when the caller needs to know why a
    candidate did not become an entry.

    ``lot_size_for`` overrides :attr:`SizingRules.lot_size` per symbol, because
    tradeability is not uniform: Alpaca will sell a nine-decimal fraction of
    ``AAPL`` and only whole shares of ``AKO.A``. It is a callable rather than a
    mapping so the venue is asked only about candidates that survive the
    cheaper filters — a few dozen a cycle, against thousands of ranked names.

    **The lot size is what makes a small account work at all.** At $200 across
    ten slots each position is about $20, so whole-share sizing floors every
    candidate above $20 a share to zero and the system silently places no
    orders — no error, no warning, an empty entry list every night. Fractional
    trading is the reason this project is on Alpaca rather than IBKR, and this
    argument is where that choice takes effect.

    ``exiting`` names positions that have been decided out but not yet
    executed. They still **occupy** their symbol — re-entering one in the same
    cycle would mean selling and buying it simultaneously — but they no longer
    occupy a *slot*, because the sell and the replacement buy are submitted
    together and fill together. Getting this wrong delays every replacement by
    one bar, which is not a rounding error: it changes which bar a position is
    entered on, and therefore its size and its exit.

    ``stops`` is the strategy's initial stop for each candidate, computed from
    the same bar's indicators. A candidate whose stop is not below its price
    cannot be risk-sized at all and is dropped — that happens routinely on
    distressed real stocks, where the ATR multiple exceeds the whole share
    price, and never on synthetic data.

    Candidates planned in the same bar compete for the same ``cash``, so it is
    spent down as they are sized. Sizing each one against the full balance
    would plan a book that cannot be paid for, and the shortfall would land on
    whichever order the venue happened to process last.
    """
    return plan_entries_with_funnel(
        ranked,
        positions,
        quotes,
        stops,
        equity=equity,
        cash=cash,
        rules=rules,
        exiting=exiting,
        lot_size_for=lot_size_for,
    )[0]


def plan_entries_with_funnel(
    ranked: Sequence[Symbol],
    positions: Mapping[Symbol, PositionState],
    quotes: Mapping[Symbol, Quote],
    stops: Mapping[Symbol, float],
    *,
    equity: float,
    cash: float,
    rules: SizingRules,
    exiting: Collection[Symbol] = (),
    lot_size_for: Callable[[Symbol], float] | None = None,
) -> tuple[list[Entry], EntryFunnel]:
    """:func:`plan_entries`, and an account of what happened to the rest."""
    free = rules.max_positions - sum(1 for s in positions if s not in exiting)
    counts = dict.fromkeys(
        (
            "already_held",
            "already_exiting",
            "no_quote",
            "no_usable_stop",
            "untradeable",
            "below_one_lot",
        ),
        0,
    )

    def funnel(entries: list[Entry]) -> EntryFunnel:
        return EntryFunnel(
            ranked=len(ranked), slots_free=max(0, free), taken=len(entries), **counts
        )

    if free <= 0 or equity <= 0 or cash <= 0:
        starved = replace(funnel([]), no_cash=True)
        return [], starved

    available = cash * (1.0 - rules.cash_buffer)
    entries: list[Entry] = []
    for symbol in ranked:
        if len(entries) >= free:
            break
        if symbol in positions:
            # An exiting position frees its slot but still occupies its symbol.
            # Counting it as "already held" made the diagnostic overstate the
            # held book on exactly the cycles where entries and exits mix.
            counts["already_exiting" if symbol in exiting else "already_held"] += 1
            continue

        quote = quotes.get(symbol)
        stop = stops.get(symbol)
        if quote is None or not quote.is_tradable or stop is None:
            counts["no_quote"] += 1
            continue
        price = quote.close
        if not (0 < stop < price):
            counts["no_usable_stop"] += 1
            continue

        raw = position_size(
            equity=equity,
            entry_price=price,
            stop_price=stop,
            risk_fraction=rules.risk_fraction,
            max_position_fraction=rules.max_position_fraction,
        )
        lot = rules.lot_size if lot_size_for is None else lot_size_for(symbol)
        if lot <= 0:
            # The venue will not trade this symbol at all. Skipping keeps the
            # slot open for the next candidate rather than losing it.
            counts["untradeable"] += 1
            continue

        # Round down to a whole lot, never up: rounding up sizes above the risk
        # the strategy asked for, which is the one direction that must never
        # happen silently. Below one lot there is no trade to make.
        lots = int(min(raw, available / price) / lot)
        units = lots * lot
        if units < lot:
            counts["below_one_lot"] += 1
            continue

        available -= units * price
        entries.append(Entry(symbol=symbol, units=units, stop=stop, reference_price=price))

    return entries, funnel(entries)
