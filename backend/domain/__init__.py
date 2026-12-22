"""Domain models and states (pure data, no I/O)."""
from backend.domain.models import (
    DocumentProfile,
    ExtractionResult,
    FileRecord,
    FileStatus,
    ExtractionStatus,
    Segment,
    TaskState,
    utc_now,
)

__all__ = [
    "DocumentProfile",
    "ExtractionResult",
    "FileRecord",
    "FileStatus",
    "ExtractionStatus",
    "Segment",
    "TaskState",
    "utc_now",
]
