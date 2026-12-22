"""PDF extraction: MarkItDown text with simple sufficiency gate and PaddleOCR fallback."""
from __future__ import annotations

from typing import Any, BinaryIO

from backend.config import AppConfig
from backend.domain.models import ExtractionStatus, Segment
from backend.extractors.base import ExtractionOutput, split_markdown_segments, text_stats
from backend.extractors.markitdown_ext import MARKITDOWN_VERSION, _markitdown
from backend.ocr_cloud import OCRCloudError

OCR_METHOD = "paddleocr"


def _ocr_version(cfg: AppConfig) -> str:
    return f"paddleocr_cloud@{cfg.ocr_cloud.model}"


def pdf_page_char_counts(stream: BinaryIO) -> list[int] | None:
    """Per-page non-space char counts via pdfminer (already a MarkItDown dependency)."""
    try:
        stream.seek(0)
        from pdfminer.high_level import extract_pages
        from pdfminer.layout import LTTextContainer

        counts: list[int] = []
        for layout in extract_pages(stream):
            txt = "".join(el.get_text() for el in layout if isinstance(el, LTTextContainer))
            counts.append(len("".join(txt.split())))
        return counts
    except Exception:
        return None
    finally:
        try:
            stream.seek(0)
        except Exception:  # pragma: no cover
            pass


def _ocr_pages_selection(total: int, budget: int) -> tuple[list[int], bool]:
    """Return 1-based selected page numbers (first budget-1 + last) and truncated flag."""
    if total <= 0:
        return [], False
    if budget <= 0:
        budget = 1
    if total <= budget:
        return list(range(1, total + 1)), False
    if budget == 1:
        return [total], True
    return [*range(1, budget), total], True


def _fallback(
    *,
    text: str,
    warnings: list[str],
    page_count: int | None,
    extra: dict[str, Any],
) -> ExtractionOutput:
    if text.strip():
        return ExtractionOutput(
            method="markitdown",
            status=ExtractionStatus.PARTIAL,
            segments=split_markdown_segments(text, method="markitdown"),
            warnings=warnings,
            extractor_version=MARKITDOWN_VERSION,
            extra_metadata={**extra, "page_count": page_count, "needs_ocr": True},
        )
    return ExtractionOutput(
        method="metadata",
        status=ExtractionStatus.METADATA_ONLY,
        segments=[],
        warnings=warnings,
        extractor_version="metadata@1.0.0",
        extra_metadata={**extra, "page_count": page_count, "needs_ocr": True},
    )


def extract_pdf(
    stream: BinaryIO,
    file_rec: dict[str, Any],
    cfg: AppConfig,
    *,
    ocr_client: Any | None = None,
    consent_remote: bool = False,
) -> ExtractionOutput:
    ex_cfg = cfg.extraction
    warnings: list[str] = []
    md_error: str | None = None
    text = ""
    try:
        stream.seek(0)
        text = _markitdown().convert_stream(stream, file_extension=".pdf").text_content or ""
    except Exception as exc:  # noqa: BLE001 - single file isolation
        md_error = f"MARKITDOWN_FAILED:{type(exc).__name__}"
    page_counts = pdf_page_char_counts(stream)
    page_count = len(page_counts) if page_counts is not None else None
    valid, garbled = text_stats(text)
    page_min = ex_cfg.pdf_page_min_chars

    empty_pages: list[int] = []
    text_pages = 0
    if page_counts is not None:
        empty_pages = [i + 1 for i, c in enumerate(page_counts) if c < page_min]
        text_pages = page_count - len(empty_pages) if page_count is not None else 0
        if page_count == 1:
            text_sufficient = valid > 0 and garbled <= ex_cfg.pdf_max_garbled_ratio
        else:
            text_sufficient = (
                valid >= ex_cfg.pdf_min_valid_chars
                and garbled <= ex_cfg.pdf_max_garbled_ratio
                and not empty_pages
            )
    else:
        text_sufficient = (
            valid >= ex_cfg.pdf_min_valid_chars and garbled <= ex_cfg.pdf_max_garbled_ratio
        )

    mixed = bool(empty_pages) and text_pages > 0
    needs_ocr = (not text_sufficient) or bool(empty_pages)

    base_extra: dict[str, Any] = {
        "page_count": page_count,
        "pdf_text_chars": valid,
        "pdf_garbled_ratio": round(garbled, 4),
        "pdf_empty_pages": empty_pages,
    }
    if md_error:
        warnings.append(md_error)

    if not needs_ocr:
        if valid < ex_cfg.pdf_min_valid_chars:
            warnings.append("PDF_SHORT_TEXT")
        return ExtractionOutput(
            method="markitdown",
            status=ExtractionStatus.SUCCESS,
            segments=split_markdown_segments(text, method="markitdown"),
            warnings=warnings,
            extractor_version=MARKITDOWN_VERSION,
            extra_metadata=base_extra,
        )

    # ---- OCR fallback path ----
    if not consent_remote:
        return _fallback(
            text=text,
            warnings=warnings + ["OCR_NOT_CONSENTED"],
            page_count=page_count,
            extra={**base_extra, "ocr_required": True},
        )
    available = ocr_client is not None and getattr(ocr_client, "available", True)
    if not available:
        return _fallback(
            text=text,
            warnings=warnings + ["OCR_UNAVAILABLE"],
            page_count=page_count,
            extra={**base_extra, "ocr_required": True},
        )
    try:
        stream.seek(0)
        res = ocr_client.recognize_fileobj(stream, file_rec["original_name"])
    except OCRCloudError as exc:
        return _fallback(
            text=text,
            warnings=warnings + [f"OCR_FAILED:{exc.code}"],
            page_count=page_count,
            extra={**base_extra, "ocr_required": True, "ocr_error": str(exc)[:200]},
        )
    except Exception as exc:  # noqa: BLE001 - single file isolation
        return _fallback(
            text=text,
            warnings=warnings + [f"OCR_FAILED:{type(exc).__name__}"],
            page_count=page_count,
            extra={**base_extra, "ocr_required": True},
        )

    pages = [p.strip() for p in res.pages]
    if not any(pages):
        return _fallback(
            text=text,
            warnings=warnings + ["OCR_EMPTY"],
            page_count=page_count,
            extra={**base_extra, "ocr_required": True, "ocr_model": res.model},
        )

    budget = ex_cfg.ocr_page_budget
    selected, truncated = _ocr_pages_selection(len(pages), budget)
    segments: list[Segment] = []
    idx = 0
    for page_no in selected:
        page_text = pages[page_no - 1] if page_no - 1 < len(pages) else ""
        if not page_text:
            continue
        idx += 1
        segments.append(
            Segment(segment_id=f"s{idx}", text=page_text, locator=f"page {page_no}", source_method=OCR_METHOD)
        )
    if not segments:
        return _fallback(
            text=text,
            warnings=warnings + ["OCR_EMPTY"],
            page_count=page_count,
            extra={**base_extra, "ocr_required": True, "ocr_model": res.model},
        )

    ocr_warnings = list(warnings)
    status = ExtractionStatus.SUCCESS
    if mixed:
        ocr_warnings.append("MIXED_PDF_OCR_COVERAGE")
        status = ExtractionStatus.PARTIAL
    if truncated:
        unprocessed = [p for p in range(1, len(pages) + 1) if p not in selected]
        ocr_warnings.append(
            f"OCR_PAGE_BUDGET_EXCEEDED:processed={selected},unprocessed={unprocessed[0]}-{unprocessed[-1]}"
        )
        status = ExtractionStatus.PARTIAL
    if page_count is not None and page_count != len(pages):
        ocr_warnings.append(f"OCR_PAGE_COUNT_MISMATCH:expected={page_count},got={len(pages)}")
        status = ExtractionStatus.PARTIAL

    return ExtractionOutput(
        method=OCR_METHOD,
        status=status,
        segments=segments,
        warnings=ocr_warnings,
        extractor_version=_ocr_version(cfg),
        extra_metadata={
            **base_extra,
            "ocr_required": True,
            "ocr_raw_pages": len(pages),
            "ocr_pages_processed": selected,
            "ocr_truncated": truncated,
            "ocr_model": res.model,
            "ocr_elapsed_s": res.elapsed_s,
            "mixed_pdf": mixed,
        },
    )
