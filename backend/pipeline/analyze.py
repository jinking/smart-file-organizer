"""Analysis pipeline: scan -> extract -> profile, with checkpoints, cancel and resume.

This module never creates, writes, moves or deletes anything inside the source
root or any target directory. Only the application data directory (SQLite) is
written during analysis.
"""
from __future__ import annotations

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.config import AppConfig
from backend.domain.models import DocumentProfile, ExtractionResult, ExtractionStatus, FileStatus, TaskState
from backend.extractors.router import extract_file
from backend.llm.provider import LLMError, build_llm_provider
from backend.ocr_cloud import PaddleOCRCloudClient
from backend.profiling.profiler import profile_file
from backend.scanner.scanner import scan_source
from backend.security import safe_fs

CONSENT_SCOPES = ["remote_ocr", "remote_llm"]
CONSENT_POLICY_VERSION = "consent-v1"


class TaskError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass
class AnalyzeResult:
    task_id: str
    state: str
    counts: dict[str, Any]
    blocked_reason: str | None = None
    scanned_now: bool = False
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "state": self.state,
            "counts": self.counts,
            "blocked_reason": self.blocked_reason,
            "scanned_now": self.scanned_now,
            "warnings": self.warnings,
        }


def compute_config_digest(cfg: AppConfig) -> str:
    body = {
        "llm": {
            "provider": cfg.llm.provider,
            "model": cfg.llm.model,
            "base_url": cfg.llm.base_url,
            "input_token_budget": cfg.llm.input_token_budget,
            "max_output_tokens": cfg.llm.max_output_tokens,
        },
        "extraction": {
            "ocr_provider": cfg.extraction.ocr_provider,
            "ocr_model": cfg.ocr_cloud.model,
            "ocr_page_budget": cfg.extraction.ocr_page_budget,
            "pdf_min_valid_chars": cfg.extraction.pdf_min_valid_chars,
            "pdf_max_garbled_ratio": cfg.extraction.pdf_max_garbled_ratio,
            "pdf_page_min_chars": cfg.extraction.pdf_page_min_chars,
            "max_text_bytes": cfg.extraction.max_text_bytes,
            "max_file_size_bytes": cfg.extraction.max_file_size_bytes,
        },
    }
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_source_root(source: str | Path, cfg: AppConfig) -> str:
    p = Path(source).expanduser()
    if not p.exists():
        raise TaskError("SOURCE_NOT_FOUND", f"source directory does not exist: {p}")
    if p.is_symlink():
        raise TaskError("SOURCE_IS_SYMLINK", f"source root must not be a symlink: {p}")
    if not p.is_dir():
        raise TaskError("SOURCE_NOT_DIRECTORY", f"source root is not a directory: {p}")
    real = Path(safe_fs.canonicalize_root(p))
    data_dir = Path(cfg.data_dir).expanduser().resolve()
    if real == data_dir or data_dir in real.parents:
        raise TaskError("SOURCE_IN_APP_DATA", "source root must not be inside the application data directory")
    if real in data_dir.parents:
        raise TaskError("APP_DATA_INSIDE_SOURCE", "application data directory must not be inside the source root")
    return str(real)


def create_task(
    store: Any,
    cfg: AppConfig,
    source_root: str | Path,
    *,
    goal: str = "",
    consent_remote: bool = False,
) -> dict[str, Any]:
    real = validate_source_root(source_root, cfg)
    task = store.create_task(
        source_root=real,
        goal=goal,
        config_digest=compute_config_digest(cfg),
        consent_remote=False,
    )
    if consent_remote:
        store.grant_consent(task["id"], ",".join(CONSENT_SCOPES), CONSENT_POLICY_VERSION)
        task = store.get_task(task["id"])  # type: ignore[assignment]
    return task  # type: ignore[return-value]


def analyze_task(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    *,
    provider: Any | None = None,
    ocr_client: Any | None = None,
    consent_remote: bool | None = None,
) -> AnalyzeResult:
    task = store.get_task(task_id)
    if task is None:
        raise TaskError("TASK_NOT_FOUND", f"unknown task: {task_id}")

    if task["state"] == TaskState.REVIEW_READY.value:
        return AnalyzeResult(
            task_id=task_id,
            state=task["state"],
            counts=store.task_counts(task_id),
            blocked_reason=None,
        )

    if consent_remote is True and not store.has_consent(task_id, CONSENT_SCOPES):
        store.grant_consent(task_id, ",".join(CONSENT_SCOPES), CONSENT_POLICY_VERSION)

    consent = store.has_consent(task_id, CONSENT_SCOPES)
    store.clear_cancel(task_id)
    store.set_task_state(task_id, TaskState.ANALYZING)
    warnings: list[str] = []
    scanned_now = False

    # ---- 1. scan (checkpointed via scanned_at) ----
    if not task.get("scanned_at"):
        outcome = scan_source(
            task["source_root"],
            task_id,
            exclude_dirs=[cfg.data_dir],
            exclude_dir_names=list(getattr(cfg, "scan_exclude_dir_names", []) or []),
        )
        store.insert_files(outcome.records)
        store.set_scanned(task_id)
        scanned_now = True
        warnings.extend(outcome.warnings)
    if store.cancel_requested(task_id):
        store.set_task_state(task_id, TaskState.PAUSED, "CANCELLED_BY_USER")
        return AnalyzeResult(task_id, TaskState.PAUSED.value, store.task_counts(task_id), "CANCELLED_BY_USER")

    # ---- 2. extraction pass (checkpointed per file status) ----
    if ocr_client is None and consent:
        ocr_client = PaddleOCRCloudClient(cfg)

    to_extract = list(store.list_files(task_id, statuses=[FileStatus.DISCOVERED.value]))
    if consent:
        # Resume after consent was granted: retry files whose OCR was skipped for lack of consent/availability.
        for f in store.list_files(task_id, statuses=[FileStatus.EXTRACTED.value]):
            ex_row = store.get_extraction(f["id"])
            if ex_row and any(w in ("OCR_NOT_CONSENTED", "OCR_UNAVAILABLE") for w in ex_row["warnings"]):
                to_extract.append(f)
        to_extract.sort(key=lambda r: r["relative_path"])

    def _extract_one(f: dict[str, Any]) -> None:
        if store.cancel_requested(task_id):
            return
        try:
            ex = extract_file(
                f,
                cfg=cfg,
                source_root=task["source_root"],
                ocr_client=ocr_client,
                consent_remote=consent,
            )
        except Exception as exc:  # noqa: BLE001 - single file isolation
            ex = ExtractionResult(
                file_id=f["id"],
                detected_type=f.get("detected_type"),
                extraction_method="metadata",
                extraction_status=ExtractionStatus.FAILED.value,
                warnings=[f"EXTRACTOR_ERROR:{type(exc).__name__}:{str(exc)[:160]}"],
                extractor_version="error@1.0.0",
                input_digest=f.get("sha256") or "0" * 64,
            )
        store.save_extraction(ex)
        if ex.extraction_status == ExtractionStatus.FAILED.value:
            reason = ex.warnings[0] if ex.warnings else "EXTRACT_FAILED"
            store.update_file(f["id"], status=FileStatus.ERROR.value, error=f"EXTRACT_FAILED:{reason}")
        else:
            store.update_file(f["id"], status=FileStatus.EXTRACTED.value, error=None)

    extract_workers = max(1, min(int(getattr(cfg.extraction, "max_workers", 4) or 1), 16))
    if to_extract:
        if extract_workers == 1 or len(to_extract) == 1:
            for f in to_extract:
                _extract_one(f)
        else:
            with ThreadPoolExecutor(max_workers=extract_workers, thread_name_prefix="sfo-extract") as pool:
                list(pool.map(_extract_one, to_extract))

    if store.cancel_requested(task_id):
        store.set_task_state(task_id, TaskState.PAUSED, "CANCELLED_BY_USER")
        return AnalyzeResult(task_id, TaskState.PAUSED.value, store.task_counts(task_id), "CANCELLED_BY_USER")

    # ---- 3. profiling pass ----
    if not consent:
        store.set_task_state(task_id, TaskState.PAUSED, "REMOTE_CONSENT_REQUIRED")
        return AnalyzeResult(
            task_id, TaskState.PAUSED.value, store.task_counts(task_id), "REMOTE_CONSENT_REQUIRED",
            scanned_now=scanned_now, warnings=warnings,
        )

    prov = provider if provider is not None else build_llm_provider(cfg)
    if not getattr(prov, "available", True):
        store.set_task_state(task_id, TaskState.PAUSED, "LLM_API_KEY_MISSING")
        return AnalyzeResult(
            task_id, TaskState.PAUSED.value, store.task_counts(task_id), "LLM_API_KEY_MISSING",
            scanned_now=scanned_now, warnings=warnings,
        )

    candidates = []
    for f in store.list_files(task_id):
        if f["status"] == FileStatus.EXTRACTED.value:
            candidates.append(f)
        elif f["status"] == FileStatus.ERROR.value and (f["error"] or "").startswith("MODEL_FAILED"):
            ex_row = store.get_extraction(f["id"])
            if ex_row is not None and ex_row["extraction_status"] != ExtractionStatus.FAILED.value:
                candidates.append(f)

    def _profile_one(f: dict[str, Any]) -> None:
        if store.cancel_requested(task_id):
            return
        ex_row = store.get_extraction(f["id"])
        if ex_row is None:  # pragma: no cover - defensive
            store.update_file(f["id"], status=FileStatus.ERROR.value, error="EXTRACT_FAILED:missing_extraction")
            return
        try:
            outcome = profile_file(
                store=store,
                cfg=cfg,
                task_id=task_id,
                file_rec=f,
                extraction=ex_row,
                provider=prov,
                user_goal=task.get("goal") or "",
            )
        except LLMError as exc:
            store.update_file(
                f["id"], status=FileStatus.ERROR.value, error=f"MODEL_FAILED:{exc.code}:{str(exc)[:200]}"
            )
            return
        except Exception as exc:  # noqa: BLE001 - single file isolation
            store.log_llm_call(
                task_id=task_id, file_id=f["id"], kind="document_profile",
                model=cfg.llm.model, error=f"internal:{type(exc).__name__}:{str(exc)[:160]}",
            )
            store.update_file(
                f["id"], status=FileStatus.ERROR.value,
                error=f"MODEL_FAILED:internal:{type(exc).__name__}:{str(exc)[:160]}",
            )
            return
        store.save_profile(
            DocumentProfile(
                file_id=f["id"],
                data=outcome.profile,
                model=outcome.model,
                prompt_version=outcome.prompt_version,
                schema_version=outcome.schema_version,
                cache_key=outcome.cache_key,
                raw_response=outcome.raw_response,
                request_meta=outcome.request_meta,
            )
        )
        store.update_file(f["id"], status=FileStatus.PROFILED.value, error=None)

    prof_workers = max(1, min(int(getattr(cfg.llm, "max_concurrency", 4) or 1), 16))
    if candidates:
        if prof_workers == 1 or len(candidates) == 1:
            for f in candidates:
                _profile_one(f)
        else:
            with ThreadPoolExecutor(max_workers=prof_workers, thread_name_prefix="sfo-profile") as pool:
                list(pool.map(_profile_one, candidates))

    if store.cancel_requested(task_id):
        store.set_task_state(task_id, TaskState.PAUSED, "CANCELLED_BY_USER")
        return AnalyzeResult(task_id, TaskState.PAUSED.value, store.task_counts(task_id), "CANCELLED_BY_USER")

    files = store.list_files(task_id)
    pending = any(f["status"] == FileStatus.EXTRACTED.value for f in files)
    if pending:
        store.set_task_state(task_id, TaskState.PAUSED, "PENDING_FILES")
        return AnalyzeResult(
            task_id, TaskState.PAUSED.value, store.task_counts(task_id), "PENDING_FILES",
            scanned_now=scanned_now, warnings=warnings,
        )
    store.set_task_state(task_id, TaskState.REVIEW_READY, None)
    return AnalyzeResult(
        task_id, TaskState.REVIEW_READY.value, store.task_counts(task_id), None,
        scanned_now=scanned_now, warnings=warnings,
    )


def task_summary(store: Any, task_id: str) -> dict[str, Any]:
    task = store.get_task(task_id)
    if task is None:
        raise TaskError("TASK_NOT_FOUND", f"unknown task: {task_id}")
    counts = store.task_counts(task_id)
    files = store.list_files(task_id)
    return {
        "task_id": task["id"],
        "source_root": task["source_root"],
        "goal": task["goal"],
        "phase": task["phase"],
        "state": task["state"],
        "revision": task["revision"],
        "consent_remote": bool(task["consent_remote"]),
        "blocked_reason": task.get("blocked_reason"),
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
        "counts": counts,
        "files": [
            {
                "id": f["id"],
                "relative_path": f["relative_path"],
                "kind": f["kind"],
                "status": f["status"],
                "detected_type": f["detected_type"],
                "size": f["size"],
                "sha256": f["sha256"],
                "skip_reason": f["skip_reason"],
                "error": f["error"],
            }
            for f in files
        ],
    }
