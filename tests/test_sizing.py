"""Position sizing, and the lot size that makes a small account work.

The defect these pin was invisible in every existing test, because every
existing test runs at $100,000 where whole-share sizing is fine. At $200 across
ten slots each position is about $20, so a whole-share lot floors every
candidate above $20 a share to zero units — and the system places no orders,
with no error and no log line, every night.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from types import SimpleNamespace

import pytest

from quantx.execution.cycle import target_to_orders
from quantx.execution.plan import Plan, rules_for
from quantx.risk.kill_switch import KillSwitch
from quantx.run_cycle import (
    FRACTIONAL_LOT,
    FRACTIONAL_LOT_DECIMAL,
    check_decisions_survive,
    scale_opening_targets,
    venue_lot_size,
)
from quantx.strategies.bensdorp import LongTrendLowVolatility
from quantx.strategies.targets import Entry, Quote, plan_entries, plan_entries_with_funnel
from quantx.types import Symbol

A = Symbol("AAA.US")
B = Symbol("BBB.US")


def quote(price: float) -> Quote:
    return Quote(open=price, high=price, low=price, close=price, is_final=True)


def plan(
    equity: float,
    *,
    lot: float = 1.0,
    lot_size_for=None,
    ranked: list[Symbol] | None = None,
    prices: dict[Symbol, float] | None = None,
):
    strategy = LongTrendLowVolatility()
    ranked = ranked or [A]
    prices = prices or {A: 90.0}
    return plan_entries(
        ranked,
        {},
        {s: quote(p) for s, p in prices.items()},
        {s: p * 0.9 for s, p in prices.items()},
        equity=equity,
        cash=equity,
        rules=rules_for(strategy, lot_size=lot),
        lot_size_for=lot_size_for,
    )


# -- the defect --------------------------------------------------------------


def test_a_small_account_places_nothing_on_whole_share_lots():
    """The bug, stated as a test. No error — just an empty list."""
    assert plan(200.0, lot=1.0) == []


def test_a_small_account_trades_on_fractional_lots():
    """Fractional trading is why this project is on Alpaca and not IBKR."""
    entries = plan(200.0, lot=FRACTIONAL_LOT)
    assert len(entries) == 1
    # 10% of $200 is a $20 slot; $20 of a $90 stock is 0.222 units.
    assert entries[0].units * 90.0 == pytest.approx(20.0, abs=0.01)


def test_a_large_account_is_unaffected_by_the_lot_size():
    """Which is exactly why the paper account at $100,000 hid this."""
    whole = plan(100_000.0, lot=1.0)
    fractional = plan(100_000.0, lot=FRACTIONAL_LOT)
    assert whole[0].units == pytest.approx(fractional[0].units, rel=0.01)


# -- per-symbol lot sizes ----------------------------------------------------


def test_lot_size_for_overrides_the_rule():
    """AKO.A is tradable and whole-share only; AAPL is nine decimal places."""
    entries = plan(200.0, lot=FRACTIONAL_LOT, lot_size_for=lambda _s: 1.0)
    assert entries == []


def test_an_unopenable_symbol_is_skipped_and_its_slot_reused():
    """A 404 at the venue must cost a candidate, not a slot.

    Our universe carries names Alpaca does not list at all. Sizing one to zero
    and moving on would be right; consuming the slot would quietly shrink the
    book by one position for the whole cycle.
    """
    entries = plan(
        200.0,
        lot=FRACTIONAL_LOT,
        lot_size_for=lambda s: 0.0 if s == A else FRACTIONAL_LOT,
        ranked=[A, B],
        prices={A: 90.0, B: 50.0},
    )
    assert [e.symbol for e in entries] == [B]


def test_a_whole_share_symbol_is_skipped_when_the_slot_cannot_afford_one():
    """$20 cannot buy a share of a $90 stock, so the next candidate gets it."""
    entries = plan(
        200.0,
        lot=FRACTIONAL_LOT,
        lot_size_for=lambda s: 1.0 if s == A else FRACTIONAL_LOT,
        ranked=[A, B],
        prices={A: 90.0, B: 50.0},
    )
    assert [e.symbol for e in entries] == [B]


def test_a_whole_share_symbol_is_taken_when_it_fits():
    entries = plan(
        100_000.0,
        lot=FRACTIONAL_LOT,
        lot_size_for=lambda s: 1.0 if s == A else FRACTIONAL_LOT,
        ranked=[A],
        prices={A: 90.0},
    )
    assert entries[0].units == pytest.approx(round(entries[0].units))


# -- the recurring shape, guarded ---------------------------------------------


def test_the_funnel_says_why_nothing_was_entered():
    """ "0 entries" alone cannot tell a quiet market from a broken lot size."""
    entries, funnel = plan_entries_with_funnel(
        [A],
        {},
        {A: quote(90.0)},
        {A: 81.0},
        equity=200.0,
        cash=200.0,
        rules=rules_for(LongTrendLowVolatility(), lot_size=1.0),
    )
    assert entries == []
    assert funnel.below_one_lot == 1
    assert funnel.starved_by_lot_size
    assert "below one lot" in str(funnel)


def test_a_quiet_market_is_not_reported_as_starved():
    """No usable stop is a market state, not a misconfiguration."""
    _, funnel = plan_entries_with_funnel(
        [A],
        {},
        {A: quote(90.0)},
        {A: 95.0},  # stop above price — routine on distressed names
        equity=200.0,
        cash=200.0,
        rules=rules_for(LongTrendLowVolatility(), lot_size=FRACTIONAL_LOT),
    )
    assert funnel.no_usable_stop == 1
    assert not funnel.starved_by_lot_size


def test_the_funnel_accounts_for_every_candidate():
    """A count that does not add up is a blind spot in the diagnosis."""
    ranked = [A, B, Symbol("CCC.US")]
    entries, funnel = plan_entries_with_funnel(
        ranked,
        {},
        {A: quote(90.0), B: quote(50.0)},  # CCC has no quote at all
        {A: 81.0, B: 45.0},
        equity=100_000.0,
        cash=100_000.0,
        rules=rules_for(LongTrendLowVolatility(), lot_size=FRACTIONAL_LOT),
    )
    accounted = (
        funnel.already_held
        + funnel.no_quote
        + funnel.no_usable_stop
        + funnel.untradeable
        + funnel.below_one_lot
        + funnel.taken
    )
    assert accounted == len(ranked)
    assert funnel.taken == len(entries) == 2
    assert funnel.no_quote == 1


def test_a_plan_that_produces_no_orders_is_refused():
    """The third defect, caught at the boundary where it happened.

    A plan with entries that turns into no orders is two layers disagreeing,
    and it is indistinguishable from a day with no setups.
    """
    plan = Plan(
        targets={A: Decimal("0.222222222")},
        positions={},
        entries=[Entry(symbol=A, units=0.222222222, stop=81.0, reference_price=90.0)],
    )
    with pytest.raises(SystemExit, match="disagree"):
        check_decisions_survive(plan, [])


def test_a_genuinely_empty_plan_is_allowed():
    """A quiet day must not be an error, or the guard is noise."""
    check_decisions_survive(Plan(targets={}, positions={}), [])


def test_a_plan_that_produces_orders_passes():
    plan = Plan(
        targets={A: Decimal("0.2")},
        positions={},
        entries=[Entry(symbol=A, units=0.2, stop=81.0, reference_price=90.0)],
    )
    check_decisions_survive(plan, [(A, "buy", Decimal("0.2"))])


# -- invariants that must survive the change ---------------------------------


def test_the_execution_layer_keeps_the_fractions_sizing_planned():
    """The second half of the same bug, and it was just as silent.

    Sizing planned ten entries of ~0.22 units each and ``target_to_orders``
    floored every one to a whole share, so the cycle reported "0 order(s)" with
    no error. Both layers have to agree on the venue's increment.
    """
    targets = {A: Decimal("0.222222222"), B: Decimal("0.4")}

    assert target_to_orders(targets, {}, lot_size=Decimal(1)) == []

    orders = target_to_orders(targets, {}, lot_size=venue_lot_size("alpaca"))
    assert [(s, side.value) for s, side, _ in orders] == [(A, "buy"), (B, "buy")]
    assert orders[0][2] == Decimal("0.222222222")


def test_the_paper_venue_stays_on_whole_shares():
    assert venue_lot_size("paper") == Decimal(1)
    assert venue_lot_size("alpaca") == Decimal("0.000000001")


def test_planning_and_execution_use_the_same_increment():
    """Stated once, or the two layers drift apart again."""
    assert float(FRACTIONAL_LOT_DECIMAL) == FRACTIONAL_LOT


def test_sizing_still_rounds_down_never_up():
    """Rounding up sizes above the risk the strategy asked for."""
    entries = plan(10_000.0, lot=1.0)
    assert entries[0].units == float(int(entries[0].units))


def test_cash_is_still_spent_down_across_candidates():
    """Sizing each candidate against the full balance plans an unpayable book."""
    prices = {Symbol(f"S{i}.US"): 50.0 for i in range(10)}
    entries = plan(
        1_000.0,
        lot=FRACTIONAL_LOT,
        ranked=list(prices),
        prices=prices,
    )
    spent = sum(e.units * 50.0 for e in entries)
    assert spent <= 1_000.0


# -- the kill switch actually reducing something ------------------------------


def test_reduced_tier_halves_new_positions():
    """Found by audit. size_multiplier was read nowhere outside its own test.

    TradingState.REDUCED is documented as "size new entries down" and returns
    0.5, but nothing applied it: a drawdown between the reduce and halt
    thresholds traded at full size. The tier existed only in the docstring.
    """
    switch = KillSwitch.from_max_drawdown(0.10)  # reduce at 5%, halt at 8%
    broker = _BrokerStub(equity=Decimal("94"), positions={})
    journal = _JournalStub(peak=Decimal("100"))

    scaled = scale_opening_targets({A: Decimal("10")}, broker, switch, journal)
    assert scaled[A] == Decimal("5.0")


def test_normal_leaves_targets_untouched():
    """The common path must allocate nothing and change nothing."""
    switch = KillSwitch.from_max_drawdown(0.10)
    broker = _BrokerStub(equity=Decimal("100"), positions={})
    journal = _JournalStub(peak=Decimal("100"))

    targets = {A: Decimal("10")}
    assert scale_opening_targets(targets, broker, switch, journal) is targets


def test_reducing_never_forces_a_sale():
    """A risk brake must not become a liquidation.

    Scaling a target below what is already held would sell into the drawdown.
    Stopping the book from growing is the REDUCED tier; selling it down is
    FLATTEN, and that is a different decision.
    """
    switch = KillSwitch.from_max_drawdown(0.10)
    broker = _BrokerStub(equity=Decimal("94"), positions={A: Decimal("8")})
    journal = _JournalStub(peak=Decimal("100"))

    scaled = scale_opening_targets({A: Decimal("10")}, broker, switch, journal)
    assert scaled[A] == Decimal("8"), "reduced the target below the existing position"


def test_an_exit_is_not_scaled_up():
    """A target of zero is a close, and must stay a close."""
    switch = KillSwitch.from_max_drawdown(0.10)
    broker = _BrokerStub(equity=Decimal("94"), positions={A: Decimal("8")})
    journal = _JournalStub(peak=Decimal("100"))

    assert scale_opening_targets({A: Decimal(0)}, broker, switch, journal)[A] == Decimal(0)


def test_no_peak_equity_leaves_targets_alone():
    """A fresh journal must not silently size everything to zero."""
    switch = KillSwitch.from_max_drawdown(0.10)
    broker = _BrokerStub(equity=Decimal("100"), positions={})
    targets = {A: Decimal("10")}
    assert scale_opening_targets(targets, broker, switch, _JournalStub(peak=None)) is targets


@dataclass
class _BrokerStub:
    equity: Decimal
    positions: dict[Symbol, Decimal]

    def get_equity(self) -> Decimal:
        return self.equity

    def get_positions(self):
        return {s: SimpleNamespace(quantity=q) for s, q in self.positions.items()}


@dataclass
class _JournalStub:
    peak: Decimal | None

    def peak_equity(self, *, at_least: Decimal | None = None) -> Decimal | None:
        return self.peak


# -- the venue reserves more than the notional --------------------------------


def test_the_whole_book_fits_inside_the_venues_reservation():
    """Found on the first live submission: the tenth order was rejected.

    Ten slots at a 10% cap target 100% of equity. A broker sets aside more than
    the notional for an unfilled market order — Alpaca reserved $189.54 against
    $179.00 of orders, a 5.9% markup — so with a 0.5% buffer the last order can
    never fit, on any account size.
    """
    observed_markup = 1.059
    prices = {Symbol(f"S{i}.US"): 100.0 for i in range(10)}
    entries = plan(
        200.0,
        lot=FRACTIONAL_LOT,
        ranked=list(prices),
        prices=prices,
    )

    assert len(entries) == 10, "the book no longer fills every slot"
    reserved = sum(e.units * 100.0 for e in entries) * observed_markup
    assert reserved <= 200.0, f"venue would reserve {reserved:.2f} against 200.00"
