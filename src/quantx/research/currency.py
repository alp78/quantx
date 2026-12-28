"""Dual-currency reporting.

Every strategy in the source material is written for a US resident and reports
in USD. You spend CHF. USD/CHF has drifted persistently against the dollar for
decades, so a USD equity curve systematically overstates what you actually made.

The cost of computing both is nearly zero. The cost of only ever looking at the
USD curve is that you overestimate every result you produce.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

__all__ = ["DualCurrencyEquity", "convert_equity", "to_home_currency"]


def convert_equity(equity: pd.Series, fx_rate: pd.Series) -> pd.Series:
    """Convert an equity curve using a rate quoted as *home per quote unit*.

    For a USD curve and a CHF home currency, ``fx_rate`` is USD/CHF — the number
    of CHF one USD buys. Rates are forward-filled onto the equity index, since
    FX and the traded market do not always share a calendar.
    """
    if equity.empty:
        return equity.copy()

    aligned = fx_rate.reindex(equity.index).ffill().bfill()
    if aligned.isna().any():
        raise ValueError("fx_rate could not be aligned to the equity index")

    converted = equity.to_numpy(dtype=np.float64) * aligned.to_numpy(dtype=np.float64)
    return pd.Series(converted, index=equity.index, name=f"{equity.name}_home")


@dataclass(frozen=True, slots=True)
class DualCurrencyEquity:
    quote: pd.Series  # e.g. USD — what the strategy actually traded in
    home: pd.Series  # e.g. CHF — what you actually spend
    quote_currency: str = "USD"
    home_currency: str = "CHF"

    @staticmethod
    def _total_return(series: pd.Series) -> float:
        if len(series) < 2 or float(series.iloc[0]) == 0:
            return 0.0
        return float(series.iloc[-1]) / float(series.iloc[0]) - 1.0

    @property
    def quote_return(self) -> float:
        return self._total_return(self.quote)

    @property
    def home_return(self) -> float:
        return self._total_return(self.home)

    @property
    def fx_drag(self) -> float:
        """How much of the quote-currency return the exchange rate took.

        Negative means the currency move worked against you — the usual case
        for a CHF-based investor holding USD assets.
        """
        return self.home_return - self.quote_return

    def __str__(self) -> str:
        return (
            f"  {self.quote_currency:<4} return  {self.quote_return:>9.2%}\n"
            f"  {self.home_currency:<4} return  {self.home_return:>9.2%}\n"
            f"  FX drag      {self.fx_drag:>9.2%}"
        )


def to_home_currency(
    equity: pd.Series,
    fx_rate: pd.Series,
    *,
    quote_currency: str = "USD",
    home_currency: str = "CHF",
) -> DualCurrencyEquity:
    """Report an equity curve in both the traded and the home currency."""
    return DualCurrencyEquity(
        quote=equity,
        home=convert_equity(equity, fx_rate),
        quote_currency=quote_currency,
        home_currency=home_currency,
    )
