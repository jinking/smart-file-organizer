"""Type routing and unified extraction entry point (four extractors only)."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from backend.config import AppConfig
from backend.domain.models import ExtractionResult, ExtractionStatus, Segment
from backend.extractors.base import ExtractionOutput
from backend.extractors.markitdown_ext import MARKITDOWN_VERSION, extract_office
from backend.extractors.metadata import METADATA_VERSION, metadata_output
from backend.extractors.pdf import _ocr_version, extract_pdf
from backend.extractors.text import TEXT_VERSION, extract_text
from backend.ocr_cloud import OCRCloudError
from backend.security import safe_fs

OFFICE_LABELS = {"docx", "xlsx", "pptx", "xls"}
OFFICE_MIMES = {
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.ms-excel",
}
LEGACY_LABELS = {"doc", "ppt"}
LEGACY_MIMES = {"application/msword", "application/vnd.ms-powerpoint"}
IMAGE_LABELS = {"png", "jpeg", "jpg", "gif", "bmp", "webp", "tiff", "tif", "ico", "heic", "avif"}
ARCHIVE_LABELS = {"zip", "rar", "7z", "tar", "gzip", "bzip2", "xz", "zstd", "cab", "dmg", "iso", "ar", "cpio", "lz4"}
ARCHIVE_MIME_PREFIXES = (
    "application/zip",
    "application/x-rar",
    "application/vnd.rar",
    "application/x-7z",
    "application/x-tar",
    "application/gzip",
    "application/x-gzip",
    "application/x-bzip2",
    "application/x-xz",
    "application/zstd",
    "application/x-apple-diskimage",
    "application/x-iso9660-image",
    "application/vnd.ms-cab-compressed",
)
EXEC_LABELS = {"pebin", "elf", "macho", "wasm", "dex", "class", "msi"}
EXEC_MIMES = {
    "application/x-dosexec",
    "application/x-executable",
    "application/x-mach-binary",
    "application/x-pie-executable",
    "application/x-sharedlib",
    "application/x-elf",
    "application/x-msdownload",
    "application/vnd.microsoft.portable-executable",
    "application/x-msi",
    "application/java-archive",
    "application/wasm",
}
MEDIA_LABELS = {"mp3", "mp4", "wav", "flac", "ogg", "avi", "mkv", "mov", "webm", "m4a", "aac", "mpeg", "webp_anim"}
TEXT_LABELS = {
    "txt", "json", "csv", "tsv", "xml", "yaml", "toml", "ini", "markdown", "html", "css",
    "python", "javascript", "typescript", "java", "c", "cpp", "csharp", "go", "rust", "ruby",
    "php", "shell", "powershell", "sql", "perl", "lua", "r", "swift", "kotlin", "scala",
    "vue", "makefile", "dockerfile", "properties", "diff", "latex", "tex", "bat",
}
TEXT_MIMES = {
    "application/json",
    "application/xml",
    "application/javascript",
    "application/x-javascript",
    "application/x-yaml",
    "application/yaml",
    "application/x-sh",
    "application/x-httpd-php",
    "application/sql",
    "application/toml",
}
TEXT_EXTS = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".jsonl", ".xml", ".yaml", ".yml", ".toml",
    ".ini", ".cfg", ".conf", ".log", ".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".c",
    ".h", ".cpp", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".sh", ".bash", ".zsh",
    ".ps1", ".sql", ".html", ".htm", ".css", ".scss", ".vue", ".swift", ".kt", ".r",
    ".m", ".lua", ".pl", ".tex", ".rst",
}
EXT_EXPECTED: dict[str, str] = {
    ".pdf": "pdf",
    ".docx": "office", ".xlsx": "office", ".pptx": "office", ".xls": "office",
    ".doc": "legacy_office", ".ppt": "legacy_office",
    ".png": "image", ".jpg": "image", ".jpeg": "image", ".gif": "image", ".bmp": "image",
    ".webp": "image", ".tif": "image", ".tiff": "image", ".ico": "image", ".heic": "image",
    ".zip": "metadata", ".rar": "metadata", ".7z": "metadata", ".tar": "metadata",
    ".gz": "metadata", ".tgz": "metadata", ".bz2": "metadata", ".xz": "metadata",
    ".zst": "metadata", ".dmg": "metadata", ".iso": "metadata", ".cab": "metadata",
    ".exe": "metadata", ".dll": "metadata", ".so": "metadata", ".dylib": "metadata",
    ".msi": "metadata", ".bin": "metadata", ".jar": "metadata", ".wasm": "metadata",
    ".mp3": "metadata", ".mp4": "metadata", ".mov": "metadata", ".wav": "metadata",
    ".avi": "metadata", ".mkv": "metadata", ".flac": "metadata", ".ogg": "metadata",
    ".webm": "metadata",
    **{e: "text" for e in TEXT_EXTS},
}


def classify_route(file_rec: dict[str, Any]) -> str:
    """Return processing route: pdf | office | legacy_office | image | text | metadata | unknown."""
    label = (file_rec.get("detected_type") or "").lower()
    mime = (file_rec.get("detected_mime") or "").lower()
    ext = Path(file_rec.get("original_name") or "").suffix.lower()

    if mime == "application/pdf" or label == "pdf":
        return "pdf"
    if label in OFFICE_LABELS or mime in OFFICE_MIMES:
        return "office"
    if label in LEGACY_LABELS or mime in LEGACY_MIMES:
        return "legacy_office"
    if (mime.startswith("image/") and mime != "image/svg+xml") or label in IMAGE_LABELS:
        return "image"
    if label in ARCHIVE_LABELS or any(mime.startswith(p) for p in ARCHIVE_MIME_PREFIXES):
        return "metadata"
    if label in EXEC_LABELS or mime in EXEC_MIMES:
        return "metadata"
    if mime.startswith(("audio/", "video/")) or label in MEDIA_LABELS:
        return "metadata"
    if mime.startswith("text/") or mime in TEXT_MIMES or label in TEXT_LABELS:
        return "text"
    # Fallback to trusted extension only when Magika gave no usable signal.
    if label in ("", "unknown", "empty") and ext in EXT_EXPECTED:
        return EXT_EXPECTED[ext]
    return "unknown"


def build_base_metadata(file_rec: dict[str, Any]) -> dict[str, Any]:
    return {
        "original_name": file_rec["original_name"],
        "relative_path": file_rec["relative_path"],
        "detected_type": file_rec.get("detected_type"),
        "detected_mime": file_rec.get("detected_mime"),
        "size": file_rec.get("size", 0),
        "mtime_ns": file_rec.get("mtime_ns", 0),
        "sha256": file_rec.get("sha256"),
    }


def _extract_image(
    stream: Any,
    file_rec: dict[str, Any],
    cfg: AppConfig,
    ocr_client: Any | None,
    consent_remote: bool,
) -> ExtractionOutput:
    if not consent_remote:
        return metadata_output(ExtractionStatus.METADATA_ONLY, ["OCR_NOT_CONSENTED"])
    if ocr_client is None or not getattr(ocr_client, "available", True):
        return metadata_output(ExtractionStatus.METADATA_ONLY, ["OCR_UNAVAILABLE"])
    try:
        res = ocr_client.recognize_fileobj(stream, file_rec["original_name"])
    except OCRCloudError as exc:
        return metadata_output(ExtractionStatus.METADATA_ONLY, [f"OCR_FAILED:{exc.code}"])
    except Exception as exc:  # noqa: BLE001 - single file isolation
        return metadata_output(ExtractionStatus.METADATA_ONLY, [f"OCR_FAILED:{type(exc).__name__}"])
    pages = [p.strip() for p in res.pages]
    if not any(pages):
        return metadata_output(ExtractionStatus.METADATA_ONLY, ["OCR_EMPTY"])
    segments: list[Segment] = []
    empty_pages: list[int] = []
    idx = 0
    for page_no, page_text in enumerate(pages, start=1):
        if not page_text:
            empty_pages.append(page_no)
            continue
        idx += 1
        segments.append(
            Segment(segment_id=f"s{idx}", text=page_text, locator=f"page {page_no}", source_method="paddleocr")
        )
    warnings = [f"OCR_PAGE_EMPTY:{empty_pages}"] if empty_pages else []
    return ExtractionOutput(
        method="paddleocr",
        status=ExtractionStatus.PARTIAL if empty_pages else ExtractionStatus.SUCCESS,
        segments=segments,
        warnings=warnings,
        extractor_version=_ocr_version(cfg),
        extra_metadata={
            "ocr_raw_pages": len(pages),
            "ocr_model": res.model,
            "ocr_elapsed_s": res.elapsed_s,
        },
    )


def extract_file(
    file_rec: dict[str, Any],
    *,
    cfg: AppConfig,
    source_root: str,
    ocr_client: Any | None = None,
    consent_remote: bool = False,
) -> ExtractionResult:
    """Run the routed extractor for one file. Never raises for per-file failures."""
    route = classify_route(file_rec)
    ext = Path(file_rec.get("original_name") or "").suffix.lower()
    warnings: list[str] = []
    expected = EXT_EXPECTED.get(ext)
    if expected and expected != route and route != "unknown":
        warnings.append(f"EXTENSION_MISMATCH:{ext}->{file_rec.get('detected_type') or route}")

    try:
        fd, _st = safe_fs.open_file_beneath(source_root, file_rec["relative_path"])
    except Exception as exc:  # noqa: BLE001
        output = ExtractionOutput(
            method="metadata",
            status=ExtractionStatus.FAILED,
            warnings=[f"SAFE_OPEN_FAILED:{type(exc).__name__}"],
            extractor_version="error@1.0.0",
        )
    else:
        with os.fdopen(fd, "rb") as stream:
            try:
                if file_rec.get("size", 0) > cfg.extraction.max_file_size_bytes:
                    output = metadata_output(ExtractionStatus.METADATA_ONLY, ["FILE_TOO_LARGE"])
                elif route == "pdf":
                    output = extract_pdf(stream, file_rec, cfg, ocr_client=ocr_client, consent_remote=consent_remote)
                elif route == "office":
                    output = extract_office(stream, file_rec, cfg)
                elif route == "text":
                    output = extract_text(stream, file_rec, cfg)
                elif route == "image":
                    output = _extract_image(stream, file_rec, cfg, ocr_client, consent_remote)
                elif route == "legacy_office":
                    output = metadata_output(ExtractionStatus.METADATA_ONLY, ["LEGACY_OFFICE_NO_CONVERTER"])
                elif route == "metadata":
                    output = metadata_output(ExtractionStatus.METADATA_ONLY, ["METADATA_ONLY_ROUTE"])
                else:
                    output = metadata_output(ExtractionStatus.UNKNOWN, ["UNKNOWN_TYPE"])
            except Exception as exc:  # noqa: BLE001 - single file isolation
                method = {"office": "markitdown", "pdf": "markitdown", "text": "text"}.get(route, "metadata")
                version = {
                    "office": MARKITDOWN_VERSION,
                    "pdf": MARKITDOWN_VERSION,
                    "text": TEXT_VERSION,
                }.get(route, METADATA_VERSION)
                output = ExtractionOutput(
                    method=method,
                    status=ExtractionStatus.FAILED,
                    warnings=[f"EXTRACTOR_ERROR:{type(exc).__name__}:{str(exc)[:160]}"],
                    extractor_version=version,
                )

    metadata = build_base_metadata(file_rec)
    metadata.update(output.extra_metadata)
    metadata["route"] = route
    return ExtractionResult(
        file_id=file_rec["id"],
        detected_type=file_rec.get("detected_type"),
        extraction_method=output.method,
        extraction_status=output.status.value,
        segments=output.segments,
        metadata=metadata,
        warnings=[*warnings, *output.warnings],
        extractor_version=output.extractor_version,
        input_digest=file_rec.get("sha256") or "0" * 64,
    )
