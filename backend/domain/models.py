"""Domain records for the analysis stage.

Field names mirror specs/*.schema.json so validated payloads can be stored and
reloaded without translation. Timestamps are UTC ISO 8601 strings.
"""
from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex


class FileStatus(str, Enum):
    DISCOVERED = "DISCOVERED"
    EXTRACTED = "EXTRACTED"
    PROFILED = "PROFILED"
    ERROR = "ERROR"
    SKIPPED = "SKIPPED"
    EXCLUDED = "EXCLUDED"


class ExtractionStatus(str, Enum):
    SUCCESS = "SUCCESS"
    PARTIAL = "PARTIAL"
    METADATA_ONLY = "METADATA_ONLY"
    UNKNOWN = "UNKNOWN"
    FAILED = "FAILED"


class TaskState(str, Enum):
    NEW = "NEW"
    ANALYZING = "ANALYZING"
    PAUSED = "PAUSED"
    REVIEW_READY = "REVIEW_READY"
    CANCELLED = "CANCELLED"
    # P3 execution-phase states (docs/03 §1.1)
    PLAN_READY = "PLAN_READY"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    STALE = "STALE"


@dataclass
class FileRecord:
    id: str
    task_id: str
    original_name: str
    relative_path: str
    kind: str = "file"  # file | symlink | package_dir | special
    detected_type: str | None = None
    detected_mime: str | None = None
    detected_confidence: float | None = None
    size: int = 0
    mtime_ns: int = 0
    sha256: str | None = None
    status: str = FileStatus.DISCOVERED.value
    skip_reason: str | None = None
    error: str | None = None
    duplicate_group: str | None = None
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Segment:
    segment_id: str
    text: str
    locator: str
    source_method: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ExtractionResult:
    file_id: str
    detected_type: str | None
    extraction_method: str  # markitdown | paddleocr | text | metadata
    extraction_status: str  # SUCCESS | PARTIAL | METADATA_ONLY | UNKNOWN | FAILED
    segments: list[Segment] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    extractor_version: str = "1.0"
    input_digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "file_id": self.file_id,
            "detected_type": self.detected_type,
            "extraction_method": self.extraction_method,
            "extraction_status": self.extraction_status,
            "segments": [s.to_dict() for s in self.segments],
            "metadata": self.metadata,
            "warnings": self.warnings,
            "extractor_version": self.extractor_version,
            "input_digest": self.input_digest,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ExtractionResult":
        return cls(
            file_id=raw["file_id"],
            detected_type=raw.get("detected_type"),
            extraction_method=raw["extraction_method"],
            extraction_status=raw["extraction_status"],
            segments=[Segment(**s) for s in raw.get("segments", [])],
            metadata=dict(raw.get("metadata", {})),
            warnings=list(raw.get("warnings", [])),
            extractor_version=raw["extractor_version"],
            input_digest=raw["input_digest"],
        )


@dataclass
class DocumentProfile:
    """Validated DocumentProfile JSON plus server-side metadata."""

    file_id: str
    data: dict[str, Any]
    model: str = ""
    prompt_version: str = ""
    schema_version: str = ""
    cache_key: str = ""
    raw_response: str = ""
    request_meta: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now)

    @property
    def basis(self) -> str | None:
        return self.data.get("basis")

    @property
    def needs_review(self) -> bool:
        return bool(self.data.get("needs_review"))

    @property
    def review_reasons(self) -> list[str]:
        return list(self.data.get("review_reasons", []))
