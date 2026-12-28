"""The stocks you chose for QuantX to trade.

    quantx picks                       # the list, and what became of each
    quantx picks add NVDA MSFT         # choose; downloads their price history
    quantx picks remove NVDA           # stop trading it and sell the position
    quantx picks remove NVDA --keep    # stop buying it; leave the position under its stop

Any stock or fund listed in the US. A pick is bought at the next cycle run with
``--strategy picks``, when one of the ten slots and the cash are free: a tenth
of the account each, with a stop 20% below the highest close since the fill.
A pick that is stopped out is not bought back until you pick it again.

**This is the only command that puts a stock on the list.** ``quantx recommend``
asks Claude for ideas and prints them; it cannot add one. Choosing is yours.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from loguru import logger

from quantx.config import settings
from quantx.data.bulk import download_universe
from quantx.data.eodhd_provider import EODHDProvider
from quantx.data.store import BarStore
from quantx.picks import ACTIVE, CLOSED, PickBook, as_symbol
from quantx.research.config import BENCHMARK
from quantx.types import Symbol, Timeframe

__all__ = ["download_history", "main", "needs_history", "not_tradable"]

# The benchmark is fetched beside the first pick: the nightly refresh measures
# how far behind the store is by that one symbol, because it trades on every
# session.
_HISTORY_YEARS = 10
_FRESH = timedelta(days=7)


def needs_history(store: BarStore, symbol: Symbol, now: datetime) -> bool:
    stored = store.read("eodhd", symbol, Timeframe.D1)
    return stored.empty or now - stored.index[-1].to_pydatetime() > _FRESH


def download_history(
    symbols: Sequence[Symbol], store: BarStore, now: datetime
) -> dict[Symbol, str]:
    """Fetch each symbol's daily history. Returns the ones that could not be had."""
    token = settings.eodhd_token
    if token == "demo":
        raise SystemExit(
            "EODHD_API_KEY is not set in .env. A pick needs its price history — the "
            "stop under it is checked against every close — and that comes from EODHD. "
            "`quantx init --check` says what is missing."
        )
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    with EODHDProvider(token) as provider:
        result = download_universe(
            provider,
            store,
            symbols,
            Timeframe.D1,
            since=datetime(now.year - _HISTORY_YEARS, 1, 1, tzinfo=UTC),
            until=midnight,
            skip_existing=False,
            min_bars=2,
            max_workers=4,
        )
    problems = dict.fromkeys(result.empty, "the data provider has no prices for it")
    problems.update(result.rejected)
    problems.update(result.failed)
    return problems


def not_tradable(symbol: Symbol) -> str | None:
    """Why the broker cannot open this symbol, or ``None`` when it can.

    Asked only when Alpaca keys are present. Without them the venue is the
    built-in simulator, which trades anything that has a price.
    """
    key, secret = settings.alpaca_api_key, settings.alpaca_secret_key
    if key is None or secret is None:
        return None
    # Imported here: the broker SDK is slow to load and `quantx picks` on its
    # own, which only reads a file, should not pay for it.
    from quantx.execution.alpaca import AlpacaBroker  # noqa: PLC0415

    try:
        broker = AlpacaBroker(
            key.get_secret_value(), secret.get_secret_value(), paper=settings.alpaca_paper
        )
        info = broker.asset(symbol)
    except Exception as exc:  # the check is a courtesy; the cycle checks again
        logger.warning("could not ask Alpaca about {}: {}", symbol, exc)
        return None
    if not info.exists:
        return "Alpaca does not list it"
    if not info.tradable:
        return "Alpaca lists it but does not allow trading it"
    if not info.fractionable:
        logger.warning(
            "{} trades in whole shares only at Alpaca. If a tenth of the account "
            "does not buy one share, its slot stays empty.",
            symbol,
        )
    return None


def _ticker(symbol: Symbol) -> str:
    return str(symbol).removesuffix(".US")


def _add(names: Sequence[str], *, note: str, source: str) -> int:
    try:
        symbols = [as_symbol(name) for name in names]
    except ValueError as exc:
        print(f"quantx picks: {exc}", file=sys.stderr)
        return 2

    now = datetime.now(UTC)
    store = BarStore(settings.parquet_dir)
    stale = [s for s in dict.fromkeys([*symbols, BENCHMARK]) if needs_history(store, s, now)]
    problems = download_history(stale, store, now) if stale else {}
    if BENCHMARK in problems:
        print(
            f"quantx picks: could not fetch {BENCHMARK}, which the nightly refresh "
            f"needs: {problems[BENCHMARK]}",
            file=sys.stderr,
        )
        return 1

    book = PickBook(settings.state_dir / "picks.json")
    refused = 0
    for symbol in symbols:
        why = problems.get(symbol) or not_tradable(symbol)
        if why:
            print(f"  {_ticker(symbol):<7} not added — {why}")
            refused += 1
            continue
        before = book.get(symbol)
        book.add(symbol, today=now.date(), source=source, note=note)
        again = before is not None and before.status == ACTIVE
        print(f"  {_ticker(symbol):<7} {'already picked' if again else 'picked'}")
    book.save()

    if len(book.active()) > 10:
        print("\nMore than ten picks: ten are held at a time, in the order you picked them.")
    print(
        "\nBought at the next cycle. To see what that would do, without sending anything:\n"
        "  quantx cycle --venue alpaca --strategy picks --dry-run"
    )
    return 1 if refused else 0


def _remove(names: Sequence[str], *, keep: bool) -> int:
    book = PickBook(settings.state_dir / "picks.json")
    today = datetime.now(UTC).date()
    unknown = 0
    for name in names:
        try:
            symbol = as_symbol(name)
        except ValueError as exc:
            print(f"quantx picks: {exc}", file=sys.stderr)
            return 2
        pick = book.get(symbol)
        if pick is None or pick.status == CLOSED:
            print(f"  {_ticker(symbol):<7} is not one of your picks")
            unknown += 1
            continue
        book.remove(symbol, today=today, keep_position=keep)
        print(
            f"  {_ticker(symbol):<7} "
            + (
                "removed; its position stays under its stop"
                if keep
                else "removed; its position is sold at the next cycle"
            )
        )
    book.save()
    return 1 if unknown else 0


def _show() -> int:
    book = PickBook(settings.state_dir / "picks.json")
    if not len(book):
        print(
            "No picks yet.\n\n"
            "  quantx recommend            ask Claude for stocks worth a look, with its reasons\n"
            "  quantx picks add NVDA MSFT  choose the ones you want traded"
        )
        return 0
    print(f"Your picks ({len(book.active())} active)\n")
    for pick in book:
        origin = "from an AI recommendation" if pick.source == "ai" else "your own"
        if pick.status == CLOSED:
            state = f"out {pick.closed} — {pick.closed_reason}"
        elif pick.status == ACTIVE:
            state = "active"
        else:
            state = "selling at the next cycle"
        note = f'  "{pick.note}"' if pick.note else ""
        print(f"  {_ticker(pick.symbol):<7} {state:<34} picked {pick.added}, {origin}{note}")
    print(
        "\nTraded by `quantx cycle --strategy picks`: a tenth of the account each, "
        "a stop 20% below the highest close.\n"
        "A pick that is out is not bought again until you add it again."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="quantx picks", description=(__doc__ or "").split("\n\n")[0]
    )
    commands = parser.add_subparsers(dest="command", metavar="command")
    add = commands.add_parser("add", help="choose stocks to trade")
    add.add_argument("symbols", nargs="+", metavar="SYMBOL", help="a US ticker, such as NVDA")
    add.add_argument("--note", default="", help="why, in your own words; shown in the list")
    add.add_argument(
        "--from-ai",
        action="store_true",
        help="record that the idea came from quantx recommend. The choice is still yours",
    )
    remove = commands.add_parser("remove", help="stop trading stocks, and sell them")
    remove.add_argument("symbols", nargs="+", metavar="SYMBOL")
    remove.add_argument(
        "--keep",
        action="store_true",
        help="do not sell: leave the open position under its stop, and only stop buying",
    )
    args = parser.parse_args(argv)

    if args.command == "add":
        return _add(args.symbols, note=args.note, source="ai" if args.from_ai else "you")
    if args.command == "remove":
        return _remove(args.symbols, keep=args.keep)
    return _show()


if __name__ == "__main__":
    sys.exit(main())
