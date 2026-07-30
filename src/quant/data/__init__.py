"""Data ingest, validation and storage.

Idempotent by design: re-running an ingest must be free of consequence.
"""

from quant.data.eodhd_provider import EODHDProvider
from quant.data.ingest import IngestResult, ingest, ingest_many
from quant.data.provider import DataProvider, FetchResult
from quant.data.quality import (
    DataQualityError,
    QualityIssue,
    QualityReport,
    Severity,
    check_frame,
    check_result,
)
from quant.data.store import BarStore

__all__ = [
    "BarStore",
    "DataProvider",
    "DataQualityError",
    "EODHDProvider",
    "FetchResult",
    "IngestResult",
    "QualityIssue",
    "QualityReport",
    "Severity",
    "check_frame",
    "check_result",
    "ingest",
    "ingest_many",
]
