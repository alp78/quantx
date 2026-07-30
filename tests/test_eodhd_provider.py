"""EODHD provider tests.

The adjustment maths is tested against hand-built payloads rather than the live
API — those must run in CI, offline and deterministically. Tests marked
``network`` hit the real demo endpoint and are excluded from CI.
"""

from __future__ import annotations

from datetime import UTC, datetime

import httpx
import pandas as pd
import pytest

from quant.data.eodhd_provider import DEMO_SYMBOLS, EODHDError, EODHDProvider
from quant.data.provider import DataProvider
from quant.data.quality import check_result
from quant.types import Symbol, Timeframe

SYM = Symbol("AAPL.US")
SINCE = datetime(2024, 1, 1, tzinfo=UTC)
UNTIL = datetime(2024, 1, 10, tzinfo=UTC)


def _payload(rows: list[dict[str, float | str]]) -> list[dict[str, float | str]]:
    return rows


def _provider(rows: list[dict[str, float | str]], *, adjust: bool = True) -> EODHDProvider:
    """Provider wired to a stubbed transport returning ``rows``."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=rows)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    return EODHDProvider("test-token", adjust=adjust, client=client)


# -- adjustment: the part that matters --------------------------------------


def test_ohlc_is_scaled_consistently_by_the_adjustment_factor():
    """All four prices must be scaled, not just the close.

    Using adjusted_close as the close while leaving open/high/low raw produces
    bars where high and low do not bracket the close — every one would be
    rejected by the quality suite, and rightly so.
    """
    rows = _payload(
        [
            {
                "date": "2024-01-02",
                "open": 100.0,
                "high": 110.0,
                "low": 90.0,
                "close": 100.0,
                "adjusted_close": 50.0,  # factor of 0.5, e.g. a 2:1 split
                "volume": 1_000.0,
            }
        ]
    )
    bars = _provider(rows).fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL).bars
    row = bars.iloc[0]

    assert row["close"] == pytest.approx(50.0)
    assert row["open"] == pytest.approx(50.0)
    assert row["high"] == pytest.approx(55.0)
    assert row["low"] == pytest.approx(45.0)
    # and the bar is internally consistent
    assert row["low"] <= min(row["open"], row["close"])
    assert row["high"] >= max(row["open"], row["close"])


def test_dollar_volume_is_preserved_exactly():
    """close * volume must survive adjustment unchanged.

    Leaving volume raw understates dollar volume by the whole split factor,
    which silently guts any liquidity filter. Dividing volume by the same
    factor the prices were scaled by keeps the product identical.
    """
    rows = _payload(
        [
            {
                "date": "2024-01-02",
                "open": 100.0,
                "high": 110.0,
                "low": 90.0,
                "close": 100.0,
                "adjusted_close": 50.0,
                "volume": 1_000.0,
            }
        ]
    )
    bars = _provider(rows).fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL).bars
    row = bars.iloc[0]
    # factor 0.5 -> price halved, volume doubled, product unchanged
    assert row["volume"] == pytest.approx(2_000.0)
    assert row["close"] * row["volume"] == pytest.approx(100.0 * 1_000.0)


def test_adjust_false_returns_raw_prices():
    rows = _payload(
        [
            {
                "date": "2024-01-02",
                "open": 100.0,
                "high": 110.0,
                "low": 90.0,
                "close": 100.0,
                "adjusted_close": 50.0,
                "volume": 1_000.0,
            }
        ]
    )
    bars = _provider(rows, adjust=False).fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL).bars
    assert bars.iloc[0]["close"] == pytest.approx(100.0)
    assert bars.iloc[0]["high"] == pytest.approx(110.0)


def test_zero_close_does_not_produce_nan():
    """A malformed bar must degrade to unadjusted, not poison the frame."""
    rows = _payload(
        [
            {
                "date": "2024-01-02",
                "open": 100.0,
                "high": 110.0,
                "low": 90.0,
                "close": 0.0,
                "adjusted_close": 50.0,
                "volume": 1_000.0,
            }
        ]
    )
    bars = _provider(rows).fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL).bars
    assert bars.notna().all().all()


def test_missing_adjusted_close_falls_back_to_raw():
    rows = _payload(
        [
            {
                "date": "2024-01-02",
                "open": 100.0,
                "high": 110.0,
                "low": 90.0,
                "close": 100.0,
                "volume": 1_000.0,
            }
        ]
    )
    bars = _provider(rows).fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL).bars
    assert bars.iloc[0]["close"] == pytest.approx(100.0)


# -- shape and protocol -----------------------------------------------------


def test_frame_matches_the_canonical_schema():
    rows = _payload(
        [
            {
                "date": "2024-01-03",
                "open": 2.0,
                "high": 3.0,
                "low": 1.0,
                "close": 2.0,
                "adjusted_close": 2.0,
                "volume": 10.0,
            },
            {
                "date": "2024-01-02",
                "open": 1.0,
                "high": 2.0,
                "low": 0.5,
                "close": 1.0,
                "adjusted_close": 1.0,
                "volume": 10.0,
            },
        ]
    )
    bars = _provider(rows).fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL).bars

    assert list(bars.columns) == ["open", "high", "low", "close", "volume", "adj_factor"]
    assert bars.index.name == "timestamp"
    assert str(pd.DatetimeIndex(bars.index).tz) == "UTC"
    assert bars.index.is_monotonic_increasing, "rows must be sorted, API order is not"


def test_result_passes_the_quality_suite():
    """Equities are session-based, so gaps are weekends — not missing data."""
    rows = _payload(
        [
            {
                "date": f"2024-01-0{d}",
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "adjusted_close": 100.0,
                "volume": 1_000.0,
            }
            for d in range(2, 6)
        ]
    )
    result = _provider(rows).fetch_ohlcv(
        SYM, Timeframe.D1, datetime(2024, 1, 2, tzinfo=UTC), datetime(2024, 1, 5, tzinfo=UTC)
    )
    report = check_result(result, expect_continuous=False)
    assert report.ok, str(report)


def test_empty_response_gives_an_empty_frame():
    result = _provider([]).fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL)
    assert result.is_empty
    assert list(result.bars.columns) == ["open", "high", "low", "close", "volume", "adj_factor"]


# -- errors -----------------------------------------------------------------


def test_intraday_timeframe_is_rejected_clearly():
    with pytest.raises(ValueError, match="/eod endpoint serves"):
        _provider([]).fetch_ohlcv(SYM, Timeframe.H1, SINCE, UNTIL)


def test_naive_datetime_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        _provider([]).fetch_ohlcv(SYM, Timeframe.D1, datetime(2024, 1, 1), UNTIL)  # noqa: DTZ001


def test_reversed_window_rejected():
    with pytest.raises(ValueError, match="is after"):
        _provider([]).fetch_ohlcv(SYM, Timeframe.D1, UNTIL, SINCE)


def test_empty_token_rejected():
    with pytest.raises(ValueError, match="must not be empty"):
        EODHDProvider("")


def test_demo_token_rejects_unavailable_symbols():
    """Fail before spending a call, with the list of what does work."""
    provider = EODHDProvider("demo")
    with pytest.raises(ValueError, match="not available on the demo token"):
        provider.fetch_ohlcv(Symbol("MSFT.US"), Timeframe.D1, SINCE, UNTIL)


def test_persistent_rate_limit_raises_after_retrying():
    """A 429 is retried with backoff, then surfaced with actionable advice."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429)

    provider = EODHDProvider(
        "k",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_base_delay=0.0,
        max_retries=3,
    )
    with pytest.raises(RuntimeError, match="rate limit still hit"):
        provider.fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL)
    assert calls["n"] == 3, "did not retry the expected number of times"


def test_transient_rate_limit_recovers():
    """The case that matters: one 429, then success. Must not lose the symbol."""
    calls = {"n": 0}
    rows = [
        {
            "date": "2024-01-02",
            "open": 1.0,
            "high": 2.0,
            "low": 0.5,
            "close": 1.0,
            "adjusted_close": 1.0,
            "volume": 10.0,
        }
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(429) if calls["n"] == 1 else httpx.Response(200, json=rows)

    provider = EODHDProvider(
        "k",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        retry_base_delay=0.0,
    )
    result = provider.fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL)
    assert len(result.bars) == 1
    assert calls["n"] == 2


def test_bad_token_message_points_at_dotenv():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401)

    provider = EODHDProvider("bad", client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(PermissionError, match="EODHD_API_KEY"):
        provider.fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL)


def test_an_http_error_never_carries_the_token():
    """Found by audit. The credential was one 404 away from the log file.

    ``raise_for_status`` renders the full request URL in the exception message
    and the token is a query parameter. ``bulk.download_universe`` formats that
    message into ``result.failed[symbol]``, and ``scripts/build_universe.py``
    writes it out with ``logger.warning``. Across 22,816 symbols a 404 on a
    delisted ticker is a certainty, not a risk — so the key would have reached
    the log, journalctl and the terminal scrollback on an ordinary run.
    """
    secret = "sk-live-do-not-leak-me"

    def handler(request: httpx.Request) -> httpx.Response:
        assert secret in str(request.url), "test is not exercising the leak path"
        return httpx.Response(404)

    provider = EODHDProvider(secret, client=httpx.Client(transport=httpx.MockTransport(handler)))
    with pytest.raises(EODHDError) as raised:
        provider.fetch_ohlcv(SYM, Timeframe.D1, SINCE, UNTIL)

    rendered = f"{type(raised.value).__name__}: {raised.value}"
    assert secret not in rendered
    assert "api_token" not in rendered
    assert "404" in rendered


def test_the_token_is_not_readable_off_the_provider():
    """A plain attribute is one repr() or debugger screenshot from exposure."""
    provider = EODHDProvider("sk-live-do-not-leak-me")
    assert "sk-live-do-not-leak-me" not in repr(provider)
    assert "sk-live-do-not-leak-me" not in str(vars(provider))


def test_satisfies_the_dataprovider_protocol():
    assert isinstance(EODHDProvider("demo"), DataProvider)


def test_demo_symbols_listed_without_a_call():
    assert EODHDProvider("demo").list_symbols() == sorted(Symbol(s) for s in DEMO_SYMBOLS)


# -- live, excluded from CI -------------------------------------------------


@pytest.mark.network
def test_live_demo_token_returns_adjusted_history():
    """Real call against the demo token. Costs nothing and needs no account."""
    with EODHDProvider("demo") as provider:
        result = provider.fetch_ohlcv(
            SYM, Timeframe.D1, datetime(1995, 1, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)
        )

    assert len(result.bars) > 7_000
    assert check_result(result, expect_continuous=False).ok
    # The 1995 adjusted close is ~135x below the raw close, so an unadjusted
    # series would show a phantom collapse across every split.
    assert result.bars["close"].iloc[0] < 1.0
