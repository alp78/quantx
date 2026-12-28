"""The ``DataProvider`` interface.

Every source of bars implements this, so swapping a crypto venue for an equity
vendor is a constructor change rather than a rewrite. It is deliberately narrow:
fetch bars for one symbol over one window, and say what you actually returned.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

import pandas as pd

from quantx.types import Symbol, Timeframe

__all__ = ["DataProvider", "FetchResult"]


@dataclass(frozen=True, slots=True)
class FetchResult:
    """Bars, plus what was *asked for*.

    Carrying the request alongside the response is what makes the coverage check
    possible. Some venues silently ignore ``since`` and return only recent bars —
    Kraken does exactly this, capping at ~720 regardless of what you request.
    Without the original request there is no way to notice.
    """

    bars: pd.DataFrame
    symbol: Symbol
    timeframe: Timeframe
    requested_since: datetime
    requested_until: datetime
    provider: str

    @property
    def is_empty(self) -> bool:
        return self.bars.empty

    @property
    def actual_since(self) -> datetime | None:
        """Earliest bar actually returned."""
        return self._bound(0)

    @property
    def actual_until(self) -> datetime | None:
        """Latest bar actually returned."""
        return self._bound(-1)

    def _bound(self, position: int) -> datetime | None:
        if self.is_empty:
            return None
        # pandas-stubs types DatetimeIndex.__getitem__ as returning a
        # DatetimeIndex; at runtime a scalar position yields a Timestamp.
        ts: pd.Timestamp = self.bars.index[position]  # pyright: ignore[reportAssignmentType]
        return ts.to_pydatetime()


@runtime_checkable
class DataProvider(Protocol):
    """Source of OHLCV bars."""

    @property
    def name(self) -> str:
        """Stable identifier, used as the storage partition key."""
        ...

    def fetch_ohlcv(
        self,
        symbol: Symbol,
        timeframe: Timeframe,
        since: datetime,
        until: datetime,
    ) -> FetchResult:
        """Return bars in ``[since, until]``.

        The returned frame must have a tz-aware UTC ``DatetimeIndex`` named
        ``timestamp``, columns exactly ``OHLCV_COLUMNS``, be sorted ascending,
        and contain no duplicate timestamps. Callers should still run
        :func:`quantx.data.quality.check` — providers are not trusted.
        """
        ...

    def list_symbols(self) -> list[Symbol]:
        """Symbols available from this provider."""
        ...
