"""One trading cycle.

A cycle is the unit of work a timer fires: reconcile, check the kill switch,
turn target positions into orders, send them, record what happened. It is
deliberately *not* a loop — the process starts, does one cycle, and exits, so
"restart it" is the recovery procedure for almost everything.

**The ordering below is the whole design and must not be rearranged:**

1. **Reconcile first.** Never act on local state that has not been checked
   against the venue.
2. **Kill switch before any order is built**, not before each submission — a
   flatten decision has to be able to cancel entries wholesale.
3. **Journal the intent, then submit.** Between these two lines is the window
   where a crash is survivable; on either side of them it is not. Reversing
   them means a fill with no record of asking for it.
4. **Record the outcome, including failures.** An exception that leaves the
   order at ``UNKNOWN`` is a correct outcome — it says "ask the venue" — and is
   very different from ``REJECTED``, which says "it will never exist".

Every decision is logged, *including the ones that did not fire*. A system that
only logs its trades cannot answer "why didn't it buy?" the next morning, which
is the question actually asked in practice.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from loguru import logger

from quantx.execution.broker import Broker, OrderRejectedError
from quantx.execution.ids import client_order_id
from quantx.execution.journal import OrderJournal
from quantx.execution.reconcile import ReconciliationReport, reconcile
from quantx.execution.state import OrderState
from quantx.risk.kill_switch import KillSwitch, KillSwitchState, TradingState
from quantx.types import ClientOrderId, Order, OrderSide, OrderType, Symbol

__all__ = ["FILL_LOOKBACK", "CycleReport", "Decision", "TradingCycle", "target_to_orders"]

#: How far back to ask for fills when nothing is outstanding. Only has to cover
#: the gap since the last cycle; fills are idempotent, so overlapping is free.
FILL_LOOKBACK = timedelta(days=7)


@dataclass(frozen=True, slots=True)
class Decision:
    """What the system decided about one symbol, fired or not.

    ``skipped_because`` is the field that earns this class its existence.
    """

    symbol: Symbol
    side: OrderSide | None
    quantity: Decimal
    reason: str
    skipped_because: str = ""

    @property
    def fired(self) -> bool:
        return self.side is not None and not self.skipped_because


@dataclass(slots=True)
class CycleReport:
    cycle_id: str
    reconciliation: ReconciliationReport
    kill_switch: KillSwitchState
    decisions: list[Decision] = field(default_factory=list)
    submitted: list[ClientOrderId] = field(default_factory=list)
    failed: dict[ClientOrderId, str] = field(default_factory=dict)
    replayed: list[ClientOrderId] = field(default_factory=list)
    """Already journalled from an earlier run of this cycle — not re-sent."""

    cancelled: list[ClientOrderId] = field(default_factory=list)
    """Resting orders pulled at the venue, which only a flatten does."""

    halted: str = ""
    """Why this cycle traded nothing, when a latched flatten is the reason."""

    @property
    def ok(self) -> bool:
        # A halt is deliberately *not* ok. It is a correct outcome, but a
        # halted system that exits 0 is indistinguishable from a working one,
        # and the whole failure being fixed here is a system that stops trading
        # and reports success.
        return not self.failed and self.reconciliation.ok and not self.halted

    def __str__(self) -> str:
        fired = sum(1 for d in self.decisions if d.fired)
        halted = ", HALTED" if self.halted else ""
        return (
            f"cycle {self.cycle_id}: {len(self.decisions)} decisions, {fired} fired, "
            f"{len(self.submitted)} submitted, {len(self.replayed)} replayed, "
            f"{len(self.cancelled)} cancelled, {len(self.failed)} failed, "
            f"state={self.kill_switch.state.name}{halted}"
        )


def target_to_orders(
    targets: dict[Symbol, Decimal],
    held: dict[Symbol, Decimal],
    *,
    lot_size: Decimal = Decimal(1),
) -> list[tuple[Symbol, OrderSide, Decimal]]:
    """Difference between what is wanted and what is held.

    Rounds *toward* the current position, so a rounding error can only ever
    leave the account closer to where it already is. Rounding the other way
    would let a sequence of tiny rebalances drift the position outward one lot
    at a time.
    """
    if lot_size <= 0:
        raise ValueError(f"lot_size must be positive, got {lot_size}")

    orders: list[tuple[Symbol, OrderSide, Decimal]] = []
    for symbol in sorted({*targets, *held}, key=str):
        delta = targets.get(symbol, Decimal(0)) - held.get(symbol, Decimal(0))
        lots = (abs(delta) / lot_size).to_integral_value(rounding="ROUND_DOWN")
        quantity = lots * lot_size
        if quantity <= 0:
            continue
        orders.append((symbol, OrderSide.BUY if delta > 0 else OrderSide.SELL, quantity))
    return orders


@dataclass(slots=True)
class TradingCycle:
    """Runs one cycle against a broker, journalling as it goes."""

    journal: OrderJournal
    broker: Broker
    kill_switch: KillSwitch
    system: str
    lot_size: Decimal = Decimal(1)

    def observe(self) -> ReconciliationReport:
        """Fold in fills, then make the journal agree with the venue.

        Separate from :meth:`run` because the *decision* layer needs this to
        have happened too: the planner compares recorded stop state against
        venue positions, and doing that before yesterday's fills are on record
        compares against a book the journal does not know it owns.

        Fills first, because a fill is the venue telling us a position exists
        and reconciliation's job is to compare the journal against exactly
        that. Collected after the cycle instead, the sequence was: submit after
        Thursday's close, fill at Friday's open, and Friday's cycle then
        reconciled a journal with no fills on record against a venue holding
        every position — drift on all ten, ``ok`` false, exit code 1 and an
        errors digest, every single time an order filled.
        """
        self.collect_fills()
        return reconcile(self.journal, self.broker)

    def run(
        self,
        cycle_id: str,
        targets: dict[Symbol, Decimal],
        *,
        peak_equity: Decimal | None = None,
        reconciliation: ReconciliationReport | None = None,
    ) -> CycleReport:
        """Reconcile, evaluate risk, and move the account toward ``targets``.

        ``reconciliation`` accepts the result of an :meth:`observe` the caller
        already did, so a cycle that had to reconcile before planning does not
        ask the venue everything twice.
        """
        logger.info("cycle {} starting for system {}", cycle_id, self.system)
        fresh = self.journal.start_cycle(cycle_id)
        if not fresh:
            logger.warning(
                "cycle {} has run before — replaying. Orders already journalled "
                "will not be sent again.",
                cycle_id,
            )

        # 1. The venue is authoritative. Establish that before anything else.
        if reconciliation is None:
            reconciliation = self.observe()

        # 2. Risk, once, before any order exists.
        #
        # The peak must come from the *journal*, not from this moment. Taking
        # the current equity as the peak makes the drawdown identically zero and
        # the kill switch decorative: observed as a 72% drawdown reporting
        # NORMAL while the system tried to buy more. `peak_equity` remains an
        # override for tests and for seeding a fresh journal from a known peak.
        equity = self.broker.get_equity()
        self.journal.record_equity(equity)
        peak = self.journal.peak_equity(at_least=max(peak_equity or equity, equity))
        assert peak is not None  # equity was just recorded
        state = self.kill_switch.evaluate(float(equity), float(peak))
        logger.info(
            "equity {} against peak {} — drawdown {:.2%}, {}",
            equity,
            peak,
            state.drawdown,
            state.state.name,
        )
        report = CycleReport(cycle_id=cycle_id, reconciliation=reconciliation, kill_switch=state)

        # A flatten that already fired stays fired until a human clears it.
        # Re-evaluating the switch instead would find the same drawdown every
        # cycle — the book is cash, so equity cannot recover and the peak cannot
        # fall — and would quietly flatten nothing, forever, exiting 0.
        halt = self.journal.active_halt()
        if halt is not None:
            report.halted = (
                f"halted since {halt.halted_at:%Y-%m-%d %H:%M} UTC on cycle "
                f"{halt.cycle_id}: {halt.reason}"
            )
            logger.error(
                "HALTED — {}. Nothing will be traded until this is cleared "
                "(quantx rearm). Positions are still managed.",
                report.halted,
            )

        if state.state is TradingState.FLATTEN and self.journal.record_halt(cycle_id, state.reason):
            logger.error("kill switch FLATTEN: {} — halting and closing everything", state.reason)

        if state.state is TradingState.FLATTEN or report.halted:
            # Resting orders were decided under conditions that no longer hold.
            # Selling the book while leaving unfilled buys at the venue means
            # they fill at the next open and re-open the very book the switch
            # just ordered closed — and outside market hours, which is when this
            # runs, *every* order is resting.
            self._cancel_resting(report)
            targets = dict.fromkeys(self._held(), Decimal(0))

        self._decide(targets, state, report)
        self._place(cycle_id, report)

        self.journal.end_cycle(cycle_id, "ok" if report.ok else "errors")
        logger.info("{}", report)
        return report

    # -- internals --------------------------------------------------------

    def _fill_window(self) -> datetime:
        """Far enough back to cover every order that could still fill."""
        unresolved = self.journal.unresolved()
        if not unresolved:
            return datetime.now(UTC) - FILL_LOOKBACK
        oldest = min(record.created_at for record in unresolved)
        return oldest - timedelta(minutes=5)  # margin for clock skew at the venue

    def _held(self) -> dict[Symbol, Decimal]:
        return {s: p.quantity for s, p in self.broker.get_positions().items()}

    def committed(self) -> dict[Symbol, Decimal]:
        """Positions held *plus* quantity already working at the venue.

        This is what a target has to be compared against. Comparing against
        holdings alone ignores the orders in flight, and this system spends
        most of its life with orders in flight and no positions: it submits
        after the close, so the book is resting until the next open, and across
        a weekend that is three days. The next cycle derives new
        ``client_order_id``s from its own cycle id, so the per-order replay
        guard does not catch it — it sees a flat account and sends the whole
        book again, arriving at double the intended size.
        """
        committed = self._held()
        for symbol, quantity in self.journal.working_quantity().items():
            committed[symbol] = committed.get(symbol, Decimal(0)) + quantity
        return committed

    def _cancel_resting(self, report: CycleReport) -> None:
        """Pull every order still live at the venue.

        A cancel that fails is logged and the order left ``SUBMITTED``: it may
        still fill, and pretending otherwise would put the journal ahead of the
        venue, which is the one direction it must never go.
        """
        for record in self.journal.unresolved():
            if record.broker_order_id is None:
                continue
            try:
                self.broker.cancel(record.broker_order_id)
            except Exception as exc:
                logger.error(
                    "could not cancel {} at the venue: {}. It may still fill.",
                    record.client_order_id,
                    exc,
                )
                report.failed[record.client_order_id] = f"cancel failed: {exc}"
                continue
            self.journal.update(
                record.client_order_id,
                OrderState.CANCELLED,
                reason="flatten: pulled by kill switch",
            )
            report.cancelled.append(record.client_order_id)
            logger.warning(
                "cancelled resting {} {} {}", record.side.value, record.quantity, record.symbol
            )

    def _decide(
        self, targets: dict[Symbol, Decimal], state: KillSwitchState, report: CycleReport
    ) -> None:
        held = self._held()
        committed = self.committed()
        for symbol, side, quantity in target_to_orders(targets, committed, lot_size=self.lot_size):
            opening = (side is OrderSide.BUY and committed.get(symbol, Decimal(0)) >= 0) or (
                side is OrderSide.SELL and committed.get(symbol, Decimal(0)) <= 0
            )
            skipped = ""
            if opening and not state.allows_new_entries:
                skipped = f"kill switch {state.state.name}: {state.reason}"

            working = committed.get(symbol, Decimal(0)) - held.get(symbol, Decimal(0))
            report.decisions.append(
                Decision(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    reason=f"target {targets.get(symbol, Decimal(0))} vs held "
                    f"{held.get(symbol, Decimal(0))}"
                    + (f" plus {working} working" if working else ""),
                    skipped_because=skipped,
                )
            )

        for decision in report.decisions:
            if decision.fired:
                logger.info(
                    "decision {} {} {} — {}",
                    decision.side.value if decision.side else "-",
                    decision.quantity,
                    decision.symbol,
                    decision.reason,
                )
            else:
                # The line that answers "why didn't it trade?" the next morning.
                logger.info(
                    "decision skipped {} {} — {}",
                    decision.symbol,
                    decision.reason,
                    decision.skipped_because,
                )

    def _place(self, cycle_id: str, report: CycleReport) -> None:
        for decision in report.decisions:
            if not decision.fired or decision.side is None:
                continue

            key = client_order_id(cycle_id, self.system, decision.symbol, decision.side)
            order = Order(
                symbol=decision.symbol,
                side=decision.side,
                quantity=decision.quantity,
                client_order_id=key,
                order_type=OrderType.MARKET,
            )

            existing = self.journal.get(key)
            if existing is not None and existing.state is not OrderState.INTENT:
                # Sent on an earlier run of this same cycle. Reconciliation has
                # already established its true state; sending again would be the
                # duplicate this whole design exists to prevent.
                report.replayed.append(key)
                logger.info("{} already {} — not resending", key, existing.state.value)
                continue

            # ---- the survivable window: on disk before it is on the wire ----
            self.journal.record_intent(
                order, cycle_id, venue=self.broker.name, reason=decision.reason
            )
            self._submit(order, report)

    def _submit(self, order: Order, report: CycleReport) -> None:
        key = order.client_order_id
        try:
            venue_id = self.broker.submit(order)
        except OrderRejectedError as exc:
            # The venue answered, and the answer was no. Terminal.
            self.journal.update(key, OrderState.REJECTED, reason=str(exc))
            report.failed[key] = str(exc)
            logger.error(
                "rejected {} {} {}: {}", order.side.value, order.quantity, order.symbol, exc
            )
        except Exception as exc:
            # The venue did not answer. It may or may not have the order, and
            # only it can say — which is exactly what UNKNOWN means.
            self.journal.update(key, OrderState.UNKNOWN, reason=f"{type(exc).__name__}: {exc}")
            report.failed[key] = f"{type(exc).__name__}: {exc}"
            logger.error(
                "submission of {} did not complete: {}. Left UNKNOWN for reconciliation.",
                key,
                exc,
            )
        else:
            self.journal.update(key, OrderState.SUBMITTED, broker_order_id=venue_id)
            report.submitted.append(key)
            logger.info(
                "submitted {} {} {} as {}", order.side.value, order.quantity, order.symbol, venue_id
            )

    def collect_fills(self, since: datetime | None = None) -> int:
        """Fold venue fills into the journal. Returns how many were applied.

        The default window reaches back to the oldest order still awaiting
        resolution, not to midnight. A cycle runs after the close and can be
        restarted the next morning; a midnight default would then never see its
        own fills, and those orders would sit in ``SUBMITTED`` permanently while
        the position they created went unrecorded.
        """
        moment = since or self._fill_window()
        applied = 0
        for fill in self.broker.get_fills(moment):
            if self.journal.get(fill.client_order_id) is None:
                logger.warning(
                    "fill for {} which this process never journalled — manual trade?",
                    fill.client_order_id,
                )
                continue
            # Idempotent on the fill's identity: venues re-report the same fill
            # from every query, and adding it again each cycle would inflate the
            # recorded quantity past what was ordered.
            if self.journal.record_fill(fill):
                applied += 1
        return applied
