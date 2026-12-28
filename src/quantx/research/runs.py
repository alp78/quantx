"""Research results that outlive the terminal they were printed in.

Every research script in this project computes something expensive and prints
it. A backtest over the full universe takes minutes; a 200-permutation test
takes twenty. All of it currently lands in a scrollback buffer and is gone.

That is a correctness problem, not just an ergonomic one. Twice now a defect
has invalidated earlier results — an embargo that silently shrank the training
windows, and a permutation null that leaked drift into the shuffled panel — and
both times the question "which of my previous numbers do I now have to throw
away?" had to be answered from memory. A result is only interpretable next to
the code that produced it, so this module records the two together.

**What a run is.** A ``kind`` (backtest, permutation, correlation), the
``params`` that define the experiment, the ``metrics`` that came out, and the
commit those metrics came from. Optionally an equity curve and the round trips.

**Why the id comes from the parameters and not from the clock.** Re-running the
same experiment should replace its result, not add a near-duplicate that has to
be told apart from the original by timestamp. So ``run_id`` is a digest of
``(kind, params)``: the same experiment always lands in the same place.

**Why that does not lose history.** Overwriting the current record would
destroy exactly the evidence the first paragraph is about — you could no longer
see that a number moved when a bug was fixed. So every save also appends to a
per-run ``history.jsonl``, and a save that lands on a different commit logs
which metrics changed. Directories stay at one per experiment; the audit trail
lives inside them.

**A dirty tree is recorded as such.** A result produced from uncommitted work
cannot be reproduced, and the failure mode is that six months later it is
indistinguishable from one that can. :attr:`Provenance.reproducible` is false
for it, and the dashboard is expected to say so on the result's face.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, is_dataclass
from datetime import UTC, datetime
from hashlib import blake2b
from pathlib import Path
from typing import Any, cast

import pandas as pd
from loguru import logger

__all__ = [
    "UNKNOWN_COMMIT",
    "Provenance",
    "RunRecord",
    "RunStore",
    "capture_provenance",
    "metrics_of",
    "run_id_for",
    "trades_frame",
]

#: Stand-in when the tree is not a git checkout at all.
UNKNOWN_COMMIT = "unknown"

#: Hex characters in the parameter digest. 12 is 48 bits — far beyond collision
#: range for a store that will hold hundreds of runs, and short enough to type.
_RUN_ID_DIGITS = 12

_GIT_TIMEOUT = 10.0

#: Columns a trades frame always has, so an empty run still round trips through
#: parquet as a well-formed frame rather than a zero-column one the reader
#: cannot interpret.
_TRADE_COLUMNS = (
    "symbol",
    "entry_time",
    "exit_time",
    "entry_price",
    "exit_price",
    "quantity",
    "costs",
    "pnl",
    "exit_reason",
)

_RECORD_FILE = "run.json"
_HISTORY_FILE = "history.jsonl"
_EQUITY_FILE = "equity.parquet"
_TRADES_FILE = "trades.parquet"


# -- provenance -------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Provenance:
    """Which code produced a result."""

    commit: str
    dirty: bool

    @property
    def reproducible(self) -> bool:
        """Whether this result could be regenerated from a known tree state."""
        return self.commit != UNKNOWN_COMMIT and not self.dirty

    def __str__(self) -> str:
        if self.commit == UNKNOWN_COMMIT:
            return "unknown commit"
        return f"{self.commit[:8]}{'+dirty' if self.dirty else ''}"


def _git(args: list[str], cwd: Path) -> str:
    # Fixed argv and no shell, so nothing here is interpolated into a command.
    completed = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT,
        check=False,
    )
    if completed.returncode != 0:
        raise OSError(completed.stderr.strip() or f"git {' '.join(args)} failed")
    return completed.stdout.strip()


def capture_provenance(repo: Path | None = None) -> Provenance:
    """Read the current commit and whether the tree is clean.

    Failure to reach git is reported as ``unknown`` **and dirty**, not as clean.
    The conservative direction matters: the whole point of the flag is to stop a
    result being trusted more than it deserves, so an unanswerable question has
    to resolve to "not reproducible".
    """
    cwd = repo or Path(__file__).resolve().parent
    try:
        commit = _git(["rev-parse", "HEAD"], cwd)
        dirty = bool(_git(["status", "--porcelain"], cwd))
    except (OSError, subprocess.SubprocessError):
        logger.warning("no git provenance available; recording the run as not reproducible")
        return Provenance(commit=UNKNOWN_COMMIT, dirty=True)
    return Provenance(commit=commit, dirty=dirty)


# -- records ----------------------------------------------------------------


def run_id_for(kind: str, params: Mapping[str, Any]) -> str:
    """A stable id for an experiment, derived from what defines it.

    ``default=str`` in the canonical form means a parameter that is not JSON
    native still contributes to the digest rather than raising. Two runs whose
    parameters differ only in a non-serialisable value therefore still get
    different ids, provided the value's ``str`` differs.
    """
    canonical = json.dumps(dict(params), sort_keys=True, separators=(",", ":"), default=str)
    digest = blake2b(canonical.encode(), digest_size=_RUN_ID_DIGITS // 2).hexdigest()
    return f"{kind}-{digest}"


@dataclass(frozen=True, slots=True)
class RunRecord:
    """One experiment: what was asked, what came out, and from which code."""

    run_id: str
    kind: str
    label: str
    params: dict[str, Any]
    metrics: dict[str, float]
    provenance: Provenance
    created_at: datetime

    def to_json(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "kind": self.kind,
            "label": self.label,
            "params": self.params,
            "metrics": self.metrics,
            "commit": self.provenance.commit,
            "dirty": self.provenance.dirty,
            "created_at": self.created_at.isoformat(),
        }

    @classmethod
    def from_json(cls, payload: Mapping[str, Any]) -> RunRecord:
        return cls(
            run_id=str(payload["run_id"]),
            kind=str(payload["kind"]),
            label=str(payload["label"]),
            params=dict(payload.get("params", {})),
            metrics={k: float(v) for k, v in dict(payload.get("metrics", {})).items()},
            provenance=Provenance(
                commit=str(payload.get("commit", UNKNOWN_COMMIT)),
                dirty=bool(payload.get("dirty", True)),
            ),
            created_at=datetime.fromisoformat(str(payload["created_at"])),
        )


def metrics_of(summary: Any) -> dict[str, float]:
    """Numeric fields of a summary object or mapping, as plain floats.

    Booleans are excluded deliberately. ``isinstance(True, int)`` is true in
    Python, so a flag would otherwise be stored as ``1.0`` and read back as a
    measurement.
    """
    raw: Mapping[str, Any]
    if is_dataclass(summary) and not isinstance(summary, type):
        raw = asdict(summary)
    else:
        raw = cast("Mapping[str, Any]", summary)
    return {
        key: float(value)
        for key, value in raw.items()
        if isinstance(value, int | float) and not isinstance(value, bool)
    }


def _attribute(trade: Any, *names: str, default: Any = None) -> Any:
    """The first of ``names`` this trade has.

    There are two round-trip types in this codebase and they do not agree on
    names: :class:`~quantx.research.engine.Trade` has a signed ``quantity`` and
    no symbol, because the single-asset engine already knows which asset it is
    running; :class:`~quantx.research.portfolio.PortfolioTrade` has ``units``, a
    ``symbol`` and an ``exit_reason``. Reading one shape and being handed the
    other is how this function first failed, on a Test C run that had already
    produced its result.
    """
    for name in names:
        if hasattr(trade, name):
            return getattr(trade, name)
    return default


def trades_frame(trades: Iterable[Any]) -> pd.DataFrame:
    """Round trips as a frame, with fixed columns even when there are none."""
    rows = [
        {
            "symbol": str(_attribute(trade, "symbol", default="")),
            "entry_time": trade.entry_time,
            "exit_time": trade.exit_time,
            "entry_price": trade.entry_price,
            "exit_price": trade.exit_price,
            "quantity": float(_attribute(trade, "quantity", "units", default=0.0)),
            "costs": trade.costs,
            "pnl": trade.pnl,
            "exit_reason": str(_attribute(trade, "exit_reason", default="")),
        }
        for trade in trades
    ]
    return pd.DataFrame(rows, columns=list(_TRADE_COLUMNS))


# -- the store --------------------------------------------------------------


class RunStore:
    """A directory of runs, one subdirectory per experiment."""

    def __init__(self, root: Path) -> None:
        self._root = root

    @property
    def root(self) -> Path:
        return self._root

    def path_for(self, run_id: str) -> Path:
        """The directory for a run, refusing anything that escapes the root.

        ``run_id`` reaches this from a URL query parameter on ``/run/{id}`` and
        ``/compare``, so ``../../.env`` would otherwise be a path the web
        process could read. The dashboard is read-only, which bounds the damage
        to disclosure — but disclosure of ``.env`` is the whole threat model.
        """
        candidate = (self._root / run_id).resolve()
        if not candidate.is_relative_to(self._root.resolve()):
            raise ValueError(f"run id {run_id!r} escapes the run store")
        return candidate

    # -- writing ----------------------------------------------------------

    def save(
        self,
        kind: str,
        label: str,
        params: Mapping[str, Any],
        metrics: Mapping[str, float],
        *,
        equity: pd.Series | None = None,
        trades: Iterable[Any] | None = None,
        repo: Path | None = None,
        now: datetime | None = None,
    ) -> RunRecord:
        """Record an experiment, replacing any previous run of the same one."""
        run_id = run_id_for(kind, params)
        record = RunRecord(
            run_id=run_id,
            kind=kind,
            label=label,
            params=dict(params),
            metrics={k: float(v) for k, v in metrics.items()},
            provenance=capture_provenance(repo),
            created_at=now or datetime.now(UTC),
        )

        previous = self._try_load(run_id)
        directory = self.path_for(run_id)
        directory.mkdir(parents=True, exist_ok=True)

        _write_json(directory / _RECORD_FILE, record.to_json())
        with (directory / _HISTORY_FILE).open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record.to_json(), default=str) + "\n")

        if equity is not None:
            equity.rename("equity").to_frame().to_parquet(directory / _EQUITY_FILE)
        if trades is not None:
            trades_frame(trades).to_parquet(directory / _TRADES_FILE)

        if previous is not None:
            _report_change(previous, record)
        logger.info("saved run {} ({}) at {}", run_id, label, record.provenance)
        return record

    # -- reading ----------------------------------------------------------

    def load(self, run_id: str) -> RunRecord:
        record = self._try_load(run_id)
        if record is None:
            raise KeyError(f"no run {run_id!r} under {self._root}")
        return record

    def records(self, *, kind: str | None = None) -> list[RunRecord]:
        """Every stored run, newest first.

        An unreadable run is skipped with a warning rather than raising: one
        corrupt directory should not make the whole dashboard fail to render.
        """
        found: list[RunRecord] = []
        if not self._root.exists():
            return found
        for directory in sorted(self._root.iterdir()):
            if not (directory / _RECORD_FILE).is_file():
                continue
            try:
                record = RunRecord.from_json(
                    json.loads((directory / _RECORD_FILE).read_text(encoding="utf-8"))
                )
            except (OSError, ValueError, KeyError) as exc:
                logger.warning("skipping unreadable run at {}: {}", directory, exc)
                continue
            if kind is None or record.kind == kind:
                found.append(record)
        return sorted(found, key=lambda r: r.created_at, reverse=True)

    def equity(self, run_id: str) -> pd.Series | None:
        path = self.path_for(run_id) / _EQUITY_FILE
        if not path.is_file():
            return None
        return pd.read_parquet(path)["equity"]

    def trades(self, run_id: str) -> pd.DataFrame | None:
        path = self.path_for(run_id) / _TRADES_FILE
        return pd.read_parquet(path) if path.is_file() else None

    def history(self, run_id: str) -> list[RunRecord]:
        """Every save of this experiment, oldest first."""
        path = self.path_for(run_id) / _HISTORY_FILE
        if not path.is_file():
            return []
        entries: list[RunRecord] = []
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entries.append(RunRecord.from_json(json.loads(line)))
        return entries

    def _try_load(self, run_id: str) -> RunRecord | None:
        path = self.path_for(run_id) / _RECORD_FILE
        if not path.is_file():
            return None
        return RunRecord.from_json(json.loads(path.read_text(encoding="utf-8")))


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    """Write via a temporary file, so a crash cannot leave a half-written run."""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
    temporary.replace(path)


def _report_change(previous: RunRecord, current: RunRecord) -> None:
    """Say what moved when an experiment is re-run against different code.

    This is the line that answers "did fixing that bug change my conclusions?"
    without anyone having to remember what the number used to be.
    """
    if previous.provenance.commit == current.provenance.commit:
        return
    moved = {
        key: (previous.metrics[key], value)
        for key, value in current.metrics.items()
        if key in previous.metrics and previous.metrics[key] != value
    }
    if not moved:
        logger.info("run {} re-run at a new commit; metrics unchanged", current.run_id)
        return
    logger.warning(
        "run {} changed between {} and {}: {}",
        current.run_id,
        previous.provenance,
        current.provenance,
        ", ".join(
            f"{k} {before:.6g} -> {after:.6g}" for k, (before, after) in sorted(moved.items())
        ),
    )
