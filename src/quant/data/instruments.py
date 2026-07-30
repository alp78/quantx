"""Telling common stock from the things that look like it.

``scripts/build_universe.py`` already asks EODHD for ``Type == "Common Stock"``,
and EODHD answers with warrants, SPAC units, rights and when-issued lines
anyway. Measured on the built universe: **1,295 of 22,816 symbols** carry a
hyphenated suffix, and only about 91 of those are genuine share classes. The
rest are 567 warrants, 424 units, and assorted rights and called securities.

**Why this matters more than the count suggests.** 142 of them have enough
history to clear the 250-bar filter, so they entered every backtest — ranked by
200-day rate of change and held as if they were ordinary equity. A warrant is a
leveraged claim with an expiry date. A SPAC unit is a share stapled to a
warrant, trading in a narrow band until the deal closes and then gapping. Their
return series are not the thing a trend system is modelling, and a backtest
that includes them is measuring a market that cannot be traded that way.

They also cannot be traded *at all* through our venue: Alpaca does not list
``ACEL.WS``, and every warrant probed came back 404.

**Allowlist, not blocklist.** The suffixes are a vendor convention with no
published enumeration, so a blocklist is a guess about what exists. Keeping
only the single-letter share classes is conservative in the safe direction: a
mislabelled ordinary stock gets dropped from the universe, which costs a little
breadth, whereas a missed warrant gets traded.
"""

from __future__ import annotations

from collections.abc import Iterable

from quant.types import Symbol

__all__ = ["SHARE_CLASS_SUFFIXES", "common_stock_only", "is_common_stock"]

#: Suffixes that denote a share class rather than a different instrument.
#: ``BRK-B``, ``AKO-A``, ``BF-B``. Anything else after a hyphen — ``-WS``,
#: ``-WT``, ``-U``, ``-UN``, ``-R``, ``-WI``, ``-CL`` — is not common stock.
SHARE_CLASS_SUFFIXES = frozenset({"A", "B", "C", "D", "K"})

_US_SUFFIX = ".US"


def is_common_stock(symbol: Symbol | str) -> bool:
    """Whether this ticker names ordinary common stock.

    ``BAC-WS-A`` is the case that makes a naive check wrong: it ends in ``-A``,
    so testing only the final segment would keep a class-A *warrant*. Every
    segment after the root has to be a share class, and there is only ever one.
    """
    code = str(symbol)
    if code.endswith(_US_SUFFIX):
        code = code[: -len(_US_SUFFIX)]
    if "-" not in code:
        return True
    _, *rest = code.split("-")
    return len(rest) == 1 and rest[0] in SHARE_CLASS_SUFFIXES


def common_stock_only(symbols: Iterable[Symbol]) -> list[Symbol]:
    """Drop warrants, units, rights and when-issued lines."""
    return [symbol for symbol in symbols if is_common_stock(symbol)]
