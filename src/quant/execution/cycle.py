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

from quant.execution.broker import Broker, OrderRejectedError
from quant.execution.ids import client_order_id
from quant.execution.journal import OrderJournal
from quant.execution.reconcile import ReconciliationReport, reconcile
from quant.execution.state import OrderState
from quant.risk.kill_switch import KillSwitch, KillSwitchState, TradingState
from quant.types import ClientOrderId, Order, OrderSide, OrderType, Symbol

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

    @property
    def ok(self) -> bool:
        return not self.failed and self.reconciliation.ok

    def __str__(self) -> str:
        fired = sum(1 for d in self.decisions if d.fired)
        return (
            f"cycle {self.cycle_id}: {len(self.decisions)} decisions, {fired} fired, "
            f"{len(self.submitted)} submitted, {len(self.replayed)} replayed, "
            f"{len(self.failed)} failed, state={self.kill_switch.state.name}"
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

    def run(
        self,
        cycle_id: str,
        targets: dict[Symbol, Decimal],
        *,
        peak_equity: Decimal | None = None,
    ) -> CycleReport:
        """Reconcile, evaluate risk, and move the account toward ``targets``."""
        logger.info("cycle {} starting for system {}", cycle_id, self.system)
        fresh = self.journal.start_cycle(cycle_id)
        if not fresh:
            logger.warning(
                "cycle {} has run before — replaying. Orders already journalled "
                "will not be sent again.",
                cycle_id,
            )

        # 1. The venue is authoritative. Establish that before anything else.
        reconciliation = reconcile(self.journal, self.broker)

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

        if state.state is TradingState.FLATTEN:
            targets = dict.fromkeys(self._held(), Decimal(0))
            logger.error("kill switch FLATTEN: {} — closing everything", state.reason)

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

    def _decide(
        self, targets: dict[Symbol, Decimal], state: KillSwitchState, report: CycleReport
    ) -> None:
        held = self._held()
        for symbol, side, quantity in target_to_orders(targets, held, lot_size=self.lot_size):
            opening = (side is OrderSide.BUY and held.get(symbol, Decimal(0)) >= 0) or (
                side is OrderSide.SELL and held.get(symbol, Decimal(0)) <= 0
            )
            skipped = ""
            if opening and not state.allows_new_entries:
                skipped = f"kill switch {state.state.name}: {state.reason}"

            report.decisions.append(
                Decision(
                    symbol=symbol,
                    side=side,
                    quantity=quantity,
                    reason=f"target {targets.get(symbol, Decimal(0))} vs held "
                    f"{held.get(symbol, Decimal(0))}",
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
            self.journal.record_intent(order, cycle_id, reason=decision.reason)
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
