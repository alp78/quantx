"""One symbol, everything known about it.

The chart this feeds is the point of the whole dashboard: an OHLC series with
**the system's own reasoning drawn on it** — the trend filter it had to clear,
the RSI that ranked it, the ATR band its stop was sized from, and the actual
fills and stop level from the order journal.

That last part is what a general market dashboard cannot show. A candlestick
chart with a moving average is available anywhere; a candlestick chart with
*your* entry, *your* stop and the indicator values that caused both is only
computable here, because only this process knows what it decided and why.

Indicators are computed with the **same functions the strategy uses**, imported
from :mod:`quantx.strategies.indicators` rather than reimplemented. A dashboard
that draws its own RSI is a dashboard that will eventually disagree with the
system it is supposed to be explaining, and the disagreement would be invisible.

Read-only throughout: bars come from the parquet store, positions and fills from
the journal opened ``mode=ro``.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from quantx.data.store import BarStore
from quantx.research.panel import Panel
from quantx.strategies.bensdorp import LongTrendLowVolatility
from quantx.strategies.indicators import atr_frame, historic_volatility, rsi_frame, sma
from quantx.types import Symbol, Timeframe

__all__ = ["Instrument", "InstrumentReader", "Marker"]

#: Enough history for a 200-day trend line to exist from the first drawn bar,
#: plus room to see the trade that is being explained.
_WARMUP = 260


@dataclass(frozen=True, slots=True)
class Marker:
    """A fill, placed on the chart at the bar it happened on."""

    time: str
    side: str
    price: float
    quantity: float
    cycle_id: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "time": self.time,
            "side": self.side,
            "price": self.price,
            "quantity": self.quantity,
            "cycle": self.cycle_id,
        }


@dataclass(frozen=True, slots=True)
class Instrument:
    """Everything the inspector draws for one symbol."""

    symbol: Symbol
    bars: list[dict[str, Any]]
    indicators: dict[str, list[dict[str, Any]]]
    markers: list[Marker]
    position: dict[str, Any] | None
    stats: dict[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "symbol": str(self.symbol),
            "bars": self.bars,
            "indicators": self.indicators,
            "markers": [m.as_dict() for m in self.markers],
            "position": self.position,
            "stats": self.stats,
        }


def _series(index: pd.DatetimeIndex, values: pd.Series) -> list[dict[str, Any]]:
    """A ``[{time, value}]`` list, skipping the NaNs a warmup window leaves.

    Emitting NaN as ``null`` would make lightweight-charts draw a gap; dropping
    the point lets the line simply start where the indicator becomes defined,
    which is the truth about a rolling window.
    """
    out: list[dict[str, Any]] = []
    for stamp, value in zip(index, values, strict=False):
        if value is None or not np.isfinite(value):
            continue
        out.append({"time": f"{stamp:%Y-%m-%d}", "value": round(float(value), 4)})
    return out


class InstrumentReader:
    """Builds :class:`Instrument` snapshots. Reads; never writes."""

    def __init__(self, parquet_dir: Path, journal_path: Path) -> None:
        self.store = BarStore(parquet_dir)
        self.journal_path = Path(journal_path)
        self._strategy = LongTrendLowVolatility()

    # -- journal ----------------------------------------------------------

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        if not self.journal_path.is_file():
            return []
        conn = sqlite3.connect(f"file:{self.journal_path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            return conn.execute(sql, params).fetchall()
        except sqlite3.OperationalError:
            return []
        finally:
            conn.close()

    def traded_symbols(self) -> list[str]:
        """Everything this account has ever had an order for, held first.

        Sourced from the journal rather than from the universe: the inspector is
        for looking at what the system actually did, and 21,570 symbols in a
        dropdown is not a feature.
        """
        held = {r["symbol"] for r in self._rows("SELECT symbol FROM positions")}
        ordered = [r["symbol"] for r in self._rows("SELECT DISTINCT symbol FROM orders")]
        return sorted(held) + sorted(set(ordered) - held)

    def _markers(self, symbol: Symbol) -> list[Marker]:
        rows = self._rows(
            """
            SELECT o.side, o.cycle_id, f.quantity, f.price, f.timestamp
              FROM fills f JOIN orders o ON o.client_order_id = f.client_order_id
             WHERE o.symbol = ?
             ORDER BY f.timestamp
            """,
            (str(symbol),),
        )
        markers: list[Marker] = []
        for row in rows:
            stamp = datetime.fromisoformat(row["timestamp"])
            markers.append(
                Marker(
                    time=f"{stamp:%Y-%m-%d}",
                    side="buy" if str(row["side"]).lower().startswith("b") else "sell",
                    price=float(row["price"]),
                    quantity=float(row["quantity"]),
                    cycle_id=row["cycle_id"],
                )
            )
        return markers

    def _position(self, symbol: Symbol) -> dict[str, Any] | None:
        rows = self._rows("SELECT * FROM positions WHERE symbol = ?", (str(symbol),))
        if not rows:
            return None
        row = rows[0]
        return {
            "units": str(row["units"]),
            "entry_price": float(row["entry_price"]),
            "entry_time": row["entry_time"],
            "stop": float(row["stop"]),
            "high_water": float(row["high_water"]),
        }

    # -- bars and indicators ----------------------------------------------

    def load(self, symbol: Symbol, *, bars: int = 500) -> Instrument | None:
        """One symbol's chart payload, or ``None`` if it has no stored history."""
        frame = self.store.read("eodhd", symbol, Timeframe.D1)
        if frame.empty:
            return None

        # Compute indicators over warmup + window, then slice. Computing on the
        # sliced frame instead would leave the first 200 bars of a 200-day mean
        # undefined and the trend line would start a year into the chart.
        window = frame.tail(bars + _WARMUP)
        indicators = self._indicators(symbol, window)
        shown = window.tail(bars)

        ohlc = [
            {
                "time": f"{stamp:%Y-%m-%d}",
                "open": round(float(row["open"]), 4),
                "high": round(float(row["high"]), 4),
                "low": round(float(row["low"]), 4),
                "close": round(float(row["close"]), 4),
                "volume": float(row["volume"]),
            }
            for stamp, row in shown.iterrows()
            if np.isfinite(row["close"])
        ]
        first = shown.index[0]
        trimmed = {
            name: [p for p in points if p["time"] >= f"{first:%Y-%m-%d}"]
            for name, points in indicators.items()
        }
        position = self._position(symbol)
        return Instrument(
            symbol=symbol,
            bars=ohlc,
            indicators=trimmed,
            markers=[m for m in self._markers(symbol) if m.time >= f"{first:%Y-%m-%d}"],
            position=position,
            stats=self._stats(shown, indicators, position),
        )

    def _indicators(self, symbol: Symbol, frame: pd.DataFrame) -> dict[str, list[dict[str, Any]]]:
        """The four series System 4 actually decides on.

        Built through a one-symbol :class:`Panel` so the very same functions the
        strategy calls are used here — see the module docstring on why a
        second implementation would be worse than none.
        """
        column = str(symbol)
        panel = Panel(
            open=frame[["open"]].rename(columns={"open": column}),
            high=frame[["high"]].rename(columns={"high": column}),
            low=frame[["low"]].rename(columns={"low": column}),
            close=frame[["close"]].rename(columns={"close": column}),
            volume=frame[["volume"]].rename(columns={"volume": column}),
        )
        index = pd.DatetimeIndex(frame.index)
        trend = sma(panel.close, self._strategy.trend_sma)[column]
        rsi = rsi_frame(panel.close, self._strategy.rsi_window)[column]
        atr = atr_frame(panel, self._strategy.atr_window)[column]
        vol = historic_volatility(panel.close)[column]
        # The band an initial stop is drawn from: 1.5 x ATR(40) below the close.
        stop_band = panel.close[column] - atr * self._strategy.atr_multiple
        return {
            "sma200": _series(index, trend),
            "rsi4": _series(index, rsi),
            "atr40": _series(index, atr),
            "volatility": _series(index, vol),
            "atr_stop_band": _series(index, stop_band),
        }

    def _stats(
        self,
        frame: pd.DataFrame,
        indicators: dict[str, list[dict[str, Any]]],
        position: dict[str, Any] | None,
    ) -> dict[str, Any]:
        """The numbers beside the chart, including *why it qualifies*.

        Each of these is a gate the symbol had to pass to be bought at all, so
        showing the value beside the threshold turns "the system likes this"
        into something checkable.
        """
        close = float(frame["close"].iloc[-1])
        previous = float(frame["close"].iloc[-2]) if len(frame) > 1 else close
        last = {
            name: (points[-1]["value"] if points else None) for name, points in indicators.items()
        }
        trend = last.get("sma200")
        vol = last.get("volatility")
        stats: dict[str, Any] = {
            "close": round(close, 4),
            "change": round(close - previous, 4),
            "change_pct": round((close / previous - 1.0) * 100.0, 4) if previous else 0.0,
            "last_bar": f"{frame.index[-1]:%Y-%m-%d}",
            "rsi4": last.get("rsi4"),
            "atr40": last.get("atr40"),
            "volatility": vol,
            "sma200": trend,
            "above_trend": None if trend is None else close > trend,
            "volatility_in_band": (
                None
                if vol is None
                else self._strategy.min_volatility <= vol <= self._strategy.max_volatility
            ),
            "volatility_band": [self._strategy.min_volatility, self._strategy.max_volatility],
        }
        if position is not None:
            stop = position["stop"]
            stats["stop"] = stop
            stats["stop_room_pct"] = round((close - stop) / close * 100.0, 4) if close else None
            entry = position["entry_price"]
            stats["unrealised_pct"] = round((close / entry - 1.0) * 100.0, 4) if entry else None
        return stats

    def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """Last close and one-day change for many symbols at once.

        For the watchlist, where opening a full :meth:`load` per row would read
        five hundred bars apiece to render two numbers.
        """
        out: dict[str, dict[str, Any]] = {}
        for name in symbols:
            frame = self.store.read("eodhd", Symbol(name), Timeframe.D1)
            if len(frame) < 2:
                continue
            close = float(frame["close"].iloc[-1])
            previous = float(frame["close"].iloc[-2])
            out[name] = {
                "close": round(close, 4),
                "change_pct": round((close / previous - 1.0) * 100.0, 4) if previous else 0.0,
                "last_bar": f"{frame.index[-1]:%Y-%m-%d}",
            }
        return out
