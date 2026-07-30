"""Build the crypto universe and download it.

    .quant/bin/python scripts/build_crypto_universe.py

**This universe is not survivorship-free, and cannot be made so from a free
source.** ccxt lists what an exchange trades *today*. Every pair Binance has
delisted — and it has delisted hundreds — is simply absent, so a cross-sectional
ranking run over it is choosing among winners that were known in advance to
survive. The equity universe has the opposite property by construction: 72% of
it is delisted, which is what makes Test C meaningful.

The bias is recorded in the universe file rather than argued away, and it is the
reason crypto here is a **learning venue** and not where a strategy gets
validated. Expect any backtest on it to be optimistic; do not compare its CAGR
with the equity systems'.

Two further limits worth knowing before reading any result off this data:

* History begins 2017-08-17, when Binance launched USDT pairs. That is a single
  market cycle, not a sample.
* Crypto is roughly 0.8 correlated to BTC. A ten-position portfolio here is
  closer to one position than the position count suggests.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from quant.config import settings
from quant.data.bulk import download_universe, save_universe
from quant.data.ccxt_provider import CCXTProvider
from quant.data.store import BarStore
from quant.types import Symbol, Timeframe

EXCHANGE = "binance"
QUOTE = "USDT"

SINCE = datetime(2017, 1, 1, tzinfo=UTC)
UNTIL = datetime(2026, 7, 30, tzinfo=UTC)
UNIVERSE_PATH = Path("data/universe/crypto_usdt.json")

#: Leveraged tokens and stablecoins are not what a trend system is for: the
#: first rebalance daily and decay, the second do not trend by design.
_EXCLUDE_SUFFIXES = ("UP", "DOWN", "BULL", "BEAR")
_STABLES = frozenset(
    {"USDC", "BUSD", "TUSD", "DAI", "USDP", "FDUSD", "EUR", "GBP", "AEUR", "USD1"}
)


def _is_tradeable(market: dict[str, object]) -> bool:
    if not (market.get("spot") and market.get("active")):
        return False
    if market.get("quote") != QUOTE:
        return False
    base = str(market.get("base", ""))
    if base in _STABLES:
        return False
    return not any(base.endswith(s) for s in _EXCLUDE_SUFFIXES)


def main() -> int:
    provider = CCXTProvider(EXCHANGE)
    universe = sorted(Symbol(s) for s, m in provider.markets().items() if _is_tradeable(m))
    logger.info("universe: {:,} active spot {} pairs", len(universe), QUOTE)

    save_universe(
        UNIVERSE_PATH,
        universe,
        {
            "built": datetime.now(UTC).isoformat(),
            "exchange": EXCHANGE,
            "quote": QUOTE,
            "since": SINCE.isoformat(),
            "until": UNTIL.isoformat(),
            # Recorded so no later reader mistakes this for a clean universe.
            "survivorship_bias": (
                "SEVERE — active listings only. Delisted pairs are absent because "
                "ccxt cannot enumerate them. Results are optimistic by an unknown "
                "and unmeasurable amount."
            ),
            "history_begins": "2017-08-17 (Binance USDT launch); one market cycle",
        },
    )

    store = BarStore(settings.parquet_dir)
    result = download_universe(
        provider,
        store,
        universe,
        Timeframe.D1,
        since=SINCE,
        until=UNTIL,
        # Every page is a rate-limited HTTP round trip against one venue, and
        # ccxt serialises on the exchange object anyway.
        max_workers=2,
        min_bars=250,
        on_progress=lambda done, total: logger.info(
            "  {:,}/{:,} ({:.0%})", done, total, done / total
        ),
    )

    logger.info("{}", result)
    for symbol, reason in list(result.failed.items())[:10]:
        logger.warning("failed {}: {}", symbol, reason)
    return 0


if __name__ == "__main__":
    sys.exit(main())
