"""Office extraction through MarkItDown (docx/xlsx/pptx/xls)."""
from __future__ import annotations

import importlib.metadata as imd
from pathlib import Path
from typing import Any, BinaryIO

from backend.config import AppConfig
from backend.domain.models import ExtractionStatus
from backend.extractors.base import ExtractionOutput, split_markdown_segments


def _version() -> str:
    try:
        return f"markitdown@{imd.version('markitdown')}"
    except imd.PackageNotFoundError:  # pragma: no cover
        return "markitdown@unknown"


MARKITDOWN_VERSION = _version()


def _markitdown():
    from markitdown import MarkItDown

    return MarkItDown(enable_plugins=False)


def extract_office(stream: BinaryIO, file_rec: dict[str, Any], cfg: AppConfig) -> ExtractionOutput:
    ext = Path(file_rec["original_name"]).suffix.lower() or None
    stream.seek(0)
    result = _markitdown().convert_stream(stream, file_extension=ext)
    text = result.text_content or ""
    if not text.strip():
        return ExtractionOutput(
            method="markitdown", status=ExtractionStatus.METADATA_ONLY, warnings=["MARKITDOWN_EMPTY_TEXT"],
            extractor_version=MARKITDOWN_VERSION,
        )
    segments = split_markdown_segments(text, method="markitdown")
    return ExtractionOutput(
        method="markitdown",
        status=ExtractionStatus.SUCCESS,
        segments=segments,
        warnings=[],
        extractor_version=MARKITDOWN_VERSION,
        extra_metadata={"chars": len(text)},
    )
