"""THE WEEK 10-12 GATE.

    Kill the process mid-cycle; it recovers with no duplicate orders.

These tests spawn a real subprocess and send it a real ``SIGKILL``. Nothing is
mocked and no exception is simulated, because the failure being guarded against
is precisely the one an exception cannot reproduce: no unwinding, no ``finally``,
no flush, no chance to write anything down. A test that raises inside the
process is testing error handling; this is testing durability.

Two moments matter, and they fail in opposite directions:

* **After the venue accepted, before the journal knew.** The order exists and
  the process has no record of it. Naive recovery re-sends and doubles the
  position. This is the expensive one.
* **After the journal wrote the intent, before the venue saw it.** The intent
  exists and the order does not. Naive recovery assumes it went and skips it,
  leaving the account short of its target — a silent failure to trade.

Only asking the venue distinguishes them, which is what reconciliation does.

Windows has no ``SIGKILL``, and the same thing under another name: any signal
number handed to ``os.kill`` there ends the process through ``TerminateProcess``,
which is exactly as abrupt — no unwinding, no flush — and reports the number as
the exit code instead of its negative.
"""

from __future__ import annotations

import subprocess
import sys
import textwrap
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from quantx.execution.ids import client_order_id
from quantx.execution.journal import OrderJournal
from quantx.execution.paper import PaperBroker
from quantx.execution.state import OrderState
from quantx.types import OrderSide, Symbol

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
KILLED = 9 if sys.platform == "win32" else -9
CYCLE = "20260731"
SYMBOL = "AAA"
TARGET = 10

DRIVER = '''
import os, signal, sys
from decimal import Decimal
from pathlib import Path

from quantx.execution.cycle import TradingCycle
from quantx.execution.journal import OrderJournal
from quantx.execution.paper import PaperBroker
from quantx.risk.kill_switch import KillSwitch
from quantx.types import Symbol

state = Path(sys.argv[1])
mode = sys.argv[2]
KILL = getattr(signal, "SIGKILL", 9)

broker = PaperBroker(
    cash=Decimal("100000"),
    fee_rate=Decimal("0"),
    slippage_rate=Decimal("0"),
    state_path=state / "broker.json",
)
broker.set_price(Symbol("{symbol}"), Decimal("100"))


class Crashing:
    """Delegates to the paper broker, dying at a chosen instant."""

    def __init__(self, inner, when):
        self._inner, self._when = inner, when

    def __getattr__(self, item):
        return getattr(self._inner, item)

    @property
    def name(self):
        return self._inner.name

    def submit(self, order):
        if self._when == "before":
            # The venue never hears about it. The journal already says INTENT.
            os.kill(os.getpid(), KILL)
        order_id = self._inner.submit(order)
        if self._when == "after":
            # The venue has it and has persisted it. The caller never finds out.
            os.kill(os.getpid(), KILL)
        return order_id


journal = OrderJournal(state / "orders.sqlite")
cycle = TradingCycle(
    journal=journal,
    broker=Crashing(broker, mode) if mode in ("before", "after") else broker,
    kill_switch=KillSwitch(),
    system="gate",
)
report = cycle.run("{cycle}", {{Symbol("{symbol}"): Decimal("{target}")}})
cycle.collect_fills()
print("SUBMITTED", len(report.submitted), "REPLAYED", len(report.replayed))
'''


def driver(tmp_path: Path) -> Path:
    path = tmp_path / "driver.py"
    path.write_text(
        textwrap.dedent(DRIVER).format(symbol=SYMBOL, cycle=CYCLE, target=TARGET).lstrip()
    )
    return path


def run(script: Path, state: Path, mode: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script), str(state), mode],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


def venue(state: Path) -> PaperBroker:
    """Reopen the venue from disk, as a separate process would see it."""
    return PaperBroker(state_path=state / "broker.json")


@pytest.mark.parametrize("moment", ["after", "before"])
def test_a_killed_cycle_recovers_without_duplicating_the_order(tmp_path: Path, moment: str):
    """The gate, at both dangerous instants."""
    script = driver(tmp_path)

    killed = run(script, tmp_path, moment)
    assert killed.returncode == KILLED, (
        f"expected a hard kill, got {killed.returncode}. stderr:\n{killed.stderr[-2000:]}"
    )

    # What the venue actually holds, independent of anything the dead process
    # believed. This is the number that costs money if it is wrong.
    after_crash = venue(tmp_path)
    fills_before = len(after_crash.get_fills(_epoch()))
    assert fills_before == (1 if moment == "after" else 0)

    recovered = run(script, tmp_path, "normal")
    assert recovered.returncode == 0, recovered.stderr[-2000:]

    final = venue(tmp_path)
    fills = final.get_fills(_epoch())
    assert len(fills) == 1, (
        f"expected exactly one fill after recovery, got {len(fills)}: "
        f"{[(str(f.client_order_id), str(f.quantity)) for f in fills]}"
    )
    assert final.get_positions()[Symbol(SYMBOL)].quantity == Decimal(TARGET)


def test_the_journal_holds_the_intent_even_when_the_venue_never_saw_it(tmp_path: Path):
    """The intent must be on disk *before* the wire, or recovery is guesswork."""
    script = driver(tmp_path)
    killed = run(script, tmp_path, "before")
    assert killed.returncode == KILLED

    records = OrderJournal(tmp_path / "orders.sqlite").unresolved()
    assert len(records) == 1, "the intent was not journalled before submission"
    assert records[0].state is OrderState.INTENT
    assert records[0].symbol == Symbol(SYMBOL)
    assert records[0].quantity == Decimal(TARGET)


def test_recovery_adopts_the_venues_order_rather_than_resending(tmp_path: Path):
    """After a crash past the venue, the journal must learn from the venue."""
    script = driver(tmp_path)
    assert run(script, tmp_path, "after").returncode == KILLED

    journal = OrderJournal(tmp_path / "orders.sqlite")
    assert journal.unresolved()[0].state is OrderState.INTENT

    assert run(script, tmp_path, "normal").returncode == 0

    resolved = OrderJournal(tmp_path / "orders.sqlite")
    assert not [r for r in resolved.unresolved() if r.state is OrderState.INTENT]
    assert len(venue(tmp_path).get_fills(_epoch())) == 1


def test_rerunning_a_completed_cycle_changes_nothing(tmp_path: Path):
    """Idempotence of the whole cycle, not just of one submission."""
    script = driver(tmp_path)
    assert run(script, tmp_path, "normal").returncode == 0
    first = venue(tmp_path).get_positions()[Symbol(SYMBOL)].quantity

    for _ in range(3):
        assert run(script, tmp_path, "normal").returncode == 0

    final = venue(tmp_path)
    assert len(final.get_fills(_epoch())) == 1
    assert final.get_positions()[Symbol(SYMBOL)].quantity == first


def test_the_same_decision_always_derives_the_same_id(tmp_path: Path):
    """The property everything above rests on."""
    args = (CYCLE, "gate", Symbol(SYMBOL), OrderSide.BUY)
    assert client_order_id(*args) == client_order_id(*args)
    assert client_order_id(*args) != client_order_id(
        "20260801", "gate", Symbol(SYMBOL), OrderSide.BUY
    )
    assert client_order_id(*args) != client_order_id(CYCLE, "other", Symbol(SYMBOL), OrderSide.BUY)
    assert client_order_id(*args) != client_order_id(CYCLE, "gate", Symbol("BBB"), OrderSide.BUY)
    assert client_order_id(*args) != client_order_id(CYCLE, "gate", Symbol(SYMBOL), OrderSide.SELL)
    assert len(client_order_id(*args)) <= 36


def _epoch() -> datetime:
    return EPOCH
