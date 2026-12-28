"""Build the Bensdorp universe and download it.

    .venv/bin/quantx universe

Survivorship-bias-free by construction: the universe is active **plus delisted**
common stock on NYSE, NASDAQ and AMEX. Roughly 72% of it is delisted, and
omitting those is what turns a long backtest into a measurement of "did not go
bankrupt".

Resumable — re-run it after an interruption and it continues where it stopped.

History runs up to today unless ``--until`` says otherwise. It used to stop at a
date fixed in this file, which was the day the first universe was built: fine on
the machine that built it, and on any other a store that was months stale the
moment it finished, which the nightly refresh then refuses to extend.
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from loguru import logger

from quantx.config import settings
from quantx.data.bulk import download_universe, save_universe
from quantx.data.eodhd_provider import EODHDProvider
from quantx.data.instruments import is_common_stock
from quantx.data.store import BarStore
from quantx.types import Symbol, Timeframe

EXCHANGES = {"NYSE", "NASDAQ", "AMEX", "NYSE MKT", "BATS"}  # Bensdorp's stated universe
SECURITY_TYPE = "Common Stock"

SINCE = datetime(1995, 1, 1, tzinfo=UTC)
UNIVERSE_PATH = Path("data/universe/bensdorp_us.json")


def _symbol_list(token: str, *, delisted: bool) -> list[dict[str, str]]:
    params = f"api_token={token}&fmt=json" + ("&delisted=1" if delisted else "")
    url = f"https://eodhd.com/api/exchange-symbol-list/US?{params}"
    with urllib.request.urlopen(url, timeout=300) as response:
        return json.load(response)


def _day(value: str) -> datetime:
    return datetime.fromisoformat(value).replace(tzinfo=UTC)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument(
        "--since", type=_day, default=SINCE, metavar="YYYY-MM-DD", help="default: 1995-01-01"
    )
    parser.add_argument(
        "--until", type=_day, default=None, metavar="YYYY-MM-DD", help="default: today"
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    since: datetime = args.since
    until: datetime = args.until or datetime.now(UTC).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    token = settings.eodhd_token
    if token == "demo":
        logger.error("EODHD_API_KEY is not set; the demo token cannot list exchanges")
        return 1

    logger.info("fetching symbol lists")
    active = _symbol_list(token, delisted=False)
    delisted = _symbol_list(token, delisted=True)

    def keep(rows: list[dict[str, str]]) -> list[Symbol]:
        # The Type filter is not sufficient on its own. EODHD labels warrants,
        # SPAC units, rights and when-issued lines as "Common Stock", and 1,295
        # of them reached the built universe before this second check existed.
        # See quantx.data.instruments for why the shape test is an allowlist.
        return [
            Symbol(f"{r['Code']}.US")
            for r in rows
            if r.get("Type") == SECURITY_TYPE
            and r.get("Exchange") in EXCHANGES
            and is_common_stock(r["Code"])
        ]

    live, dead = keep(active), keep(delisted)
    universe = sorted(set(live) | set(dead))

    logger.info(
        "universe: {:,} symbols ({:,} active, {:,} delisted = {:.0%})",
        len(universe),
        len(live),
        len(dead),
        len(dead) / max(1, len(live) + len(dead)),
    )

    save_universe(
        UNIVERSE_PATH,
        universe,
        {
            "built": datetime.now(UTC).isoformat(),
            "exchanges": sorted(EXCHANGES),
            "type": SECURITY_TYPE,
            "active": len(live),
            "delisted": len(dead),
            "since": since.isoformat(),
            "until": until.isoformat(),
        },
    )

    store = BarStore(settings.parquet_dir)
    with EODHDProvider(token) as provider:
        result = download_universe(
            provider,
            store,
            universe,
            Timeframe.D1,
            since=since,
            until=until,
            max_workers=4,
            skip_existing=True,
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
