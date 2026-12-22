"""TextExtractor: bounded read, encoding detection, no arbitrary binary strings scan."""
from __future__ import annotations

from typing import Any, BinaryIO

from backend.config import AppConfig
from backend.domain.models import ExtractionStatus
from backend.extractors.base import ExtractionOutput, split_line_segments

TEXT_VERSION = "text@1.0.0"
_ENCODINGS = ("utf-8", "gb18030")


def decode_text(data: bytes) -> tuple[str | None, str | None, str | None]:
    """Return (text, encoding, warning). text=None means unreliable decode."""
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig"), "utf-8-sig", None
        except UnicodeDecodeError:
            pass
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16"), "utf-16", None
        except UnicodeDecodeError:
            pass
    for enc in _ENCODINGS:
        try:
            return data.decode(enc), enc, None
        except UnicodeDecodeError:
            continue
    # Last resort: replacement decoding, accepted only if almost clean.
    replaced = data.decode("utf-8", errors="replace")
    bad = replaced.count("\ufffd")
    if replaced and bad / len(replaced) <= 0.05:
        return replaced, "utf-8(replace)", "TEXT_DECODED_WITH_REPLACEMENT"
    return None, None, "TEXT_DECODE_FAILED"


def extract_text(stream: BinaryIO, file_rec: dict[str, Any], cfg: AppConfig) -> ExtractionOutput:
    max_bytes = cfg.extraction.max_text_bytes
    data = stream.read(max_bytes + 1)
    truncated = len(data) > max_bytes
    data = data[:max_bytes]
    if not data:
        return ExtractionOutput(
            method="text", status=ExtractionStatus.METADATA_ONLY, warnings=["EMPTY_FILE"],
            extractor_version=TEXT_VERSION,
        )
    text, enc, warn = decode_text(data)
    warnings: list[str] = []
    if warn:
        warnings.append(warn)
    if text is None:
        return ExtractionOutput(
            method="text", status=ExtractionStatus.METADATA_ONLY, warnings=warnings,
            extractor_version=TEXT_VERSION, extra_metadata={"encoding": None, "truncated": truncated},
        )
    if "\x00" in text[:4096]:
        return ExtractionOutput(
            method="text", status=ExtractionStatus.METADATA_ONLY,
            warnings=["BINARY_LIKE_TEXT"], extractor_version=TEXT_VERSION,
            extra_metadata={"encoding": enc, "truncated": truncated},
        )
    if truncated:
        warnings.append(f"TEXT_TRUNCATED_AT_{max_bytes}_BYTES")
    segments = split_line_segments(text, method="text")
    return ExtractionOutput(
        method="text",
        status=ExtractionStatus.PARTIAL if truncated else ExtractionStatus.SUCCESS,
        segments=segments,
        warnings=warnings,
        extractor_version=TEXT_VERSION,
        extra_metadata={
            "encoding": enc,
            "truncated": truncated,
            "bytes_read": len(data),
            "chars": len(text),
        },
    )
