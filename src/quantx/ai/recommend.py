"""Ask Claude for stocks worth picking — and stop there.

Three steps, and the middle one is not a model:

1. **Propose.** Claude reads the brief ("what are you looking for") and names
   candidates from what it knows about companies and funds.
2. **Measure.** Each candidate's daily prices are fetched and reduced to a few
   facts by plain arithmetic: where it trades against its 200-day average, how
   far it has come, how hard it swings, how much of it changes hands. Tickers
   that do not exist, have no history or trade too thinly are dropped here, so
   a name the model half-remembered goes no further.
3. **Choose.** Claude sees the measured table and picks from it, with a reason
   and a risk for each. It may only choose what is in the table.

The result is written to ``state/recommendations.json`` and printed. **It is
not a pick.** Only ``quantx picks add`` puts a stock on the list the cycle
trades, and only a person runs that. Nothing here can reach the journal or the
venue: the model is handed text and returns text.

What the model knows about a company is as old as its training; the facts in
the table are as of the last close. The prompts say so, the output says so, and
none of it is investment advice.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from pydantic import BaseModel, ValidationError

from quantx.picks import as_symbol
from quantx.types import Symbol

__all__ = [
    "MODEL",
    "Choice",
    "Facts",
    "Idea",
    "Proposals",
    "Recommendation",
    "Shortlist",
    "client",
    "facts",
    "load",
    "recommend",
    "save",
]

MODEL = "claude-opus-5-6"

#: Dropped before the model sees it: a small order must not be the market.
MIN_DOLLAR_VOLUME = 5_000_000.0

#: Candidates asked for, per recommendation wanted. Some will not survive the
#: measuring, and a choice among five is not a choice among five if only five
#: were offered.
_PROPOSE_FACTOR = 3
_KEEP_RUNS = 10

DEFAULT_BRIEF = (
    "Established US-listed companies and broad funds in a steady uptrend, suited "
    "to being held for months. Nothing speculative."
)

_SYSTEM = """\
You help the owner of a small personal trading account decide which US-listed \
stocks and funds to put on a list. A separate program, QuantX, trades only what \
the owner then chooses from your suggestions. It buys a tenth of the account in \
each chosen stock, keeps a stop 20% below the highest close since the purchase, \
and sells when a close falls to that stop. You never place an order, and nothing \
you suggest is bought unless the owner picks it afterwards.

What fits this way of trading:
- A stock or fund listed on a US exchange and traded heavily enough that a \
small order does not move it.
- Something that can be held for weeks or months under a 20% trailing stop. An \
established business or a broad fund in a sustained uptrend fits. A stock that \
routinely swings 20% in a month will be sold by noise, however good the story.
- Different from what the owner already holds, unless the brief asks otherwise: \
ten positions in one industry behave like one position.

Be candid. Every suggestion carries a risk and the owner needs to hear it. If \
the brief asks for something this way of trading handles badly, say so plainly \
instead of bending the suggestions to fit. Your knowledge of companies stops at \
your training; where recent events could have changed the picture, say that \
you cannot see them."""

_PROPOSE = """\
The owner's brief:
{brief}

Already on the owner's list: {already}

Name up to {count} candidates as US ticker symbols, each with one line on why it \
might fit. In the next step you will be given measured price facts for every \
candidate and asked to choose among them, so favour candidates you expect to \
survive that check over ones that only sound right."""

_CHOOSE = """\
The owner's brief:
{brief}

Already on the owner's list: {already}

These are the candidates that exist, have a price history and trade heavily \
enough. The numbers were measured from daily closes up to {as_of}:

{table}

Columns: close is the last closing price in dollars. m1, m6 and m12 are the \
price change over one, six and twelve months in percent. vs200 is the distance \
from the 200-day average in percent, positive when above it. vol is the \
annualised volatility of daily returns in percent. high is the distance from \
the highest close of the past year in percent. usd_day is the average value \
traded per day over fifty days. A dash means there is not enough history.

Choose at most {count}, best first, and fewer if fewer deserve it. Choose only \
from this table. Use only these numbers: state no price target, no earnings \
figure and no other number you were not given. For each choice give the company \
or fund name, two or three sentences on why it fits the brief and this way of \
trading, and one sentence on the main risk. Then a short summary for the owner, \
including anything in the brief you could not satisfy."""


# -- what the model returns ----------------------------------------------------------


class Idea(BaseModel):
    symbol: str
    thesis: str


class Proposals(BaseModel):
    ideas: list[Idea]


class Choice(BaseModel):
    symbol: str
    name: str
    why: str
    risk: str


class Shortlist(BaseModel):
    summary: str
    choices: list[Choice]


# -- what is measured ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Facts:
    """One symbol, reduced to what a person would look up first. All measured."""

    symbol: str
    as_of: str
    close: float
    m1: float | None
    m6: float | None
    m12: float | None
    vs200: float | None
    vol: float | None
    high: float | None
    usd_day: float | None


def _change(close: np.ndarray, bars: int) -> float | None:
    if close.size <= bars or close[-1 - bars] <= 0:
        return None
    return round(float(close[-1] / close[-1 - bars] - 1.0) * 100.0, 1)


def facts(symbol: Symbol, bars: pd.DataFrame) -> Facts | None:
    """Reduce a daily history to :class:`Facts`. ``None`` when there is no price."""
    frame = bars[bars["close"] > 0]
    if frame.empty:
        return None
    close = frame["close"].to_numpy(dtype=np.float64)
    volume = frame["volume"].to_numpy(dtype=np.float64)
    last = float(close[-1])

    vs200 = None
    if close.size >= 200:
        vs200 = round((last / float(close[-200:].mean()) - 1.0) * 100.0, 1)
    vol = None
    if close.size > 100:
        returns = np.diff(close[-101:]) / close[-101:-1]
        vol = round(float(returns.std(ddof=1)) * float(np.sqrt(252.0)) * 100.0, 1)
    usd_day = None
    if close.size >= 50:
        usd_day = float((close[-50:] * volume[-50:]).mean())

    return Facts(
        symbol=str(symbol).removesuffix(".US"),
        as_of=f"{frame.index[-1]:%Y-%m-%d}",
        close=round(last, 2),
        m1=_change(close, 21),
        m6=_change(close, 126),
        m12=_change(close, 252),
        vs200=vs200,
        vol=vol,
        high=round((last / float(close[-252:].max()) - 1.0) * 100.0, 1),
        usd_day=usd_day,
    )


def _cell(value: float | None, *, money: bool = False) -> str:
    if value is None:
        return "-"
    if money:
        return f"${value / 1e9:.1f}B" if value >= 1e9 else f"${value / 1e6:.0f}M"
    return f"{value:+.1f}" if value else "0.0"


def _table(rows: Sequence[Facts]) -> str:
    lines = ["symbol | close | m1 | m6 | m12 | vs200 | vol | high | usd_day"]
    lines.extend(
        f"{r.symbol} | {r.close:.2f} | {_cell(r.m1)} | {_cell(r.m6)} | {_cell(r.m12)} | "
        f"{_cell(r.vs200)} | {'-' if r.vol is None else f'{r.vol:.1f}'} | {_cell(r.high)} | "
        f"{_cell(r.usd_day, money=True)}"
        for r in rows
    )
    return "\n".join(lines)


# -- the result ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Recommendation:
    """One run: what was asked, what was suggested, and what was thrown out."""

    when: str
    brief: str
    model: str
    summary: str
    choices: list[dict[str, Any]] = field(default_factory=lambda: [])
    """Each: symbol, name, why, risk — the model's — and ``facts``, measured."""

    dropped: list[dict[str, str]] = field(default_factory=lambda: [])
    """Candidates the model named that did not survive, with the reason."""

    tokens: dict[str, int] = field(default_factory=lambda: {})


# -- talking to Claude ----------------------------------------------------------------------


#: ``anthropic.Anthropic``, or anything a test puts in its place. Left untyped on
#: purpose: the SDK's own class is the only real implementation, and describing
#: its generated signatures a second time here would be a second thing to keep
#: in step with every release of it.
Client = Any


def client(api_key: str | None) -> Client:
    """A Claude client, from the key in ``.env`` or from a sign-in on this machine.

    Raises :class:`RuntimeError` in words a person can act on when the SDK is
    missing or there are no credentials at all.
    """
    try:
        # Local by design: the trading cycle must be able to run on a machine
        # where this import fails, and it never reaches this function.
        import anthropic  # noqa: PLC0415
    except ModuleNotFoundError as exc:  # pragma: no cover - depends on the install
        raise RuntimeError(
            "the anthropic package is missing from this install. Run the QuantX "
            "installer again; it is part of every release from 0.4.0."
        ) from exc
    try:
        # With no key in .env the zero-argument client looks for ANTHROPIC_API_KEY
        # in the environment and then for an `ant auth login` profile.
        return anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    except anthropic.AnthropicError as exc:
        raise RuntimeError(
            "no Claude credentials on this machine. Sign in with `ant auth login`, "
            "or put ANTHROPIC_API_KEY in .env. `quantx init --check` shows what is set."
        ) from exc


def _ask[Answer: BaseModel](
    claude: Client, model: str, prompt: str, shape: type[Answer], tokens: dict[str, int]
) -> Answer:
    """One request, one validated answer. Every failure becomes a sentence."""
    import anthropic  # noqa: PLC0415 — see client()

    try:
        response = claude.beta.messages.parse(
            model=model,
            max_tokens=16000,
            system=_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            output_format=shape,
            # The default on this model is medium; stated so that a change of
            # default upstream is not a silent change of behaviour here.
            output_config={"effort": "medium"},
            # If the model declines, let the API retry on its fallback model
            # within the same call instead of returning nothing.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except ValidationError as exc:
        raise RuntimeError(f"Claude's answer was cut off or malformed: {exc}") from exc
    except anthropic.AuthenticationError as exc:
        raise RuntimeError(
            "Claude refused the credentials. Check ANTHROPIC_API_KEY in .env, or sign "
            "in again with `ant auth login`."
        ) from exc
    except anthropic.PermissionDeniedError as exc:
        raise RuntimeError(f"this Claude account may not use {model}: {exc.message}") from exc
    except anthropic.NotFoundError as exc:
        raise RuntimeError(f"Claude does not know the model '{model}': {exc.message}") from exc
    except anthropic.RateLimitError as exc:
        raise RuntimeError("Claude is rate-limiting this account; try again shortly.") from exc
    except anthropic.APIStatusError as exc:
        raise RuntimeError(f"Claude returned an error ({exc.status_code}): {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise RuntimeError("could not reach Claude. Check the internet connection.") from exc

    usage = getattr(response, "usage", None)
    for name in ("input_tokens", "output_tokens"):
        tokens[name] = tokens.get(name, 0) + int(getattr(usage, name, 0) or 0)

    if response.stop_reason == "refusal":
        raise RuntimeError(
            "Claude declined this request. Rephrase the brief as what you are looking "
            "for in a stock, and try again."
        )
    if response.stop_reason != "end_turn" or response.parsed_output is None:
        raise RuntimeError(
            f"Claude did not return a usable answer ({response.stop_reason}). Try again."
        )
    return response.parsed_output


# -- the three steps ----------------------------------------------------------------------------


def _candidates(
    proposals: Proposals, already: Sequence[Symbol], dropped: list[dict[str, str]]
) -> dict[Symbol, str]:
    """What the model named, as symbols. Anything else is dropped with a reason."""
    candidates: dict[Symbol, str] = {}
    for idea in proposals.ideas:
        try:
            symbol = as_symbol(idea.symbol)
        except ValueError:
            dropped.append({"symbol": idea.symbol[:20], "reason": "not a US ticker"})
            continue
        if symbol in already:
            dropped.append({"symbol": idea.symbol[:20], "reason": "already one of your picks"})
        else:
            candidates.setdefault(symbol, idea.thesis)
    return candidates


def _measure(
    candidates: Sequence[Symbol],
    bars: Mapping[Symbol, pd.DataFrame],
    not_tradable: Callable[[Symbol], str | None],
    dropped: list[dict[str, str]],
) -> dict[str, Facts]:
    """The candidates that exist, trade enough and can be opened. No model here."""
    measured: dict[str, Facts] = {}
    for symbol in candidates:
        ticker = str(symbol).removesuffix(".US")
        found = facts(symbol, bars[symbol]) if symbol in bars else None
        if found is None:
            reason = "no price history for it"
        elif found.usd_day is None or found.usd_day < MIN_DOLLAR_VOLUME:
            reason = "too thinly traded, or listed too recently to tell"
        else:
            reason = not_tradable(symbol)
        if found is None or reason:
            dropped.append({"symbol": ticker, "reason": reason or "no price history for it"})
        else:
            measured[ticker] = found
    return measured


def _chosen(
    shortlist: Shortlist, measured: Mapping[str, Facts], count: int, dropped: list[dict[str, str]]
) -> list[dict[str, Any]]:
    """The model's choices, each beside its measured facts.

    A choice that is not in the table is thrown out. That was the one rule the
    model was given about the table, and a rule that is only asked for is a
    rule that is sometimes broken.
    """
    choices: list[dict[str, Any]] = []
    for choice in shortlist.choices:
        ticker = choice.symbol.strip().upper().removesuffix(".US")
        if ticker not in measured:
            dropped.append({"symbol": choice.symbol[:20], "reason": "not among the measured"})
            continue
        if any(c["symbol"] == ticker for c in choices) or len(choices) >= count:
            continue
        choices.append(
            {
                "symbol": ticker,
                "name": choice.name,
                "why": choice.why,
                "risk": choice.risk,
                "facts": asdict(measured[ticker]),
            }
        )
    return choices


def recommend(
    brief: str,
    *,
    claude: Client,
    histories: Callable[[Sequence[Symbol]], Mapping[Symbol, pd.DataFrame]],
    already: Sequence[Symbol] = (),
    count: int = 5,
    model: str = MODEL,
    not_tradable: Callable[[Symbol], str | None] = lambda _symbol: None,
    now: datetime | None = None,
) -> Recommendation:
    """Propose, measure, choose. Returns the shortlist; changes nothing.

    ``histories`` fetches daily bars for the symbols it is given and returns
    the ones it found. ``not_tradable`` gives the reason a symbol cannot be
    opened at the broker, or ``None``. Both are parameters so that the whole
    pipeline runs in a test with no network and no key.
    """
    when = f"{now or datetime.now(UTC):%Y-%m-%dT%H:%M:%SZ}"
    held = ", ".join(str(s).removesuffix(".US") for s in already) or "nothing yet"
    tokens: dict[str, int] = {}
    dropped: list[dict[str, str]] = []

    proposals = _ask(
        claude,
        model,
        _PROPOSE.format(brief=brief, already=held, count=count * _PROPOSE_FACTOR),
        Proposals,
        tokens,
    )
    candidates = _candidates(proposals, already, dropped)
    measured = _measure(list(candidates), histories(list(candidates)), not_tradable, dropped)
    if not measured:
        return Recommendation(
            when=when,
            brief=brief,
            model=model,
            summary="None of the candidates could be verified against price data, "
            "so there is nothing to suggest. Try a different brief.",
            dropped=dropped,
            tokens=tokens,
        )

    shortlist = _ask(
        claude,
        model,
        _CHOOSE.format(
            brief=brief,
            already=held,
            as_of=max(f.as_of for f in measured.values()),
            table=_table(list(measured.values())),
            count=count,
        ),
        Shortlist,
        tokens,
    )
    return Recommendation(
        when=when,
        brief=brief,
        model=model,
        summary=shortlist.summary,
        choices=_chosen(shortlist, measured, count, dropped),
        dropped=dropped,
        tokens=tokens,
    )


# -- on disk --------------------------------------------------------------------------------------


def load(path: Path) -> list[dict[str, Any]]:
    """Past runs, newest first. An absent or unreadable file is no runs."""
    if not path.is_file():
        return []
    try:
        runs = json.loads(path.read_text(encoding="utf-8")).get("runs", [])
    except (json.JSONDecodeError, AttributeError):
        return []
    return runs if isinstance(runs, list) else []


def save(path: Path, run: Recommendation) -> None:
    """Put a run at the front of the file, keeping the last few."""
    runs = [asdict(run), *load(path)][:_KEEP_RUNS]
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"runs": runs}, indent=2), encoding="utf-8")
    temporary.replace(path)
