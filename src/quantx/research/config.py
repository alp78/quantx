"""Constants the research scripts share.

Every script under ``scripts/`` had its own copy of ``WARMUP``,
``UNIVERSE_PATH``, ``BENCHMARK`` and ``INITIAL_EQUITY``. Five copies of a
number is five chances for one to drift, and a warmup that differs between two
scripts makes their results quietly incomparable — which is exactly the kind of
difference nobody notices, because both runs succeed.

Venue cost structures live here too, because which one applies is a property of
the account being modelled rather than of the script doing the modelling.
"""

from __future__ import annotations

from datetime import UTC, datetime

from quantx.config import settings
from quantx.types import Symbol

__all__ = [
    "ALPACA_COMMISSION_PER_SHARE",
    "ALPACA_MIN_COMMISSION",
    "BENCHMARK",
    "IBKR_COMMISSION_PER_SHARE",
    "IBKR_MIN_COMMISSION",
    "INITIAL_EQUITY",
    "RESEARCH_END",
    "SLIPPAGE_RATE",
    "UNIVERSE_PATH",
    "WARMUP",
]

UNIVERSE_PATH = settings.data_dir / "universe" / "bensdorp_us.json"

#: SPY. The regime filter needs it, so a run without it is not a run.
BENCHMARK = Symbol("SPY.US")

#: Bars discarded before the first decision. 250 covers the longest lookback in
#: either system — System 1's 200-day ROC and System 4's 200-day SMA with
#: HV(100) and ATR(40) — with room for the indicators to converge.
WARMUP = 250

#: Where research backtests stop.
#:
#: **2020 onward has never influenced a decision in this project** — not the
#: stop policy, not System 4 over System 1, not the universe filter. That makes
#: it a genuine holdout, and it can only be spent once. Moving this date is a
#: research decision, not a parameter tweak.
RESEARCH_END = datetime(2019, 12, 31, tzinfo=UTC)

#: Bensdorp's stated starting capital, kept so his published figures remain
#: comparable. It is not the account this system trades — see
#: ``scripts/small_account.py``.
INITIAL_EQUITY = 100_000.0

#: Interactive Brokers' tiered schedule, which is what the book assumes.
IBKR_COMMISSION_PER_SHARE = 0.005
IBKR_MIN_COMMISSION = 1.0

#: Alpaca charges nothing on US equities. Regulatory fees on sales are billed
#: monthly rather than per fill and amount to pennies a year at this size, so
#: zero is closer to the truth than any per-trade number that could be invented.
ALPACA_COMMISSION_PER_SHARE = 0.0
ALPACA_MIN_COMMISSION = 0.0

#: 5 basis points. The project's working assumption, and the one number in the
#: cost model with no empirical support — nothing has yet measured a realised
#: fill against the price the decision was made at.
SLIPPAGE_RATE = 0.0005
