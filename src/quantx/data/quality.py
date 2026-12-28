"""Data quality checks.

Bad data is the quietest way to build a backtest that means nothing. None of
these checks are clever; the value is that they run every time and fail loudly
rather than letting a corrupt frame through to the engine.

Severity:
    ERROR    the frame is not safe to backtest on. Raises via
             :meth:`QualityReport.raise_if_failed`.
    WARNING  worth a human look, but legitimate cases exist (a real exchange
             outage produces a real gap; a 4:1 split produces a real outlier).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd

if TYPE_CHECKING:
    from quantx.data.provider import FetchResult

from quantx.types import OHLCV_COLUMNS, TIMESTAMP_INDEX, Timeframe

__all__ = [
    "SPIKE_RATIO",
    "DataQualityError",
    "QualityIssue",
    "QualityReport",
    "Severity",
    "bad_price_mask",
    "check_frame",
    "check_result",
    "recycled_ticker_mask",
]

#: A departure from the local price level by this factor, in both directions and
#: returned from, is a bad print rather than a price. Real securities do move 5x;
#: they do not move 5x away from a level that is unchanged on the far side.
SPIKE_RATIO = 5.0

#: Bars each side used to establish the local price level. A median over this
#: many bars tolerates a run of consecutive bad prints without being dragged.
SPIKE_WINDOW = 11

#: A one-bar price change by this factor that the series then *keeps* is not a
#: price move — it is the join between two different securities sharing a
#: recycled ticker. Set far above SPIKE_RATIO: a real stock can fall 80% in a
#: day on fraud or a failed trial, but not 95% and carry on trading normally.
DISCONTINUITY_RATIO = 20.0

#: A segment shorter than this cannot be the dominant security however much
#: traded value its prices imply, because corrupt prices imply a great deal.
MIN_SEGMENT_BARS = 20

#: Longest run of terminal stub prices to treat as a vendor artefact. Measured
#: over 13,886 US tickers the observed runs are 1 to 7 bars, median 1. A real
#: collapse that a stock then lives at persists for months, so anything longer
#: than this is kept as price history.
MAX_TERMINAL_STUB = 21

#: A single-bar move larger than this is flagged as a possible split or bad tick.
DEFAULT_OUTLIER_LOG_RETURN = 0.5  # ~65% up / ~39% down

#: How far after the requested start the data may legitimately begin before the
#: coverage check escalates to an error. Covers listing dates and venue quirks.
DEFAULT_COVERAGE_SLACK = timedelta(days=7)

#: Fewer bars than this and there are no returns to inspect.
_MIN_BARS_FOR_RETURNS = 2


class Severity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class DataQualityError(Exception):
    """Raised when a frame fails a check that makes it unsafe to trade on."""


@dataclass(frozen=True, slots=True)
class QualityIssue:
    check: str
    severity: Severity
    message: str
    count: int = 0
    sample: tuple[str, ...] = ()

    def __str__(self) -> str:
        head = f"[{self.severity.value.upper()}] {self.check}: {self.message}"
        if self.sample:
            head += f" | e.g. {', '.join(self.sample)}"
        return head


@dataclass(slots=True)
class QualityReport:
    symbol: str
    timeframe: Timeframe
    n_bars: int
    issues: list[QualityIssue] = field(default_factory=list)

    @property
    def errors(self) -> list[QualityIssue]:
        return [i for i in self.issues if i.severity is Severity.ERROR]

    @property
    def warnings(self) -> list[QualityIssue]:
        return [i for i in self.issues if i.severity is Severity.WARNING]

    @property
    def ok(self) -> bool:
        """True when nothing would make this frame unsafe to backtest on."""
        return not self.errors

    def raise_if_failed(self) -> None:
        if self.ok:
            return
        detail = "\n  ".join(str(i) for i in self.errors)
        raise DataQualityError(
            f"{self.symbol} {self.timeframe.value}: "
            f"{len(self.errors)} error(s) in {self.n_bars} bars\n  {detail}"
        )

    def __str__(self) -> str:
        if not self.issues:
            return f"{self.symbol} {self.timeframe.value}: {self.n_bars} bars, clean"
        lines = [
            f"{self.symbol} {self.timeframe.value}: {self.n_bars} bars, "
            f"{len(self.errors)} error(s), {len(self.warnings)} warning(s)"
        ]
        lines += [f"  {i}" for i in self.issues]
        return "\n".join(lines)


def _sample(values: Any, n: int = 3) -> tuple[str, ...]:
    return tuple(str(v) for v in list(values)[:n])


def _error(check: str, message: str, **kw: Any) -> QualityIssue:
    return QualityIssue(check, Severity.ERROR, message, **kw)


def _warn(check: str, message: str, **kw: Any) -> QualityIssue:
    return QualityIssue(check, Severity.WARNING, message, **kw)


# -- individual checks ------------------------------------------------------


def _check_schema(df: pd.DataFrame) -> list[QualityIssue]:
    missing = [c for c in OHLCV_COLUMNS if c not in df.columns]
    if missing:
        return [_error("schema", f"missing columns: {missing}")]

    if list(df.columns) != list(OHLCV_COLUMNS):
        return [
            _warn(
                "schema",
                f"column order is {list(df.columns)}, canonical is {list(OHLCV_COLUMNS)}",
            )
        ]
    return []


def _check_index(df: pd.DataFrame) -> tuple[list[QualityIssue], pd.DatetimeIndex | None]:
    """Validate the index and, when it is usable, hand it back narrowed."""
    idx = df.index
    if not isinstance(idx, pd.DatetimeIndex):
        return [_error("index_type", f"index is {type(idx).__name__}")], None

    issues: list[QualityIssue] = []

    if idx.tz is None:
        issues.append(
            _error("index_tz", "index is timezone-naive; all timestamps must be tz-aware UTC")
        )
    elif str(idx.tz).upper() != "UTC":
        issues.append(_error("index_tz", f"index tz is {idx.tz}, expected UTC"))

    if idx.name != TIMESTAMP_INDEX:
        issues.append(
            _warn("index_name", f"index name is {idx.name!r}, expected {TIMESTAMP_INDEX!r}")
        )

    dupes = idx.duplicated()
    if bool(dupes.any()):
        issues.append(
            _error(
                "duplicate_timestamps",
                f"{int(dupes.sum())} duplicate timestamps",
                count=int(dupes.sum()),
                sample=_sample(idx[dupes]),
            )
        )

    if not idx.is_monotonic_increasing:
        issues.append(_error("monotonic", "index is not sorted ascending"))

    return issues, idx


def _check_values(df: pd.DataFrame, idx: pd.DatetimeIndex) -> list[QualityIssue]:
    issues: list[QualityIssue] = []
    numeric = df[list(OHLCV_COLUMNS)]

    nan_counts = numeric.isna().sum()
    if bool(nan_counts.any()):
        bad = {k: int(v) for k, v in nan_counts.items() if v}
        issues.append(_error("nan", f"NaN values: {bad}", count=int(nan_counts.sum())))

    inf_mask = np.isinf(numeric.to_numpy(dtype="float64", na_value=0.0))
    if bool(inf_mask.any()):
        issues.append(
            _error("infinite", f"{int(inf_mask.sum())} infinite values", count=int(inf_mask.sum()))
        )

    non_positive = (df[["open", "high", "low", "close"]] <= 0).any(axis=1).to_numpy()
    if bool(non_positive.any()):
        issues.append(
            _error(
                "non_positive_price",
                f"{int(non_positive.sum())} bars with a price <= 0",
                count=int(non_positive.sum()),
                sample=_sample(idx[non_positive]),
            )
        )

    negative_volume = (df["volume"] < 0).to_numpy()
    if bool(negative_volume.any()):
        issues.append(
            _error(
                "negative_volume",
                f"{int(negative_volume.sum())} bars with negative volume",
                count=int(negative_volume.sum()),
                sample=_sample(idx[negative_volume]),
            )
        )

    issues.extend(_check_frozen(df, idx))
    return issues


#: Consecutive identical closes before a run is called frozen.
#:
#: A halted or illiquid name genuinely prints the same close for days, so this
#: is a WARNING. Five is long enough to skip ordinary thin trading and short
#: enough to catch a vendor repeating its last known value — which is the
#: dangerous case, because a frozen run has zero volatility and zero return and
#: therefore passes every other check in this module while being fabricated.
_FROZEN_RUN = 5


def _check_frozen(df: pd.DataFrame, idx: pd.DatetimeIndex) -> list[QualityIssue]:
    """Runs of an identical close, which a vendor backfill looks exactly like."""
    close = df["close"].to_numpy(dtype="float64")
    if close.size < _FROZEN_RUN:
        return []

    unchanged = np.zeros(close.size, dtype=bool)
    unchanged[1:] = close[1:] == close[:-1]

    # Length of the run of unchanged closes ending at each bar.
    run = np.zeros(close.size, dtype=np.int64)
    for i in range(1, close.size):
        run[i] = run[i - 1] + 1 if unchanged[i] else 0

    frozen = run >= _FROZEN_RUN - 1
    if not bool(frozen.any()):
        return []
    return [
        _warn(
            "frozen_price",
            f"{int(frozen.sum())} bars end a run of {_FROZEN_RUN}+ identical closes",
            count=int(frozen.sum()),
            sample=_sample(idx[frozen]),
        )
    ]


def _check_ohlc(df: pd.DataFrame, idx: pd.DatetimeIndex) -> list[QualityIssue]:
    """High and low must bracket open and close. Violations mean a broken feed."""
    body_max = df[["open", "close"]].max(axis=1)
    body_min = df[["open", "close"]].min(axis=1)
    bad = ((df["high"] < body_max) | (df["low"] > body_min) | (df["high"] < df["low"])).to_numpy()

    if not bool(bad.any()):
        return []
    return [
        _error(
            "ohlc_consistency",
            f"{int(bad.sum())} bars where high/low do not bracket open/close",
            count=int(bad.sum()),
            sample=_sample(idx[bad]),
        )
    ]


def _check_grid(
    idx: pd.DatetimeIndex, timeframe: Timeframe, *, expect_continuous: bool
) -> list[QualityIssue]:
    """Check bars land on the timeframe grid, and look for missing ones.

    Works in explicit int64 nanoseconds rather than Timedelta arithmetic: the
    result is independent of the index resolution, and avoids Series/timedelta
    operations that pandas' stubs do not model.
    """
    issues: list[QualityIssue] = []
    step_ns = timeframe.milliseconds * 1_000_000
    stamps = idx.to_numpy(dtype="datetime64[ns]")
    deltas = np.diff(stamps).astype("timedelta64[ns]").astype(np.int64)
    later = idx[1:]  # deltas[i] is the step arriving at later[i]

    misaligned = deltas % step_ns != 0
    if bool(misaligned.any()):
        issues.append(
            _error(
                "grid_alignment",
                f"{int(misaligned.sum())} bars not on the {timeframe.value} grid",
                count=int(misaligned.sum()),
                sample=_sample(later[misaligned]),
            )
        )

    if expect_continuous:
        gapped = deltas > step_ns
        if bool(gapped.any()):
            total_missing = int(((deltas[gapped] - step_ns) // step_ns).sum())
            issues.append(
                _warn(
                    "gaps",
                    f"{int(gapped.sum())} gap(s), ~{total_missing} missing bars",
                    count=total_missing,
                    sample=_sample(later[gapped]),
                )
            )

    return issues


def _check_outliers(
    df: pd.DataFrame, idx: pd.DatetimeIndex, threshold: float
) -> list[QualityIssue]:
    if len(df) < _MIN_BARS_FOR_RETURNS:
        return []

    with np.errstate(divide="ignore", invalid="ignore"):
        log_close = np.log(df["close"].to_numpy(dtype="float64"))

    moves = pd.Series(np.diff(log_close), index=idx[1:])
    extreme = moves.loc[moves.abs() > threshold]
    if not len(extreme):
        return []

    return [
        _warn(
            "outlier",
            f"{len(extreme)} bar(s) moved more than {threshold:.2f} in log terms "
            f"— possible split or bad tick",
            count=len(extreme),
            sample=_sample(extreme.index),
        )
    ]


# -- orchestration ----------------------------------------------------------


def bad_price_mask(
    open_: pd.DataFrame,
    high: pd.DataFrame,
    low: pd.DataFrame,
    close: pd.DataFrame,
    *,
    spike_ratio: float = SPIKE_RATIO,
    window: int = SPIKE_WINDOW,
    max_terminal_stub: int = MAX_TERMINAL_STUB,
) -> pd.DataFrame:
    """Bars whose prices cannot be real, as a boolean mask over a wide panel.

    Two defects, both found by Test C on EODHD's US history:

    * **Non-positive prices.** ANG.US 2003-12-16 has every OHLCV field at
      exactly 0.0. Zero is finite, so it passes every ``isfinite`` guard, sits
      below any stop, and books the position out at a 100% loss.
    * **Interleaved histories.** EODHD returns, for TRA.US, closes of 18,037.80
      and 1.69 on consecutive sessions, and for CBE.US 163 / 0.01 / 163 / 0.005.
      Verified against the raw API: ``close == adjusted_close`` on every one of
      those rows, so this is the vendor's data and not an adjustment artefact.
      It has the signature of a recycled ticker whose two securities have been
      merged into one series.

    Only 0.07% of this universe is affected, which sounds ignorable and is not:
    a momentum ranker **selects for** corrupt bars, because a bad print
    manufactures exactly the enormous trailing return the ranking is looking
    for. 535 bad symbols dominated a 13,886-symbol backtest.

    The test is *isolation*, not size: a bar is bad when it sits more than
    ``spike_ratio`` away from the local price level on **both** sides while
    those two levels agree with each other. A genuine step re-rates the level,
    so the two sides disagree and nothing is flagged; an excursion of any length
    up to the window leaves the level unchanged and is flagged. Levels are
    medians so a run of consecutive bad prints cannot drag them.

    **On the use of later bars.** This needs bars after *i* to know the level
    was unchanged, so it is not a rule that could run unchanged in live trading,
    and it must never be applied to anything the strategy trades on. It is used
    here to delete rows the vendor should not have sent. The live analogue is
    stricter and available in real time: reject any print more than
    ``spike_ratio`` from the prevailing level on sight, without waiting for
    confirmation. Requiring the far side here only avoids deleting real moves.
    """
    non_positive = (open_ <= 0) | (high <= 0) | (low <= 0) | (close <= 0)
    valid = close.where(close > 0)

    minimum = max(3, window // 3)
    before = valid.rolling(window, min_periods=minimum).median().shift(1)
    after = valid[::-1].rolling(window, min_periods=minimum).median()[::-1].shift(-1)

    def _departs(level: pd.DataFrame) -> pd.DataFrame:
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio = valid / level
        return (ratio > spike_ratio) | (ratio < 1.0 / spike_ratio)

    with np.errstate(divide="ignore", invalid="ignore"):
        across = before / after
    level_holds = (across <= spike_ratio) & (across >= 1.0 / spike_ratio)

    departs_before, departs_after = _departs(before), _departs(after)
    excursion = level_holds & departs_before & departs_after

    # A stub at either end has no level on one side, so the two-sided test above
    # cannot see it. Leading stubs are the mirror image of terminal ones, so run
    # the same rule over the reversed series.
    terminal = _terminal_stub(valid, departs_before, max_terminal_stub)
    leading = _terminal_stub(valid[::-1], departs_after[::-1], max_terminal_stub)[::-1]

    return (non_positive | excursion.fillna(False) | terminal | leading).fillna(False)


def recycled_ticker_mask(
    close: pd.DataFrame,
    volume: pd.DataFrame | None = None,
    *,
    ratio: float = DISCONTINUITY_RATIO,
    window: int = 5,
    min_segment_bars: int = MIN_SEGMENT_BARS,
) -> pd.DataFrame:
    """Bars belonging to a *different security* than the rest of the column.

    FBF.US is FleetBoston at $42 until 2003-12-18 and a sub-dollar penny stock
    from 2003-12-19 to 2018 — 4,502 bars of two unrelated companies joined
    end-to-end under one code, because the ticker was reused after Bank of
    America bought FleetBoston. LGF.US does the same across the 2016 share-class
    reclassification. 615 of 13,886 symbols carry such a join, averaging six
    each.

    This is not a bad print and scrubbing individual bars cannot fix it: the
    engine holds a position through missing bars, so it would simply resume
    marking FleetBoston at the penny stock's price and book a 99.8% loss on what
    was a takeover.

    So the series is cut at each discontinuity and only the **dominant** segment
    is kept — the one with the most traded value, which is the security the
    liquidity filters are about. Everything else is blanked. That discards real
    history for the other segment, which is the honest trade-off: a fuller
    treatment would split the column into separate synthetic symbols, and this
    is the point to revisit if a strategy ever needs the discarded side.

    Segments shorter than ``min_segment_bars`` cannot win on value, however
    large it looks. Corrupt prices inflate traded value enormously — Marvell's
    three bad opening bars price out at $3.4 trillion against the $120M/day of
    the real company — so weighting by value alone keeps the garbage and
    discards 4,906 genuine bars. Length decides only when no segment clears the
    floor.
    """
    blank = pd.DataFrame(False, index=close.index, columns=close.columns)
    valid = close.where(close > 0)

    # Levels are measured over the last and next *known* prices, not over raw
    # rows. Lions Gate's post-reclassification segment trades on 4 days out of
    # 20, so a plain rolling median never reaches min_periods, the forward level
    # comes back NaN, and a 52x join goes undetected — leaving a position to be
    # marked from $26 down to $0.50 and booked at -97.5%.
    before = valid.ffill().rolling(window, min_periods=2).median().shift(1)
    after = valid.bfill()[::-1].rolling(window, min_periods=2).median()[::-1].shift(-1)
    with np.errstate(divide="ignore", invalid="ignore"):
        step, regime = valid / before, after / before

    def _beyond(frame: pd.DataFrame) -> pd.DataFrame:
        return (frame > ratio) | (frame < 1.0 / ratio)

    # The bar must jump *and* the level on the far side must stay jumped —
    # otherwise it is a round-trip spike, which bad_price_mask already handles.
    joins = (_beyond(step) & _beyond(regime)).fillna(False)
    affected = joins.any(axis=0)
    if not bool(affected.any()):
        return blank

    segments = joins.cumsum(axis=0)
    observed = valid.notna().astype(float)
    weight = valid * volume if volume is not None else observed
    for column in close.columns[affected.to_numpy()]:
        labels = segments[column].to_numpy()
        bars = np.bincount(labels, weights=observed[column].to_numpy())
        value = np.bincount(labels, weights=np.nan_to_num(weight[column].to_numpy()))
        long_enough = bars >= min_segment_bars
        score = np.where(long_enough, value, -1.0) if long_enough.any() else bars
        blank[column] = labels != int(score.argmax())
    return blank


def _terminal_stub(valid: pd.DataFrame, departs_before: pd.DataFrame, max_run: int) -> pd.DataFrame:
    """The final run of prices that leaves the level and never comes back.

    FleetBoston is acquired by Bank of America and EODHD writes 42.67 -> 0.055
    for the rest of the series; Lions Gate reclassifies its shares and the last
    bar is 0.50. Neither is a price. There is no level on the far side to
    compare against, so :func:`bad_price_mask`'s two-sided test cannot see them,
    and a held position books a 99.8% loss on what was in fact an acquisition.

    Run reversed, the same rule catches the mirror defect at the *start* of a
    series, which EODHD has in quantity: Marvell's first three bars are scaled
    by roughly 1000 (a raw close of 57,984 against 57 three sessions later), and
    TechnipFMC's first bar is the sentinel 999999.9999.

    **This leaves a known upward bias.** Blanking these bars makes the position
    exit at the last real price. For an acquisition that is roughly the deal
    price and close to correct; for a genuine wipeout it is optimistic. The
    proper treatment is an explicit delisting return — around -30% for a
    performance-related NYSE/AMEX delisting and worse on NASDAQ, per Shumway
    (1997) — applied by exit reason. That is not implemented yet, and until it
    is, results for systems that hold through delistings read slightly high.
    """
    observed = valid.notna()
    # True from this bar to the end of the symbol's data, ignoring absent bars.
    never_recovers = departs_before.where(observed).fillna(True)[::-1].cummin()[::-1]
    terminal = (departs_before & never_recovers.astype(bool) & observed).fillna(False)

    # A real collapse the stock then lives at is price history, not a stub.
    run_length = terminal.sum(axis=0)
    return terminal.mul(run_length <= max_run, axis=1).astype(bool)


def check_frame(
    df: pd.DataFrame,
    symbol: str,
    timeframe: Timeframe,
    *,
    expect_continuous: bool = True,
    outlier_log_return: float = DEFAULT_OUTLIER_LOG_RETURN,
) -> QualityReport:
    """Structural and statistical checks on a bar frame.

    ``expect_continuous`` should be True for 24/7 venues (crypto) where every
    grid slot ought to have a bar. Set it False for session-based markets, where
    absent bars are weekends and holidays rather than missing data — those need
    an exchange calendar, not a naive grid.
    """
    report = QualityReport(symbol=symbol, timeframe=timeframe, n_bars=len(df))

    schema_issues = _check_schema(df)
    report.issues.extend(schema_issues)
    if any(i.severity is Severity.ERROR for i in schema_issues):
        return report  # nothing else is meaningful without the columns

    if df.empty:
        report.issues.append(_error("empty", "frame contains no bars"))
        return report

    index_issues, idx = _check_index(df)
    report.issues.extend(index_issues)
    if idx is None:
        return report

    report.issues.extend(_check_values(df, idx))
    report.issues.extend(_check_ohlc(df, idx))

    # Grid checks are only meaningful on a sorted, deduplicated index.
    if idx.is_monotonic_increasing and not bool(idx.duplicated().any()):
        report.issues.extend(_check_grid(idx, timeframe, expect_continuous=expect_continuous))

    report.issues.extend(_check_outliers(df, idx, outlier_log_return))
    return report


def check_result(
    result: FetchResult,
    *,
    expect_continuous: bool = True,
    coverage_slack: timedelta = DEFAULT_COVERAGE_SLACK,
    outlier_log_return: float = DEFAULT_OUTLIER_LOG_RETURN,
) -> QualityReport:
    """:func:`check_frame`, plus the coverage check.

    **The coverage check is the reason ``FetchResult`` carries the request.**
    Kraken ignores ``since`` and returns only the most recent ~720 bars with no
    error. Ask for 2013 and you get 2024 — and a backtest built on two years of
    data while you believe it has thirteen. Nothing else here catches that,
    because the returned frame is internally perfect.
    """
    report = check_frame(
        result.bars,
        symbol=str(result.symbol),
        timeframe=result.timeframe,
        expect_continuous=expect_continuous,
        outlier_log_return=outlier_log_return,
    )

    actual_since = result.actual_since
    actual_until = result.actual_until
    if actual_since is None or actual_until is None:
        return report

    shortfall = actual_since - result.requested_since
    if shortfall > coverage_slack:
        report.issues.append(
            _error(
                "coverage",
                f"requested from {result.requested_since:%Y-%m-%d} but data starts "
                f"{actual_since:%Y-%m-%d} ({shortfall.days} days short). "
                f"Either {result.provider!r} ignored `since` (Kraken does this), or the "
                f"symbol listed later — pass a known listing date if so",
            )
        )

    trailing = result.requested_until - actual_until
    if trailing > coverage_slack:
        report.issues.append(
            _warn(
                "coverage",
                f"requested to {result.requested_until:%Y-%m-%d} but data ends "
                f"{actual_until:%Y-%m-%d} ({trailing.days} days short)",
            )
        )

    return report
