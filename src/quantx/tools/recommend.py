"""Ask Claude which stocks are worth picking, and why.

    quantx recommend
    quantx recommend "profitable US chip makers and one broad fund"
    quantx recommend --count 3

Claude proposes candidates for your brief, QuantX measures each one against its
price history and drops the ones that do not hold up, and Claude then chooses
among what is left, with a reason and a risk for each.

**This buys nothing and picks nothing.** It prints a shortlist and saves it for
the dashboard. Choosing is the next command, and it is yours:
``quantx picks add SYMBOL``.

The request sent to Claude contains your brief, the symbols already on your
list and the measured price table. It contains no key, no account number and no
balance. These are suggestions from a language model, checked only against
price history. They are not investment advice.
"""

from __future__ import annotations

import argparse
import sys
import textwrap
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pandas as pd

from quantx.ai.recommend import DEFAULT_BRIEF, MODEL, Recommendation, client, recommend, save
from quantx.config import settings
from quantx.data.store import BarStore
from quantx.picks import PickBook
from quantx.tools import picks as picks_tool
from quantx.types import Symbol, Timeframe

__all__ = ["main", "render"]


def _histories(symbols: Sequence[Symbol]) -> dict[Symbol, pd.DataFrame]:
    """Daily bars for each symbol, fetched where the store has none or old ones."""
    now = datetime.now(UTC)
    store = BarStore(settings.parquet_dir)
    stale = [s for s in symbols if picks_tool.needs_history(store, s, now)]
    if stale:
        picks_tool.download_history(stale, store, now)
    found: dict[Symbol, pd.DataFrame] = {}
    for symbol in symbols:
        bars = store.read("eodhd", symbol, Timeframe.D1)
        if not bars.empty:
            found[symbol] = bars
    return found


def _measured(facts: dict[str, Any]) -> str:
    parts = [f"{facts['as_of']}: close {facts['close']:.2f}"]
    if facts.get("m12") is not None:
        parts.append(f"{facts['m12']:+.1f}% in 12 months")
    if facts.get("vs200") is not None:
        side = "above" if facts["vs200"] >= 0 else "below"
        parts.append(f"{abs(facts['vs200']):.1f}% {side} its 200-day average")
    if facts.get("vol") is not None:
        parts.append(f"volatility {facts['vol']:.1f}%")
    if facts.get("usd_day"):
        usd = facts["usd_day"]
        traded = f"${usd / 1e9:.1f}B" if usd >= 1e9 else f"${usd / 1e6:.0f}M"
        parts.append(f"{traded} traded a day")
    return ", ".join(parts)


def _block(label: str, text: str, *, indent: int) -> str:
    lead = " " * indent + f"{label:<10}"
    return textwrap.fill(text, width=92, initial_indent=lead, subsequent_indent=" " * len(lead))


def render(run: Recommendation) -> str:
    """The shortlist, as it is printed."""
    lines = [f"QuantX recommendations   {run.when[:10]}   {run.model}", ""]
    lines.append(_block("Brief", run.brief, indent=2))
    for place, choice in enumerate(run.choices, start=1):
        lines.append("")
        lines.append(f"  {place}. {choice['symbol']}  {choice['name']}")
        lines.append(_block("Why", choice["why"], indent=5))
        lines.append(_block("Risk", choice["risk"], indent=5))
        lines.append(_block("Measured", _measured(choice["facts"]), indent=5))
    lines.append("")
    lines.append(_block("Summary", run.summary, indent=2))
    if run.dropped:
        named = ", ".join(f"{d['symbol']} ({d['reason']})" for d in run.dropped)
        lines.append("")
        lines.append(_block("Dropped", named, indent=2))

    lines.append("")
    if run.choices:
        symbols = " ".join(c["symbol"] for c in run.choices)
        lines.append("Nothing has been bought and nothing is on your list. To choose, name the")
        lines.append("ones you want:")
        lines.append("")
        lines.append(f"  quantx picks add {symbols} --from-ai")
    else:
        lines.append("Nothing to choose from this time. Try a different brief.")
    lines.append("")
    lines.append("Suggestions from a language model, checked only against price history. What")
    lines.append("it knows about a company is as old as its training. Not investment advice.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="quantx recommend", description=(__doc__ or "").split("\n\n")[0]
    )
    parser.add_argument(
        "brief",
        nargs="*",
        help="what you are looking for, in your own words. Without one: established "
        "companies and broad funds in a steady uptrend",
    )
    parser.add_argument(
        "--count", type=int, default=5, choices=range(1, 11), metavar="N", help="1 to 10, default 5"
    )
    parser.add_argument("--model", default=MODEL, help=f"default {MODEL}")
    args = parser.parse_args(argv)

    if settings.eodhd_token == "demo":
        print(
            "quantx recommend: EODHD_API_KEY is not set in .env. Every suggestion is "
            "checked against real price history before you see it, and that comes "
            "from EODHD. `quantx init --check` says what is missing.",
            file=sys.stderr,
        )
        return 1

    book = PickBook(settings.state_dir / "picks.json")
    key = settings.anthropic_api_key
    print("Asking Claude, then checking each candidate against its prices...\n", flush=True)
    try:
        run = recommend(
            " ".join(args.brief).strip() or DEFAULT_BRIEF,
            claude=client(key.get_secret_value() if key else None),
            histories=_histories,
            already=book.active(),
            count=args.count,
            model=args.model,
            not_tradable=picks_tool.not_tradable,
        )
    except RuntimeError as exc:
        print(f"quantx recommend: {exc}", file=sys.stderr)
        return 1

    save(settings.state_dir / "recommendations.json", run)
    print(render(run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
