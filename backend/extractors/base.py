"""Shared extractor types and text utilities."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from backend.domain.models import ExtractionStatus, Segment


@dataclass
class ExtractionOutput:
    method: str  # markitdown | paddleocr | text | metadata
    status: ExtractionStatus
    segments: list[Segment] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    extractor_version: str = "1.0"
    extra_metadata: dict[str, Any] = field(default_factory=dict)


def text_stats(text: str) -> tuple[int, float]:
    """Return (valid printable non-space chars, garbled ratio)."""
    nonspace = [c for c in text if not c.isspace()]
    total = len(nonspace)
    if total == 0:
        return 0, 0.0
    garbled = sum(1 for c in nonspace if c == "\ufffd" or not c.isprintable())
    return total - garbled, garbled / total


def _chunk_text(text: str, max_chars: int) -> list[str]:
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []
    chunks: list[str] = []
    for start in range(0, len(text), max_chars):
        piece = text[start : start + max_chars].strip()
        if piece:
            chunks.append(piece)
    return chunks


def split_markdown_segments(text: str, *, method: str, max_chars: int = 1500) -> list[Segment]:
    """Split Markdown-ish text into paragraph segments with real paragraph locators."""
    segments: list[Segment] = []
    paragraphs = [p.strip() for p in text.replace("\r\n", "\n").split("\n\n")]
    paragraphs = [p for p in paragraphs if p]
    idx = 0
    for p_idx, para in enumerate(paragraphs, start=1):
        pieces = _chunk_text(para, max_chars)
        for k, piece in enumerate(pieces, start=1):
            idx += 1
            locator = f"markdown paragraph {p_idx}" if len(pieces) == 1 else f"markdown paragraph {p_idx} part {k}"
            segments.append(
                Segment(segment_id=f"s{idx}", text=piece, locator=locator, source_method=method)
            )
    return segments


def split_line_segments(text: str, *, method: str, max_chars: int = 1500) -> list[Segment]:
    """Split plain text into line-range segments."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    segments: list[Segment] = []
    buf: list[str] = []
    start_line = 1
    size = 0
    seg_no = 0

    def flush(end_line: int) -> None:
        nonlocal buf, size, start_line, seg_no
        body = "\n".join(buf).strip("\n")
        if body.strip():
            seg_no += 1
            segments.append(
                Segment(
                    segment_id=f"s{seg_no}",
                    text=body,
                    locator=f"lines {start_line}-{end_line}",
                    source_method=method,
                )
            )
        buf = []
        size = 0

    for i, line in enumerate(lines, start=1):
        if size and size + len(line) + 1 > max_chars:
            flush(i - 1)
            start_line = i
        if not buf:
            start_line = i
        buf.append(line)
        size += len(line) + 1
    flush(len(lines))
    return segments
