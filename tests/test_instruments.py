"""Telling common stock from the things that look like it.

The universe builder already asks EODHD for ``Type == "Common Stock"``, and
EODHD answers with warrants and SPAC units anyway. These pin the second check.
"""

from __future__ import annotations

import pytest

from quantx.data.instruments import common_stock_only, is_common_stock
from quantx.types import Symbol


@pytest.mark.parametrize(
    "ticker",
    ["AAPL.US", "SPY.US", "BRK-B.US", "AKO-A.US", "BF-B.US", "LGF-A.US", "AGM-A.US"],
)
def test_common_stock_and_share_classes_are_kept(ticker: str):
    assert is_common_stock(Symbol(ticker))


@pytest.mark.parametrize(
    "ticker",
    [
        "ACEL-WS.US",  # warrant
        "AIG-WS.US",
        "AAC-WT.US",
        "ABC-W.US",
        "ABC-RW.US",
        "AAC-U.US",  # SPAC unit
        "AACT-UN.US",
        "ABC-R.US",  # right
        "ABC-WI.US",  # when issued
        "ABC-CL.US",  # called
        "AXIA-P.US",  # preferred
    ],
)
def test_other_instruments_are_dropped(ticker: str):
    assert not is_common_stock(Symbol(ticker))


def test_a_class_a_warrant_is_still_a_warrant():
    """The case a naive check gets wrong.

    ``BAC-WS-A`` ends in ``-A``, so testing only the final segment would keep a
    class-A warrant as though it were a share class.
    """
    assert not is_common_stock(Symbol("BAC-WS-A.US"))
    assert not is_common_stock(Symbol("BAC-WS-B.US"))


def test_the_suffix_is_case_and_shape_sensitive():
    """A two-letter suffix is never a share class, whatever the letters."""
    assert not is_common_stock(Symbol("ABC-AB.US"))
    assert is_common_stock(Symbol("ABC-A.US"))


def test_it_works_without_the_exchange_suffix():
    """build_universe applies this to bare EODHD codes."""
    assert is_common_stock("BRK-B")
    assert not is_common_stock("ACEL-WS")


def test_filtering_preserves_order():
    symbols = [Symbol(s) for s in ("AAPL.US", "ACEL-WS.US", "BRK-B.US", "AAC-U.US", "MSFT.US")]
    assert common_stock_only(symbols) == [
        Symbol("AAPL.US"),
        Symbol("BRK-B.US"),
        Symbol("MSFT.US"),
    ]


def test_an_empty_universe_filters_to_nothing():
    assert common_stock_only([]) == []
