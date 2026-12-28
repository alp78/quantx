"""Parquet bar storage.

Two properties matter more than anything else here:

**Idempotent.** Writing the same bars twice produces byte-identical files. Every
non-deterministic Parquet knob is pinned — no dictionary encoding, fixed row
group size, fixed compression, no index metadata. Re-running an ingest must be
free of consequence, otherwise you can never safely re-run one.

**Deduplicating.** Overlapping fetches are normal (pagination windows overlap,
and re-ingesting a day is routine). ``upsert`` merges on timestamp, keeping the
newest value, so the store converges rather than accumulating duplicates.
"""

from __future__ import annotations

import hashlib
import os
from datetime import datetime
from pathlib import Path
from typing import Final

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from quantx.types import ADJ_FACTOR, OHLCV_COLUMNS, TIMESTAMP_INDEX, Symbol, Timeframe

__all__ = ["SCHEMA", "STORED_COLUMNS", "BarStore"]

#: Fixed physical schema. Pinning this is what makes writes reproducible —
#: letting pyarrow infer types would let dtype drift change the bytes on disk.
SCHEMA = pa.schema(
    [
        pa.field(TIMESTAMP_INDEX, pa.timestamp("ms", tz="UTC"), nullable=False),
        pa.field("open", pa.float64(), nullable=False),
        pa.field("high", pa.float64(), nullable=False),
        pa.field("low", pa.float64(), nullable=False),
        pa.field("close", pa.float64(), nullable=False),
        pa.field("volume", pa.float64(), nullable=False),
        pa.field(ADJ_FACTOR, pa.float64(), nullable=False),
    ]
)

#: Columns written to disk. ``adj_factor`` defaults to 1.0 for providers that do
#: not adjust, so a venue like a crypto exchange needs no changes.
STORED_COLUMNS: Final[tuple[str, ...]] = (*OHLCV_COLUMNS, ADJ_FACTOR)

_ROW_GROUP_SIZE = 100_000
_COMPRESSION = "zstd"
_COMPRESSION_LEVEL = 3


def _safe(name: str) -> str:
    """Filesystem-safe symbol. ``BTC/USDT`` -> ``BTC-USDT``."""
    return name.replace("/", "-").replace(":", "_").replace(" ", "_")


class BarStore:
    """Parquet store laid out as ``root/provider/SYMBOL/timeframe.parquet``."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    # -- paths -------------------------------------------------------------

    def path_for(self, provider: str, symbol: Symbol, timeframe: Timeframe) -> Path:
        return self.root / _safe(provider) / _safe(str(symbol)) / f"{timeframe.value}.parquet"

    def exists(self, provider: str, symbol: Symbol, timeframe: Timeframe) -> bool:
        return self.path_for(provider, symbol, timeframe).exists()

    # -- normalisation -----------------------------------------------------

    @staticmethod
    def normalise(df: pd.DataFrame) -> pd.DataFrame:
        """Canonical form: UTC index named ``timestamp``, sorted, deduped, float64.

        Applied on both write and read so a round trip is the identity function.
        """
        source = df.copy()

        idx = source.index
        if not isinstance(idx, pd.DatetimeIndex):
            raise TypeError(f"expected a DatetimeIndex, got {type(idx).__name__}")

        missing = [c for c in OHLCV_COLUMNS if c not in source.columns]
        if missing:
            raise ValueError(f"missing required columns: {missing}")

        idx = idx.tz_localize("UTC") if idx.tz is None else idx.tz_convert("UTC")

        # Millisecond resolution matches SCHEMA and every exchange API.
        # `as_unit` changes the dtype resolution, not just the values — without
        # it a read-back frame is datetime64[ms] while a normalised one is
        # datetime64[us], and the round trip stops being the identity.
        # pandas-stubs omits DatetimeIndex.floor; it exists at runtime.
        idx = idx.floor("ms").as_unit("ms")  # pyright: ignore[reportAttributeAccessIssue]
        idx.name = TIMESTAMP_INDEX

        # An unadjusted venue supplies no factor; 1.0 makes raw == adjusted.
        if ADJ_FACTOR not in source.columns:
            source[ADJ_FACTOR] = 1.0

        out = pd.DataFrame(
            {c: source[c].to_numpy(dtype="float64") for c in STORED_COLUMNS}, index=idx
        )

        # Last write wins on a duplicate timestamp: a re-fetch corrects a bar
        # rather than duplicating it.
        return out.loc[~idx.duplicated(keep="last")].sort_index()

    # -- io ----------------------------------------------------------------

    def write(self, provider: str, symbol: Symbol, timeframe: Timeframe, df: pd.DataFrame) -> Path:
        """Overwrite the file for this key. Deterministic for identical input."""
        path = self.path_for(provider, symbol, timeframe)
        path.parent.mkdir(parents=True, exist_ok=True)

        frame = self.normalise(df)
        table = pa.Table.from_pandas(
            frame.reset_index(),
            schema=SCHEMA,
            preserve_index=False,  # pandas index metadata embeds non-deterministic bits
        )

        # Write beside the target and rename into place. `Path.replace` is atomic
        # on POSIX, so a reader either sees the previous file or the new one and
        # never a half-written footer.
        #
        # Without this, a crash mid-write (OOM, SIGKILL, a full disk during an
        # hour-long universe download) leaves a corrupt parquet. The next run's
        # `bulk._plan` reads every stored file to check coverage, the
        # ArrowInvalid propagates out of the planning phase, and *no* symbol
        # gets downloaded — one truncated file bricks the whole store until
        # someone finds it by hand.
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            pq.write_table(
                table,
                temporary,
                compression=_COMPRESSION,
                compression_level=_COMPRESSION_LEVEL,
                use_dictionary=False,
                write_statistics=True,
                row_group_size=_ROW_GROUP_SIZE,
                store_schema=True,
                coerce_timestamps="ms",
            )
            temporary.replace(path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return path

    def read(
        self,
        provider: str,
        symbol: Symbol,
        timeframe: Timeframe,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> pd.DataFrame:
        """Read bars, optionally windowed. Empty frame if nothing is stored."""
        path = self.path_for(provider, symbol, timeframe)
        if not path.exists():
            return self._empty()

        # Pushed into the reader rather than applied after. The panel load
        # opens ~16,000 of these per cycle and most requests want a window, so
        # decoding rows only to drop them is the bulk of that cost.
        filters = []
        if since is not None:
            filters.append((TIMESTAMP_INDEX, ">=", since))
        if until is not None:
            filters.append((TIMESTAMP_INDEX, "<=", until))

        table = pq.read_table(path, schema=SCHEMA, filters=filters or None)
        return table.to_pandas().set_index(TIMESTAMP_INDEX).sort_index()

    def upsert(self, provider: str, symbol: Symbol, timeframe: Timeframe, df: pd.DataFrame) -> Path:
        """Merge new bars into what is stored. Newer values win on collision."""
        incoming = self.normalise(df)
        existing = self.read(provider, symbol, timeframe)

        # `incoming` second so normalise's keep="last" prefers the fresh value.
        merged = incoming if existing.empty else pd.concat([existing, incoming])
        return self.write(provider, symbol, timeframe, merged)

    # -- helpers -----------------------------------------------------------

    @staticmethod
    def _empty() -> pd.DataFrame:
        idx = pd.DatetimeIndex([], tz="UTC", name=TIMESTAMP_INDEX)
        return pd.DataFrame({c: pd.Series(dtype="float64") for c in STORED_COLUMNS}, index=idx)

    def checksum(self, provider: str, symbol: Symbol, timeframe: Timeframe) -> str | None:
        """SHA-256 of the stored file. Used to prove writes are idempotent."""
        path = self.path_for(provider, symbol, timeframe)
        if not path.exists():
            return None
        return hashlib.sha256(path.read_bytes()).hexdigest()
