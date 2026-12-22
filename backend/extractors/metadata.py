"""MetadataExtractor: metadata only for archives, executables, media, legacy Office, unknown."""
from __future__ import annotations

from backend.domain.models import ExtractionStatus
from backend.extractors.base import ExtractionOutput

METADATA_VERSION = "metadata@1.0.0"


def metadata_output(status: ExtractionStatus, warnings: list[str] | None = None) -> ExtractionOutput:
    return ExtractionOutput(
        method="metadata",
        status=status,
        segments=[],
        warnings=list(warnings or []),
        extractor_version=METADATA_VERSION,
    )
