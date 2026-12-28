"""Your picks, under the engine's risk rules.

The two trend systems decide *what* to hold from a ranking of the whole
market. This one does not decide that at all: the candidates are the symbols a
person picked, in the order they picked them. Everything after the choice is
the same machinery the trend systems use, and that is the point —

    Entry     each pick, first picked first, as slots and cash allow
    Stop      20% below the fill, then 20% below the highest close since
    Sizing    2% of equity at risk; with a 20% stop that is a tenth of the
              account per pick, which is also the cap
    Book      ten positions

No market filter and no setup rule. Whether now is a good moment to own the
stock is the judgement the person made by picking it; a filter that quietly
overrode it would make the pick mean "maybe". What the engine adds is what a
person is bad at: the same size every time, a stop that only moves up, and
selling when it is hit.

There is no backtest of this system and there cannot be one — its edge, if it
has one, is in choices that have not been made yet. The numbers in
``docs/LANDSCAPE.md`` describe the trend systems and say nothing about picks.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from quantx.research.panel import Panel
from quantx.strategies.bensdorp import TrendSystemBase
from quantx.types import Symbol

__all__ = ["UserPicks"]


@dataclass(slots=True)
class UserPicks(TrendSystemBase):
    picks: tuple[Symbol, ...] = ()
    """What may be bought, in the order it was picked."""

    _trailing: float = 0.20

    @property
    def name(self) -> str:
        return "Picks: your choices, under the engine's stops and sizing"

    @property
    def trailing_stop_pct(self) -> float:
        return self._trailing

    @property
    def _rank_ascending(self) -> bool:
        return True  # first picked, first bought

    def prepare(self, panel: Panel, benchmark: pd.Series | None) -> None:
        del benchmark  # no market filter: see the module docstring
        order = {symbol: float(place) for place, symbol in enumerate(self.picks)}
        chosen = np.array([symbol in order for symbol in panel.symbols], dtype=np.float64)
        place = np.array([order.get(symbol, np.nan) for symbol in panel.symbols], dtype=np.float64)

        tradable = panel.tradable.to_numpy(dtype=np.float64)
        eligible = pd.DataFrame(tradable * chosen, index=panel.index, columns=panel.close.columns)
        rank = pd.DataFrame(
            np.tile(place, (panel.n_bars, 1)), index=panel.index, columns=panel.close.columns
        )
        # No ATR: the first stop is a fixed fraction of the fill.
        self._cache(panel, eligible, rank, rank)

    def initial_stop(self, symbol: Symbol, i: int, fill_price: float) -> float:
        del symbol, i
        return fill_price * (1.0 - self._trailing)
