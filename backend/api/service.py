"""View helpers that shape persisted state for the local API (no writes except via core services)."""
from __future__ import annotations

import csv
import io
from typing import Any

from backend.naming.naming import compute_task_names
from backend.naming.policy import ALLOWED_FIELDS, default_policy_dict
from backend.planning.plan import plan_preview, summarize_plan
from backend.api.errors import ApiError

SEGMENT_PREVIEW_CHARS = 1200
SEGMENT_PREVIEW_MAX = 12


def require_task(store: Any, task_id: str) -> dict[str, Any]:
    task = store.get_task(task_id)
    if task is None:
        raise ApiError(404, "TASK_NOT_FOUND", f"unknown task: {task_id}")
    return task


def require_revision(task: dict[str, Any], revision: Any) -> None:
    if int(task["revision"]) != int(revision):
        raise ApiError(
            409,
            "REVISION_CONFLICT",
            f"revision {revision} does not match current task revision {task['revision']}",
            {"current_revision": int(task["revision"])},
        )


def decision_view(d: dict[str, Any] | None) -> dict[str, Any] | None:
    if d is None:
        return None
    sf = d.get("server_fields") or {}
    return {
        "taxonomy_id": d.get("taxonomy_id"),
        "taxonomy_version": d.get("taxonomy_version"),
        "category_id": d.get("category_id"),
        "review_state": d.get("review_state"),
        "needs_review": bool(d.get("needs_review")),
        "review_reasons": d.get("review_reasons") or [],
        "candidates": d.get("candidates") or [],
        "evidence_refs": d.get("evidence_refs") or [],
        "rationale": d.get("rationale"),
        "source": d.get("source"),
        "model": d.get("model"),
        "prompt_version": d.get("prompt_version"),
        "name_override": sf.get("name_override"),
        "confirmed_by": sf.get("confirmed_by"),
        "user_skipped": bool(sf.get("user_skipped")),
        "user_override": sf.get("user_override"),
        "server_fields": sf,
    }


def _profile_summary(prof: dict[str, Any] | None) -> dict[str, Any] | None:
    if prof is None:
        return None
    p = prof.get("profile") or {}
    return {
        "document_type": p.get("document_type"),
        "title": p.get("title"),
        "summary": p.get("summary"),
        "domain": p.get("domain"),
        "business_purpose": p.get("business_purpose"),
        "basis": prof.get("basis") or p.get("basis"),
        "needs_review": bool(prof.get("needs_review")),
        "review_reasons": prof.get("review_reasons") or [],
        "model": prof.get("model"),
        "prompt_version": prof.get("prompt_version"),
    }


def _active_taxonomy(store: Any, task_id: str) -> dict[str, Any] | None:
    confirmed = store.confirmed_taxonomy(task_id)
    if confirmed is not None:
        return confirmed
    return store.latest_taxonomy(task_id)


def task_file_rows(store: Any, cfg: Any, task_id: str) -> list[dict[str, Any]]:
    """All scanned files joined with profile summary, decision and naming preview."""
    files = store.list_files(task_id)
    tax = _active_taxonomy(store, task_id)
    decisions: dict[str, dict[str, Any]] = {}
    names: dict[str, dict[str, Any]] = {}
    cat_paths: dict[str, str] = {}
    if tax is not None:
        decisions = {d["file_id"]: d for d in store.list_decisions(task_id, tax["id"])}
        if decisions:
            from backend.naming.naming import category_paths

            cat_paths = category_paths(tax["taxonomy"])
            policy = store.latest_naming_policy(task_id) or default_policy_dict(cfg)
            profiles = {f["id"]: store.get_profile(f["id"]) for f in files}
            names = compute_task_names(
                files=files,
                profiles=profiles,
                decisions=list(decisions.values()),
                taxonomy=tax["taxonomy"],
                policy=policy,
            )
    rows: list[dict[str, Any]] = []
    for f in files:
        d = decisions.get(f["id"])
        prof = store.get_profile(f["id"])
        n = names.get(f["id"])
        folder = (n or {}).get("folder") or (cat_paths.get(d.get("category_id") or "") if d else None)
        target_rel = f"{folder}/{n['name']}" if (n and folder) else (n["name"] if n else None)
        rows.append(
            {
                "file_id": f["id"],
                "relative_path": f["relative_path"],
                "original_name": f["original_name"],
                "kind": f["kind"],
                "file_status": f["status"],
                "detected_type": f.get("detected_type"),
                "size": int(f.get("size") or 0),
                "sha256": f.get("sha256"),
                "skip_reason": f.get("skip_reason"),
                "error": f.get("error"),
                "profile": _profile_summary(prof),
                "decision": decision_view(d),
                "name": (
                    {
                        "name": n["name"],
                        "folder": n["folder"],
                        "target_rel": target_rel,
                        "template": n.get("template"),
                        "fields_used": n.get("fields_used") or [],
                        "fallback": bool(n.get("fallback")),
                        "override": bool(n.get("override")),
                        "collision": bool(n.get("collision")),
                        "renamed": bool(n.get("renamed")),
                        "conflict": bool(n.get("conflict")),
                        "conflict_reason": n.get("conflict_reason"),
                    }
                    if n
                    else None
                ),
            }
        )
    return rows


def filter_rows(
    rows: list[dict[str, Any]],
    *,
    filter_name: str = "all",
    q: str = "",
    sort: str = "path",
) -> list[dict[str, Any]]:
    def state(r: dict[str, Any]) -> str:
        d = r.get("decision")
        return d["review_state"] if d else "NONE"

    out = rows
    f = (filter_name or "all").lower()
    if f == "needs_review":
        out = [r for r in out if state(r) == "NEEDS_REVIEW"]
    elif f == "proposed":
        out = [r for r in out if state(r) == "PROPOSED"]
    elif f == "confirmed":
        out = [r for r in out if state(r) == "USER_CONFIRMED"]
    elif f == "skipped":
        out = [r for r in out if state(r) == "SKIPPED"]
    elif f == "error":
        out = [r for r in out if r["file_status"] == "ERROR"]
    elif f == "unclassified":
        out = [r for r in out if r.get("decision") is None]
    needle = (q or "").strip().lower()
    if needle:
        out = [
            r
            for r in out
            if needle in (r["relative_path"] or "").lower()
            or needle in (r["original_name"] or "").lower()
            or needle in ((r.get("profile") or {}).get("title") or "").lower()
        ]
    if sort == "name":
        out = sorted(out, key=lambda r: ((r.get("name") or {}).get("name") or r["original_name"] or "").lower())
    elif sort == "status":
        out = sorted(out, key=lambda r: (state(r), r["relative_path"]))
    elif sort == "size":
        out = sorted(out, key=lambda r: (-int(r["size"]), r["relative_path"]))
    else:
        out = sorted(out, key=lambda r: r["relative_path"])
    return out


def decision_counts(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_state: dict[str, int] = {}
    for r in rows:
        st = (r.get("decision") or {}).get("review_state") or "NONE"
        by_state[st] = by_state.get(st, 0) + 1
    return {
        "total": len(rows),
        "by_state": by_state,
        "proposed": by_state.get("PROPOSED", 0),
        "needs_review": by_state.get("NEEDS_REVIEW", 0),
        "confirmed": by_state.get("USER_CONFIRMED", 0),
        "skipped": by_state.get("SKIPPED", 0),
        "unclassified": by_state.get("NONE", 0),
    }


def taxonomy_view(store: Any, task_id: str, rows: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    latest = store.latest_taxonomy(task_id)
    confirmed = store.confirmed_taxonomy(task_id)
    if rows is None:
        rows = []
    by_cat: dict[str, int] = {}
    for r in rows:
        cid = (r.get("decision") or {}).get("category_id")
        if cid:
            by_cat[cid] = by_cat.get(cid, 0) + 1
    def slim(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "taxonomy_id": row["id"],
            "task_id": row["task_id"],
            "version": row["version"],
            "status": row["status"],
            "taxonomy": row["taxonomy"],
            "validation": row.get("validation") or {},
            "model": row.get("model"),
            "prompt_version": row.get("prompt_version"),
            "created_at": row.get("created_at"),
        }

    return {
        "latest": slim(latest),
        "confirmed": slim(confirmed),
        "confirmed_version": confirmed["version"] if confirmed else None,
        "latest_version": latest["version"] if latest else None,
        "latest_is_confirmed": bool(
            latest is not None and confirmed is not None and latest["version"] == confirmed["version"]
        ),
        "category_counts": by_cat,
    }


def task_detail(ctx: Any, task_id: str) -> dict[str, Any]:
    store = ctx.store
    task = require_task(store, task_id)
    counts = store.task_counts(task_id)
    rows = task_file_rows(store, ctx.cfg, task_id)
    dec_counts = decision_counts(rows)
    latest_plan = store.latest_plan(task_id)
    latest_exec = store.latest_execution(task_id)
    tax = taxonomy_view(store, task_id, rows)
    review_complete = bool(
        tax["confirmed"] is not None
        and rows
        and all((r.get("decision") or {}).get("review_state") in ("USER_CONFIRMED", "SKIPPED") for r in rows)
    )
    plan_view = None
    if latest_plan is not None:
        p = latest_plan["plan"]
        preview = summarize_plan(p)
        plan_view = {
            "plan_id": latest_plan["id"],
            "revision": int(p["revision"]),
            "digest": p["digest"],
            "validation_status": p["validation_status"],
            "target_root": p["target_root"],
            "created_at": latest_plan.get("created_at"),
            "copy_count": preview["copy_count"],
            "skip_count": preview["skip_count"],
            "outcome": preview["outcome"],
            "stale": bool(int(task["revision"]) != int(p["revision"])),
        }
    exec_view = None
    if latest_exec is not None:
        exec_view = {
            "execution_id": latest_exec["id"],
            "plan_id": latest_exec["plan_id"],
            "state": latest_exec["state"],
            "outcome": latest_exec.get("outcome"),
            "error": latest_exec.get("error"),
            "recovery_required": bool(latest_exec.get("recovery_required")),
            "created_at": latest_exec.get("created_at"),
            "finished_at": latest_exec.get("finished_at"),
        }
    active = ctx.jobs.active_for(task_id=task_id)
    from backend.planning.plan import default_target_root

    return {
        "task_id": task["id"],
        "source_root": task["source_root"],
        "goal": task["goal"],
        "phase": task["phase"],
        "state": task["state"],
        "revision": int(task["revision"]),
        "consent_remote": bool(task["consent_remote"]),
        "blocked_reason": task.get("blocked_reason"),
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
        "target_root_suggested": default_target_root(task["source_root"]),
        "counts": counts,
        "decisions": dec_counts,
        "taxonomy": tax,
        "review_complete": review_complete,
        "plan": plan_view,
        "execution": exec_view,
        "active_job": active.to_dict() if active else None,
    }


def file_detail(ctx: Any, task_id: str, file_id: str) -> dict[str, Any]:
    store = ctx.store
    require_task(store, task_id)
    f = store.get_file(file_id)
    if f is None or f["task_id"] != task_id:
        raise ApiError(404, "FILE_NOT_FOUND", f"unknown file: {file_id}")
    ex = store.get_extraction(file_id)
    prof = store.get_profile(file_id)
    rows = task_file_rows(store, ctx.cfg, task_id)
    row = next((r for r in rows if r["file_id"] == file_id), None)
    segments = []
    total_segments = 0
    if ex is not None:
        segs = ex.get("segments") or []
        total_segments = len(segs)
        for s in segs[:SEGMENT_PREVIEW_MAX]:
            text = str(s.get("text") or "")
            segments.append(
                {
                    "segment_id": s.get("segment_id"),
                    "locator": s.get("locator"),
                    "source_method": s.get("source_method"),
                    "text": text[:SEGMENT_PREVIEW_CHARS],
                    "truncated": len(text) > SEGMENT_PREVIEW_CHARS,
                }
            )
    reviews = [
        r for r in store.list_reviews(task_id) if r.get("subject_id") == file_id
    ][-30:]
    return {
        "file": {
            "file_id": f["id"],
            "relative_path": f["relative_path"],
            "original_name": f["original_name"],
            "kind": f["kind"],
            "status": f["status"],
            "detected_type": f.get("detected_type"),
            "size": int(f.get("size") or 0),
            "mtime_ns": f.get("mtime_ns"),
            "sha256": f.get("sha256"),
            "skip_reason": f.get("skip_reason"),
            "error": f.get("error"),
        },
        "extraction": (
            {
                "method": ex.get("extraction_method"),
                "status": ex.get("extraction_status"),
                "warnings": ex.get("warnings") or [],
                "segments_total": total_segments,
                "segments": segments,
                "truncated": total_segments > SEGMENT_PREVIEW_MAX,
            }
            if ex is not None
            else None
        ),
        "profile": prof,
        "decision": (row or {}).get("decision"),
        "name": (row or {}).get("name"),
        "reviews": reviews,
    }


def meta_view(ctx: Any) -> dict[str, Any]:
    cfg = ctx.cfg
    from backend.config import load_credential
    from backend.classification.review import MAX_BATCH

    key_present = bool(load_credential(cfg.llm.api_key_env, cfg.credentials_path))
    return {
        "provider": {
            "provider": cfg.llm.provider,
            "model": cfg.llm.model,
            "base_url": cfg.llm.base_url,
            "api_key_configured": key_present,
        },
        "data_scope": {
            "remote_llm": ["文件名", "相对路径", "抽样文本片段", "解析元数据"],
            "remote_ocr": ["扫描 PDF 代表页图像", "图片文件"],
            "policy_version": "consent-v1",
            "embedding_enabled": bool(cfg.embedding.enabled),
        },
        "limits": {
            "input_token_budget": cfg.llm.input_token_budget,
            "max_batch": MAX_BATCH,
            "ocr_page_budget": cfg.extraction.ocr_page_budget,
            "max_taxonomy_depth": cfg.classification.max_taxonomy_depth,
            "max_taxonomy_categories": cfg.classification.max_taxonomy_categories,
        },
        "naming": {
            "fields": list(ALLOWED_FIELDS),
            "default_policy": default_policy_dict(cfg),
            "separators": ["_", "-", " "],
        },
        "data_dir": str(cfg.data_dir),
        "started_at": ctx.started_at,
    }


def execution_view(ctx: Any, execution_id: str) -> dict[str, Any]:
    from backend.execution.errors import ExecutionError
    from backend.execution.executor import execution_report

    store = ctx.store
    try:
        report = execution_report(store, execution_id)
    except ExecutionError as exc:
        raise ApiError(404 if exc.code.endswith("_NOT_FOUND") else 422, exc.code, exc.message) from exc
    job = ctx.jobs.latest_for_target(execution_id, kind="execute")
    active_job = ctx.jobs.active_for(target_id=execution_id)
    running = bool(active_job is not None and active_job.kind == "execute")
    state = report["state"]
    report["job"] = job.to_dict() if job else None
    report["running"] = running
    report["can_cancel"] = bool(state in ("QUEUED", "EXECUTING") and running)
    report["can_reconcile"] = bool(state in ("QUEUED", "EXECUTING") and not running)
    report["can_remaining_plan"] = bool(state in ("COMPLETED", "PARTIAL", "FAILED", "CANCELLED") and not running)
    report["can_cleanup"] = bool(state in ("COMPLETED", "PARTIAL", "FAILED", "CANCELLED") and not running)
    return report


def report_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(
        [
            "seq", "file_id", "operation", "source_rel", "target_rel", "skip_reason", "state",
            "error", "expected_sha256", "actual_sha256", "size", "bytes_written",
            "published_at", "verified_at",
        ]
    )
    for it in report.get("items", []):
        writer.writerow(
            [
                it.get("seq"), it.get("file_id"), it.get("operation"), it.get("source_rel"),
                it.get("target_rel") or "", it.get("skip_reason") or "", it.get("state"),
                it.get("error") or "", it.get("expected_sha256") or "", it.get("actual_sha256") or "",
                it.get("size") or 0, it.get("bytes_written") or 0,
                it.get("published_at") or "", it.get("verified_at") or "",
            ]
        )
    return buf.getvalue()
