"""Recommendations: what the model may do, and the line it cannot cross.

Claude is replaced here by an object that returns what the test tells it to,
so every case is about QuantX's side of the conversation: what it measures,
what it throws out, and what it refuses to let a model's answer become.
"""

from __future__ import annotations

import inspect
import json
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pandas as pd
import pytest
from pydantic import SecretStr

from quantx import cli
from quantx.ai import recommend as ai
from quantx.ai.recommend import Choice, Idea, Proposals, Shortlist, facts, recommend
from quantx.config import settings
from quantx.picks import PickBook
from quantx.tools import picks as picks_tool
from quantx.tools import recommend as recommend_tool
from quantx.types import OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol

NOW = datetime(2026, 12, 28, 9, 0, tzinfo=UTC)


def history(closes: Sequence[float], *, volume: float = 2_000_000.0) -> pd.DataFrame:
    close = np.array(closes, dtype=float)
    index = pd.DatetimeIndex(
        pd.date_range(end="2026-12-24", periods=len(close), freq="B", tz="UTC"),
        name=TIMESTAMP_INDEX,
    )
    values = {
        "open": close,
        "high": close * 1.01,
        "low": close * 0.99,
        "close": close,
        "volume": np.full(len(close), volume),
    }
    return pd.DataFrame({column: values[column] for column in OHLCV_COLUMNS}, index=index)


def rising(start: float = 100.0, bars: int = 300, daily: float = 0.001) -> list[float]:
    return [start * (1.0 + daily) ** k for k in range(bars)]


class FakeClaude:
    """Returns the queued answers in order and remembers what it was asked."""

    def __init__(self, *answers: Any, stop_reason: str = "end_turn") -> None:
        self._answers = list(answers)
        self._stop_reason = stop_reason
        self.requests: list[dict[str, Any]] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self._parse))

    def _parse(self, **request: Any) -> Any:
        self.requests.append(request)
        answer = self._answers.pop(0)
        return SimpleNamespace(
            stop_reason=self._stop_reason,
            parsed_output=answer,
            usage=SimpleNamespace(input_tokens=1200, output_tokens=300),
        )

    def prompt(self, number: int) -> str:
        return self.requests[number]["messages"][0]["content"]


def ideas(*symbols: str) -> Proposals:
    return Proposals(ideas=[Idea(symbol=s, thesis=f"why {s}") for s in symbols])


def chosen(*symbols: str, summary: str = "In short.") -> Shortlist:
    return Shortlist(
        summary=summary,
        choices=[
            Choice(symbol=s, name=f"{s} Inc.", why=f"{s} fits.", risk=f"{s} may fall.")
            for s in symbols
        ],
    )


STORE = {
    Symbol("GOOD.US"): history(rising()),
    Symbol("ALSO.US"): history(rising(50.0)),
    Symbol("THIN.US"): history(rising(10.0), volume=1_000.0),
    Symbol("NEW.US"): history(rising(20.0, bars=30)),
    Symbol("BANNED.US"): history(rising(70.0)),
}


def lookup(symbols: Sequence[Symbol]) -> dict[Symbol, pd.DataFrame]:
    return {s: STORE[s] for s in symbols if s in STORE}


# -- the measuring ---------------------------------------------------------------------


def test_facts_are_arithmetic_on_the_closes():
    bars = history([100.0] * 252 + [110.0])

    found = facts(Symbol("ANY.US"), bars)

    assert found is not None
    assert found.symbol == "ANY"
    assert found.as_of == "2026-12-24"
    assert found.close == 110.0
    assert found.m12 == pytest.approx(10.0)
    assert found.m1 == pytest.approx(10.0)
    assert found.vs200 == pytest.approx(
        (110.0 / ((199 * 100.0 + 110.0) / 200.0) - 1.0) * 100.0, abs=0.1
    )
    assert found.high == 0.0, "it is at its highest close of the year"
    assert found.usd_day == pytest.approx((49 * 100.0 + 110.0) / 50.0 * 2_000_000.0)


def test_a_short_history_gives_dashes_not_guesses():
    found = facts(Symbol("NEW.US"), history(rising(20.0, bars=30)))

    assert found is not None
    assert (found.m6, found.m12, found.vs200, found.vol, found.usd_day) == (None,) * 5
    assert found.m1 is not None


def test_no_price_is_no_facts():
    empty = history([0.0, 0.0, 0.0])
    assert facts(Symbol("DEAD.US"), empty) is None


# -- propose, measure, choose ------------------------------------------------------------


def test_a_shortlist_carries_the_models_words_beside_measured_numbers():
    claude = FakeClaude(ideas("GOOD", "ALSO"), chosen("ALSO", "GOOD", summary="Two that fit."))

    run = recommend("steady uptrends", claude=claude, histories=lookup, now=NOW)

    assert [c["symbol"] for c in run.choices] == ["ALSO", "GOOD"], "in the model's order"
    first = run.choices[0]
    assert (first["name"], first["why"], first["risk"]) == (
        "ALSO Inc.",
        "ALSO fits.",
        "ALSO may fall.",
    )
    measured = facts(Symbol("ALSO.US"), STORE[Symbol("ALSO.US")])
    assert measured is not None
    assert first["facts"] == ai.asdict(measured)
    assert run.summary == "Two that fit."
    assert run.when == "2026-12-28T09:00:00Z"
    assert run.tokens == {"input_tokens": 2400, "output_tokens": 600}


def test_what_does_not_survive_the_measuring_never_reaches_the_second_question():
    claude = FakeClaude(
        ideas("GOOD", "NESN.SW", "GHOST", "THIN", "NEW", "HELD", "BANNED"), chosen("GOOD")
    )

    run = recommend(
        "anything",
        claude=claude,
        histories=lookup,
        already=[Symbol("HELD.US")],
        not_tradable=lambda s: "Alpaca does not list it" if s == Symbol("BANNED.US") else None,
        now=NOW,
    )

    table = claude.prompt(1)
    assert "GOOD | " in table
    for gone in ("NESN", "GHOST", "THIN |", "NEW |", "HELD |", "BANNED"):
        assert gone not in table.split("symbol | close")[1], gone
    assert {(d["symbol"], d["reason"]) for d in run.dropped} == {
        ("NESN.SW", "not a US ticker"),
        ("GHOST", "no price history for it"),
        ("THIN", "too thinly traded, or listed too recently to tell"),
        ("NEW", "too thinly traded, or listed too recently to tell"),
        ("HELD", "already one of your picks"),
        ("BANNED", "Alpaca does not list it"),
    }


def test_a_choice_that_was_not_in_the_table_is_thrown_out():
    """The model was told to choose only from the table. Told is not the same as held to."""
    claude = FakeClaude(ideas("GOOD", "ALSO"), chosen("GOOD", "TSLA", "GOOD", "ALSO"))

    run = recommend("anything", claude=claude, histories=lookup, count=5, now=NOW)

    assert [c["symbol"] for c in run.choices] == ["GOOD", "ALSO"], "no stranger, no duplicate"
    assert {"symbol": "TSLA", "reason": "not among the measured"} in run.dropped


def test_no_more_are_returned_than_were_asked_for():
    claude = FakeClaude(ideas("GOOD", "ALSO", "BANNED"), chosen("GOOD", "ALSO", "BANNED"))

    run = recommend("anything", claude=claude, histories=lookup, count=2, now=NOW)

    assert [c["symbol"] for c in run.choices] == ["GOOD", "ALSO"]
    assert "up to 6 candidates" in claude.prompt(0), "three times as many are proposed as wanted"
    assert "at most 2" in claude.prompt(1)


def test_when_nothing_can_be_verified_the_model_is_not_asked_to_choose():
    claude = FakeClaude(ideas("GHOST", "NESN.SW"))

    run = recommend("anything", claude=claude, histories=lookup, now=NOW)

    assert run.choices == []
    assert len(claude.requests) == 1
    assert "nothing to suggest" in run.summary


def test_the_request_is_the_one_the_api_reference_describes():
    claude = FakeClaude(ideas("GOOD"), chosen("GOOD"))

    recommend("anything", claude=claude, histories=lookup, now=NOW)

    for request, shape in zip(claude.requests, (Proposals, Shortlist), strict=True):
        assert request["model"] == "claude-opus-5-6"
        assert request["output_format"] is shape
        assert request["output_config"] == {"effort": "medium"}
        assert request["fallbacks"] == "default"
        assert request["betas"] == ["server-side-fallback-2026-07-01"]
        assert "thinking" not in request, "always on for this model; a setting would be refused"
        assert "temperature" not in request
        assert "never place an order" in request["system"]


def test_the_brief_and_the_existing_picks_reach_the_model_and_nothing_else_does():
    claude = FakeClaude(ideas("GOOD"), chosen("GOOD"))

    recommend(
        "chip makers",
        claude=claude,
        histories=lookup,
        already=[Symbol("NVDA.US")],
        now=NOW,
    )

    sent = json.dumps([r["messages"] for r in claude.requests] + [claude.requests[0]["system"]])
    assert "chip makers" in sent
    assert "NVDA" in sent
    for private in ("ALPACA", "EODHD", "api_key", "equity", "cash"):
        assert private not in sent


@pytest.mark.parametrize("stop_reason", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_an_answer_that_is_not_an_answer_is_an_error_in_plain_words(stop_reason: str):
    claude = FakeClaude(ideas("GOOD"), stop_reason=stop_reason)

    with pytest.raises(RuntimeError, match="Claude"):
        recommend("anything", claude=claude, histories=lookup, now=NOW)


def test_an_empty_answer_is_an_error_too():
    claude = FakeClaude(None)

    with pytest.raises(RuntimeError, match="usable answer"):
        recommend("anything", claude=claude, histories=lookup, now=NOW)


# -- on disk ---------------------------------------------------------------------------------


def test_the_last_ten_runs_are_kept_newest_first(tmp_path: Path):
    path = tmp_path / "state" / "recommendations.json"
    for day in range(1, 13):
        claude = FakeClaude(ideas("GOOD"), chosen("GOOD"))
        run = recommend(
            f"brief {day}",
            claude=claude,
            histories=lookup,
            now=datetime(2026, 12, day, tzinfo=UTC),
        )
        ai.save(path, run)

    runs = ai.load(path)

    assert len(runs) == 10
    assert runs[0]["brief"] == "brief 12"
    assert runs[-1]["brief"] == "brief 3"


def test_a_missing_or_damaged_file_is_no_runs(tmp_path: Path):
    assert ai.load(tmp_path / "absent.json") == []
    damaged = tmp_path / "recommendations.json"
    damaged.write_text("{ not json", encoding="utf-8")
    assert ai.load(damaged) == []


# -- the line ---------------------------------------------------------------------------------


def test_the_ai_package_cannot_reach_the_list_the_journal_or_a_broker():
    """Not a promise in a docstring: the module does not import the means."""
    source = inspect.getsource(ai)
    code = "\n".join(line for line in source.splitlines() if line.startswith(("import ", "from ")))
    assert "from quantx.picks import as_symbol" in code, "a parser, not the list"
    for forbidden in ("PickBook", "execution", "journal", "broker", "run_cycle"):
        assert forbidden not in code, forbidden


@pytest.mark.parametrize(
    "module",
    ["quantx.run_cycle", "quantx.execution.cycle", "quantx.tools.schedule", "quantx.picks"],
)
def test_the_trading_path_never_loads_a_model(module: str):
    """A cycle must run on a machine where the SDK is broken or absent."""
    probe = (
        f"import sys; import {module}; "
        "print(sorted(m for m in sys.modules if m == 'anthropic' or m.startswith('quantx.ai')))"
    )
    done = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=120
    )
    assert done.stdout.strip() == "[]"


# -- the command --------------------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setitem(settings.__dict__, "state_dir", tmp_path / "state")
    monkeypatch.setitem(settings.__dict__, "data_dir", tmp_path / "data")
    monkeypatch.setitem(settings.__dict__, "eodhd_api_key", SecretStr("a-key"))
    monkeypatch.setitem(settings.__dict__, "anthropic_api_key", None)
    monkeypatch.setitem(settings.__dict__, "alpaca_api_key", None)
    monkeypatch.setitem(settings.__dict__, "alpaca_secret_key", None)
    return tmp_path


def test_recommend_prints_a_shortlist_saves_it_and_picks_nothing(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    claude = FakeClaude(ideas("GOOD", "ALSO"), chosen("GOOD", "ALSO", summary="Both fit."))
    monkeypatch.setattr(recommend_tool, "client", lambda _key: claude)
    monkeypatch.setattr(recommend_tool, "_histories", lookup)

    assert cli.main(["recommend", "steady", "uptrends", "--count", "2"]) == 0

    out = capsys.readouterr().out
    assert "1. GOOD  GOOD Inc." in out
    assert "GOOD fits." in out
    assert "GOOD may fall." in out
    assert "2026-12-24: close" in out
    assert "quantx picks add GOOD ALSO --from-ai" in out
    assert "Not investment advice" in out
    assert "steady uptrends" in claude.prompt(0)

    saved = json.loads((folder / "state" / "recommendations.json").read_text(encoding="utf-8"))
    assert [c["symbol"] for c in saved["runs"][0]["choices"]] == ["GOOD", "ALSO"]
    assert not (folder / "state" / "picks.json").exists(), "a recommendation is not a pick"
    assert not (folder / "state" / "orders.sqlite").exists()


def test_recommend_stops_before_spending_a_token_when_prices_cannot_be_checked(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    monkeypatch.setitem(settings.__dict__, "eodhd_api_key", None)
    monkeypatch.setattr(recommend_tool, "client", lambda _key: pytest.fail("asked Claude anyway"))

    assert cli.main(["recommend"]) == 1

    assert "EODHD_API_KEY" in capsys.readouterr().err


def test_recommend_reports_a_failure_as_one_line(
    folder: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    def no_credentials(_key: str | None) -> Any:
        raise RuntimeError("no Claude credentials on this machine. Sign in with `ant auth login`")

    monkeypatch.setattr(recommend_tool, "client", no_credentials)

    assert cli.main(["recommend"]) == 1

    err = capsys.readouterr().err
    assert err.startswith("quantx recommend: no Claude credentials")
    assert "Traceback" not in err


# -- quantx picks ------------------------------------------------------------------------------


@pytest.fixture
def downloads(folder: Path, monkeypatch: pytest.MonkeyPatch) -> list[list[Symbol]]:
    """Stands in for the data provider: everything exists except GHOST."""
    asked: list[list[Symbol]] = []

    def download(symbols: Sequence[Symbol], _store: Any, _now: datetime) -> dict[Symbol, str]:
        asked.append(list(symbols))
        return {s: "the data provider has no prices for it" for s in symbols if "GHOST" in s}

    monkeypatch.setattr(picks_tool, "download_history", download)
    monkeypatch.setattr(picks_tool, "needs_history", lambda _store, _symbol, _now: True)
    return asked


def test_adding_a_pick_fetches_its_history_and_the_benchmarks(
    folder: Path, downloads: list[list[Symbol]], capsys: pytest.CaptureFixture[str]
):
    assert cli.main(["picks", "add", "nvda", "MSFT", "--note", "my reason"]) == 0

    assert downloads == [[Symbol("NVDA.US"), Symbol("MSFT.US"), Symbol("SPY.US")]]
    book = PickBook(folder / "state" / "picks.json")
    assert book.active() == (Symbol("NVDA.US"), Symbol("MSFT.US"))
    assert {p.source for p in book} == {"you"}
    assert {p.note for p in book} == {"my reason"}
    assert "--strategy picks --dry-run" in capsys.readouterr().out


def test_a_pick_that_cannot_be_priced_is_refused_and_the_rest_are_kept(
    folder: Path, downloads: list[list[Symbol]], capsys: pytest.CaptureFixture[str]
):
    assert cli.main(["picks", "add", "GHOST", "NVDA", "--from-ai"]) == 1

    book = PickBook(folder / "state" / "picks.json")
    assert book.active() == (Symbol("NVDA.US"),)
    assert next(iter(book)).source == "ai"
    assert "GHOST   not added — the data provider has no prices for it" in capsys.readouterr().out


def test_a_pick_the_broker_cannot_open_is_refused(
    folder: Path,
    downloads: list[list[Symbol]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setattr(picks_tool, "not_tradable", lambda _symbol: "Alpaca does not list it")

    assert cli.main(["picks", "add", "NVDA"]) == 1

    assert PickBook(folder / "state" / "picks.json").active() == ()
    assert "Alpaca does not list it" in capsys.readouterr().out


def test_something_that_is_not_a_ticker_never_reaches_the_provider(
    folder: Path, downloads: list[list[Symbol]], capsys: pytest.CaptureFixture[str]
):
    assert cli.main(["picks", "add", "NESN.SW"]) == 2

    assert downloads == []
    assert "not a US ticker" in capsys.readouterr().err
    assert not (folder / "state" / "picks.json").exists()


def test_without_a_data_key_a_pick_says_what_is_missing(
    folder: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setitem(settings.__dict__, "eodhd_api_key", None)

    with pytest.raises(SystemExit, match="EODHD_API_KEY is not set"):
        cli.main(["picks", "add", "NVDA"])


def test_removing_and_listing(
    folder: Path, downloads: list[list[Symbol]], capsys: pytest.CaptureFixture[str]
):
    cli.main(["picks", "add", "NVDA", "MSFT", "AAPL"])
    assert cli.main(["picks", "remove", "NVDA"]) == 0
    assert cli.main(["picks", "remove", "MSFT", "--keep"]) == 0
    assert cli.main(["picks", "remove", "TSLA"]) == 1
    capsys.readouterr()

    assert cli.main(["picks"]) == 0

    out = capsys.readouterr().out
    assert "Your picks (1 active)" in out
    assert "NVDA    selling at the next cycle" in out
    assert "position left under its stop" in out
    assert "AAPL    active" in out
    book = PickBook(folder / "state" / "picks.json")
    assert book.active() == (Symbol("AAPL.US"),)
    assert book.selling() == (Symbol("NVDA.US"),)


def test_an_empty_list_says_how_to_start(folder: Path, capsys: pytest.CaptureFixture[str]):
    assert cli.main(["picks"]) == 0

    out = capsys.readouterr().out
    assert "quantx recommend" in out
    assert "quantx picks add" in out


def test_today_is_the_day_a_pick_is_dated(folder: Path, downloads: list[list[Symbol]]):
    cli.main(["picks", "add", "NVDA"])

    (pick,) = PickBook(folder / "state" / "picks.json")
    assert date.fromisoformat(pick.added) == datetime.now(UTC).date()
