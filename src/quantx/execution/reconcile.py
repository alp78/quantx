"""Reconciliation.

Runs before anything else, every start, without exception. Its job is to make
the journal agree with the venue, and its guiding assumption is that **the venue
is authoritative and this process is not.** Local state is a cache that may have
died at any instant; the venue holds the money.

The dangerous row is an ``INTENT`` or ``UNKNOWN``: the process wrote down what
it meant to do and then stopped knowing what happened. There are exactly two
truths and they are distinguished by asking, never by guessing:

* the venue has the ``client_order_id`` — it landed. Adopt the venue's view.
* the venue does not — it never landed. Return it to ``INTENT`` for the cycle
  to place normally, or leave it for a human if it is too old to be safe.

**Resubmitting is not this module's job.** Reconciliation only establishes what
is true. The decision to act on a stale intent belongs to the cycle, which knows
whether the signal still holds — a two-day-old intent to buy a stock that has
since dropped 20% must not be executed just because it was written down.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from loguru import logger

from quantx.execution.broker import Broker
from quantx.execution.journal import OrderJournal
from quantx.execution.state import OrderRecord, OrderState
from quantx.types import ClientOrderId, Position, Symbol

__all__ = ["STALE_INTENT_AGE", "ReconciliationReport", "VenueMismatchError", "reconcile"]


class VenueMismatchError(RuntimeError):
    """The journal holds orders belonging to a broker other than this one.

    Reconciliation's whole method is to ask the broker "do you have this
    order?" and to treat "no" as proof it never landed. Asked of the *wrong*
    broker, every answer is no, and the correct-looking conclusion is that
    every live order was never sent — which is how ten resting Alpaca orders
    got rewritten to ``INTENT`` by a status script defaulting to the paper
    broker. Left alone for thirty-six hours they would then have been marked
    stale and placed a second time.

    Refusing is the only safe answer: the journal and the broker disagree about
    what account is being managed, and no amount of asking this broker can
    settle it.
    """


#: An intent older than this is not resubmitted automatically. A signal computed
#: on Monday's close is not a reason to trade on Wednesday, and the most common
#: cause of a multi-day-old intent is an outage that also needs a human.
STALE_INTENT_AGE = timedelta(hours=36)


@dataclass(slots=True)
class ReconciliationReport:
    adopted: list[ClientOrderId] = field(default_factory=list)
    """Landed at the venue after all; the journal now reflects the venue."""

    never_sent: list[ClientOrderId] = field(default_factory=list)
    """Confirmed absent at the venue; safe for the cycle to place."""

    stale: list[ClientOrderId] = field(default_factory=list)
    """Confirmed absent but too old to act on. Needs a human."""

    drift: dict[Symbol, tuple[str, str]] = field(default_factory=dict)
    """Positions the venue reports that the journal does not explain."""

    @property
    def ok(self) -> bool:
        return not self.stale and not self.drift

    def __str__(self) -> str:
        return (
            f"{len(self.adopted)} adopted, {len(self.never_sent)} never sent, "
            f"{len(self.stale)} stale, {len(self.drift)} position(s) drifting"
        )


def reconcile(
    journal: OrderJournal,
    broker: Broker,
    *,
    now: datetime | None = None,
    stale_after: timedelta = STALE_INTENT_AGE,
) -> ReconciliationReport:
    """Make the journal agree with the venue. Call before every cycle."""
    moment = now or datetime.now(UTC)
    report = ReconciliationReport()

    unresolved = journal.unresolved()
    _check_venue(unresolved, broker)

    for record in unresolved:
        # Rows written before the venue was recorded are claimed by the first
        # broker to reconcile them. _check_venue has already established that
        # no *other* venue is named here, so this cannot steal another
        # account's order.
        if not record.venue:
            journal.adopt_venue(record.client_order_id, broker.name)
        _resolve(journal, broker, record, report, now=moment, stale_after=stale_after)

    _check_positions(journal, broker, report)

    level = logger.info if report.ok else logger.warning
    level("reconciliation: {}", report)
    return report


def _check_venue(records: Sequence[OrderRecord], broker: Broker) -> None:
    """Refuse to reconcile someone else's orders.

    Checked across the whole worklist before a single row is touched, because
    the damage from getting this wrong is done by the first write.
    """
    foreign = sorted({r.venue for r in records if r.venue and r.venue != broker.name})
    if not foreign:
        return
    raise VenueMismatchError(
        f"journal holds unresolved orders from {', '.join(foreign)} but this is "
        f"{broker.name!r}. Reconciling would mark them never-sent and, once stale, "
        "place them again at the venue that already holds them. Point the tool at "
        "the right venue, or use a different --state-dir."
    )


def _resolve(
    journal: OrderJournal,
    broker: Broker,
    record: OrderRecord,
    report: ReconciliationReport,
    *,
    now: datetime,
    stale_after: timedelta,
) -> None:
    venue_id = broker.get_order_id(record.client_order_id)

    if venue_id is not None:
        # It landed. Whatever this process believed, the venue has it.
        if record.state is OrderState.INTENT or record.state is OrderState.UNKNOWN:
            journal.update(
                record.client_order_id,
                OrderState.SUBMITTED,
                broker_order_id=venue_id,
                reason="adopted from venue during reconciliation",
            )
            report.adopted.append(record.client_order_id)
            logger.warning(
                "{} was {} locally but exists at the venue as {} — adopted",
                record.client_order_id,
                record.state.value,
                venue_id,
            )
        return

    # Absent at the venue. Only now is it safe to say it never went.
    if now - record.created_at > stale_after:
        journal.update(
            record.client_order_id,
            OrderState.CANCELLED,
            reason=f"stale: {record.state.value} since {record.created_at.isoformat()}",
        )
        report.stale.append(record.client_order_id)
        logger.error(
            "{} sat in {} since {} and never reached the venue — cancelled, needs review",
            record.client_order_id,
            record.state.value,
            record.created_at.isoformat(),
        )
        return

    if record.state is not OrderState.INTENT:
        journal.update(
            record.client_order_id,
            OrderState.INTENT,
            reason="confirmed absent at the venue",
        )
    report.never_sent.append(record.client_order_id)


def _check_positions(journal: OrderJournal, broker: Broker, report: ReconciliationReport) -> None:
    """Compare venue positions against what the journal's fills imply.

    A mismatch means something moved the account that this process did not do:
    a manual trade, a liquidation, a fill the journal never saw. It is reported
    rather than corrected — automatically trading to close a gap you do not
    understand is how a bug becomes a loss.
    """
    positions: dict[Symbol, Position] = broker.get_positions()
    journalled = journal.net_quantity()
    baseline = journal.baseline()

    # Anything explicitly accepted as not this process's doing is added to what
    # the journal accounts for. Without it a single unexplained position is
    # reported on every cycle forever — and, once closed, inverts to a negative
    # discrepancy and is reported forever after that. Permanent warnings are
    # warnings nobody reads, which costs more than the noise itself.
    expected_by_symbol = dict(journalled)
    for symbol, quantity in baseline.items():
        expected_by_symbol[symbol] = expected_by_symbol.get(symbol, Decimal(0)) + quantity

    for symbol, position in positions.items():
        expected = expected_by_symbol.get(symbol)
        if expected != position.quantity:
            report.drift[symbol] = (
                "none" if expected is None else str(expected),
                str(position.quantity),
            )

    for symbol, quantity in expected_by_symbol.items():
        if symbol not in positions and quantity != 0:
            report.drift[symbol] = (str(quantity), "none")

    for symbol, (expected, actual) in report.drift.items():
        logger.warning(
            "position drift on {}: journal says {}, venue says {}", symbol, expected, actual
        )
