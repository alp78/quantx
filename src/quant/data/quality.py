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
    from quant.data.provider import FetchResult

from quant.types import OHLCV_COLUMNS, TIMESTAMP_INDEX, Timeframe

__all__ = [
    "DataQualityError",
    "QualityIssue",
    "QualityReport",
    "Severity",
    "check_frame",
    "check_result",
]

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

    return issues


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
