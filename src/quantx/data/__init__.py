"""Data ingest, validation and storage.

Idempotent by design: re-running an ingest must be free of consequence.
"""

from quantx.data.eodhd_provider import EODHDProvider
from quantx.data.ingest import IngestResult, ingest, ingest_many
from quantx.data.provider import DataProvider, FetchResult
from quantx.data.quality import (
    DataQualityError,
    QualityIssue,
    QualityReport,
    Severity,
    check_frame,
    check_result,
)
from quantx.data.store import BarStore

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
