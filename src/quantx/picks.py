"""The stocks a person has chosen for QuantX to trade.

``state/picks.json`` is the one place where a human decision enters the order
path. A model may *recommend* — :mod:`quantx.ai.recommend` writes its shortlist
to a different file and stops — but only :meth:`PickBook.add` puts a symbol
here, and only a person calls it. The cycle trades what is in this file and
nothing else.

A pick has a short life:

``active``
    Bought when a slot and the cash are free, then held under a trailing stop.
``selling``
    Removed by its owner. The next cycle closes the position, if there is one.
``closed``
    Out, with the reason. **A closed pick is never bought back on its own.**
    The stop that took it out is the system saying it was wrong about the
    timing; buying it again the following night because it is "still a pick"
    would turn every stop into a round trip. Picking it again is a decision,
    and it is the owner's.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection, Iterator, Mapping
from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

from quantx.types import Symbol

__all__ = ["Pick", "PickBook", "as_symbol"]

ACTIVE, SELLING, CLOSED = "active", "selling", "closed"

#: A US ticker as the data vendor writes it: letters, then optionally a class
#: after a dash (``BRK-B``). Deliberately strict — this string becomes an order.
_TICKER = re.compile(r"[A-Z][A-Z0-9]{0,5}(-[A-Z])?")


def as_symbol(text: str) -> Symbol:
    """``nvda``, ``NVDA`` or ``NVDA.US`` → ``NVDA.US``; anything else is refused.

    US-listed only: Alpaca, the one broker QuantX places orders with, trades
    nothing else, and a symbol the broker cannot open is not a pick, it is a
    slot that stays empty for a reason nobody remembers.
    """
    # A share class after a dot is how a broker writes it (BRK.B); the data
    # vendor, whose convention the rest of QuantX uses, writes BRK-B.
    ticker = text.strip().upper().removesuffix(".US").replace(".", "-")
    if not _TICKER.fullmatch(ticker):
        raise ValueError(
            f"'{text}' is not a US ticker. Use the symbol as it is listed, "
            "for example NVDA, SPY or BRK-B."
        )
    return Symbol(f"{ticker}.US")


@dataclass(frozen=True, slots=True)
class Pick:
    symbol: Symbol
    added: str
    """The day it was picked, ISO format."""

    source: str = "you"
    """``you``, or ``ai`` when it was taken from a recommendation. Either way a
    person chose it; this records where the idea came from."""

    note: str = ""
    status: str = ACTIVE
    closed: str | None = None
    closed_reason: str | None = None


class PickBook:
    """The picks file. Written whole and swapped into place."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._picks: dict[Symbol, Pick] = {}
        if path.is_file():
            try:
                raw: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as exc:
                raise SystemExit(
                    f"{path} is not readable ({exc}). It is the list of stocks you picked; "
                    "restore it from a backup, or delete it and pick again."
                ) from exc
            for entry in raw.get("picks", []):
                pick = Pick(**{**entry, "symbol": Symbol(entry["symbol"])})
                self._picks[pick.symbol] = pick

    # -- reading ---------------------------------------------------------------

    def __iter__(self) -> Iterator[Pick]:
        return iter(self._picks.values())

    def __len__(self) -> int:
        return len(self._picks)

    def get(self, symbol: Symbol) -> Pick | None:
        return self._picks.get(symbol)

    def active(self) -> tuple[Symbol, ...]:
        """What may be bought, in the order it was picked: first picked, first served."""
        return tuple(p.symbol for p in self._picks.values() if p.status == ACTIVE)

    def selling(self) -> tuple[Symbol, ...]:
        return tuple(p.symbol for p in self._picks.values() if p.status == SELLING)

    # -- a person's decisions --------------------------------------------------

    def add(self, symbol: Symbol, *, today: date, source: str = "you", note: str = "") -> Pick:
        """Pick a symbol, or pick it again. Goes to the back of the queue."""
        current = self._picks.get(symbol)
        if current is not None and current.status == ACTIVE:
            return current  # already picked: it keeps its place
        self._picks.pop(symbol, None)
        pick = Pick(symbol=symbol, added=today.isoformat(), source=source, note=note)
        self._picks[symbol] = pick
        return pick

    def remove(self, symbol: Symbol, *, today: date, keep_position: bool = False) -> Pick | None:
        """Stop trading a symbol. Its position is sold unless ``keep_position``."""
        current = self._picks.get(symbol)
        if current is None or current.status == CLOSED:
            return current
        if keep_position:
            changed = replace(
                current,
                status=CLOSED,
                closed=today.isoformat(),
                closed_reason="removed, position left under its stop",
            )
        else:
            changed = replace(current, status=SELLING)
        self._picks[symbol] = changed
        return changed

    # -- what a cycle decided --------------------------------------------------

    def settle(self, exits: Mapping[Symbol, str], *, today: date) -> list[Pick]:
        """Retire every pick the plan is closing. Returns the ones retired.

        Called **before** the orders are sent, and saved. If the process dies
        in between, the worst case is a position still held under its stop and
        a pick already retired — the safe way round. The other order could buy
        back tomorrow what was stopped out tonight.
        """
        retired: list[Pick] = []
        for symbol, pick in list(self._picks.items()):
            if pick.status == CLOSED:
                continue
            reason = exits.get(symbol)
            if reason is None and pick.status == SELLING:
                reason = "removed"  # nothing was held; there is nothing to sell
            if reason is None:
                continue
            closed = replace(pick, status=CLOSED, closed=today.isoformat(), closed_reason=reason)
            self._picks[symbol] = closed
            retired.append(closed)
        return retired

    def symbols_to_load(self, held: Collection[Symbol]) -> list[Symbol]:
        """Every symbol tonight's plan needs prices for, picks first."""
        wanted = [*self.active(), *self.selling()]
        return [*wanted, *sorted((s for s in held if s not in wanted), key=str)]

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".json.tmp")
        payload = {"picks": [asdict(pick) for pick in self._picks.values()]}
        temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temporary.replace(self.path)
