"""View helpers that shape persisted state for the local API (no writes except via core services)."""
from __future__ import annotations

import csv
import io
from typing import Any

from backend.classification.relations import ensure_task_relations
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
        "file_format": p.get("file_format"),
        "document_type": p.get("document_type"),
        "business_category": p.get("business_category"),
        "content_parsed": p.get("content_parsed"),
        "extraction_status": p.get("extraction_status"),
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


KEY_EVIDENCE_FIELDS = (
    "file_format",
    "document_type",
    "business_category",
    "title",
    "domain",
    "dates.signed_date",
    "dates.issue_date",
    "identifiers.contract_number",
    "identifiers.document_number",
    "version",
    "entities.models",
    "entities.organizations",
    "entities.projects",
)
_SOURCE_LABELS = {
    "TEXT_SEGMENT": "正文提取",
    "OCR": "OCR",
    "FILENAME_INFERENCE": "文件名推断",
    "METADATA": "文件元数据",
    "USER_CONFIRMATION": "用户确认",
}


def _value_at(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


_CONTAINER_EVIDENCE_FIELDS = {"dates", "identifiers", "entities"}


def _field_source_matches(ev_field: str, path: str) -> bool:
    """A source proves ``path`` only when it names the exact field (or a leaf alias).

    Container-level evidence (``dates`` / ``identifiers`` / ``entities``) is
    intentionally NOT accepted as proof for a concrete leaf value.  The
    profile validator already rejects it for new profiles; this keeps the
    display of already-stored (legacy) profiles consistent instead of calling
    an unproven value "sufficient".
    """
    if ev_field == path:
        return True
    if ev_field in _CONTAINER_EVIDENCE_FIELDS:
        return False
    return path.startswith(ev_field + ".") or ("." in path and ev_field == path.rsplit(".", 1)[0])


def evidence_summary(prof_row: dict[str, Any] | None, decision: dict[str, Any] | None = None) -> dict[str, Any]:
    """Field-level evidence sufficiency (no score / confidence, only sources)."""
    prof = (prof_row or {}).get("profile") or {}
    field_sources = prof.get("field_sources") or {}
    ev_list = [e for e in (prof.get("evidence") or []) if isinstance(e, dict)]
    confirmations = {k: v for k, v in ((decision or {}).get("server_fields") or {}).get("field_confirmations", {}).items() if isinstance(v, dict)}
    fields: list[dict[str, Any]] = []
    missing: list[str] = []
    any_content = False
    any_user = False
    for path in KEY_EVIDENCE_FIELDS:
        val = _value_at(prof, path)
        if val in (None, "", []):
            continue
        srcs: list[dict[str, Any]] = []
        for item in field_sources.get(path) or []:
            if isinstance(item, dict):
                srcs.append({"source": item.get("source"), "source_label": _SOURCE_LABELS.get(str(item.get("source") or ""), str(item.get("source") or "")), "quote": item.get("quote"), "locator": item.get("locator"), "file_id": item.get("file_id")})
        if not srcs:
            for ev in ev_list:
                ef = str(ev.get("field") or "")
                if _field_source_matches(ef, path):
                    srcs.append({"source": ev.get("source"), "source_label": _SOURCE_LABELS.get(str(ev.get("source") or ""), str(ev.get("source") or "")), "quote": ev.get("quote"), "locator": ev.get("locator"), "file_id": ev.get("file_id")})
        if path == "business_category" and "business_category" in confirmations:
            c = confirmations["business_category"]
            srcs.append({"source": "USER_CONFIRMATION", "source_label": _SOURCE_LABELS["USER_CONFIRMATION"], "quote": str(c.get("category_id") or ""), "locator": "review.user_override", "file_id": c.get("file_id")})
        for s in srcs:
            if s["source"] in ("TEXT_SEGMENT", "OCR"):
                any_content = True
            if s["source"] == "USER_CONFIRMATION":
                any_user = True
        sufficient = bool(srcs)
        if not sufficient:
            missing.append(path)
        fields.append({"field": path, "value": val, "sources": srcs, "sufficient": sufficient})
    if "document_name" in confirmations:
        c = confirmations["document_name"]
        fields.append({"field": "document_name", "value": c.get("value"), "sources": [{"source": "USER_CONFIRMATION", "source_label": _SOURCE_LABELS["USER_CONFIRMATION"], "quote": c.get("value"), "locator": "review.name_override", "file_id": c.get("file_id")}], "sufficient": True})
        any_user = True
    content_parsed = bool(prof.get("content_parsed")) if prof else False
    if prof_row is None:
        status = "missing"
    elif not content_parsed:
        status = "metadata_only"
    elif missing:
        status = "insufficient"
    elif any_user and not any_content:
        status = "user_confirmed"
    else:
        status = "sufficient"
    labels = {
        "missing": "无画像",
        "metadata_only": "仅元数据/文件名推断（未解析正文）",
        "insufficient": "部分关键字段缺少证据",
        "user_confirmed": "用户已确认",
        "sufficient": "正文/OCR 证据充分",
    }
    return {"status": status, "label": labels[status], "content_parsed": content_parsed, "basis": prof.get("basis"), "fields": fields, "missing_fields": missing}


def _ensure_relations(store: Any, task_id: str) -> list[dict[str, Any]]:
    """Read-side relations accessor; recomputes only when invalidated (see relations.ensure_task_relations)."""
    return ensure_task_relations(store, task_id)


def relations_view(store: Any, task_id: str, file_id: str | None = None) -> list[dict[str, Any]]:
    rels = _ensure_relations(store, task_id)
    files = {f["id"]: f for f in store.list_files(task_id)}
    tax = _active_taxonomy(store, task_id)
    cat_names: dict[str, str] = {}
    decs: dict[str, dict[str, Any]] = {}
    if tax is not None:
        cat_names = {c["category_id"]: c.get("name") or c["category_id"] for c in tax["taxonomy"].get("categories", [])}
        decs = {d["file_id"]: d for d in store.list_decisions(task_id, tax["id"])}

    def fobj(fid: str) -> dict[str, Any]:
        f = files.get(fid) or {}
        d = decs.get(fid) or {}
        return {
            "file_id": fid,
            "original_name": f.get("original_name"),
            "relative_path": f.get("relative_path"),
            "category_id": d.get("category_id"),
            "category_name": cat_names.get(d.get("category_id") or ""),
        }

    out = []
    for r in rels:
        if file_id and file_id not in (r["file_a"], r["file_b"]):
            continue
        item = {
            "id": r["id"],
            "relation_type": r["relation_type"],
            "summary": r["summary"],
            "file_a": r["file_a"],
            "file_b": r["file_b"],
            "files": [fobj(r["file_a"]), fobj(r["file_b"])],
            "evidence": r.get("evidence") or [],
            "metrics": (r.get("detail") or {}).get("metrics") or {},
            "created_at": r.get("created_at"),
        }
        if file_id:
            other = r["file_b"] if r["file_a"] == file_id else r["file_a"]
            item["other"] = fobj(other)
        out.append(item)
    return out


def validation_view(store: Any, task_id: str) -> dict[str, Any] | None:
    ensure_task_relations(store, task_id)
    row = store.latest_global_validation(task_id)
    if row is None:
        return None
    payload = dict(row.get("payload") or {})
    payload["created_at"] = row.get("created_at")
    return payload


def task_file_rows(store: Any, cfg: Any, task_id: str) -> list[dict[str, Any]]:
    """All scanned files joined with profile summary, decision and naming preview."""
    files = store.list_files(task_id)
    tax = _active_taxonomy(store, task_id)
    # Batch profile fetch once per call: the per-file get_profile in the loops
    # below was 2 N queries (was ~200 SQL statements for a 99-file task).
    profiles = store.get_profiles([f["id"] for f in files])
    decisions: dict[str, dict[str, Any]] = {}
    names: dict[str, dict[str, Any]] = {}
    cat_paths: dict[str, str] = {}
    if tax is not None:
        decisions = {d["file_id"]: d for d in store.list_decisions(task_id, tax["id"])}
        if decisions:
            from backend.naming.naming import category_paths

            cat_paths = category_paths(tax["taxonomy"])
            policy = store.latest_naming_policy(task_id) or default_policy_dict(cfg)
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
        prof = profiles.get(f["id"])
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
                        "kept_original": bool(n.get("kept_original")),
                        "strategy": n.get("strategy"),
                        "reason_codes": n.get("reason_codes") or [],
                        "reason_text": n.get("reason_text") or "",
                        "field_evidence": n.get("field_evidence") or {},
                        "evidence_sources": n.get("evidence_sources") or [],
                        "quality": n.get("quality") or {},
                        "original_quality": n.get("original_quality") or {},
                        "dedup_removed": n.get("dedup_removed") or [],
                        "key_tokens": n.get("key_tokens") or [],
                        "evidence_sufficient": bool(n.get("evidence_sufficient")),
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

    pending_review_count = dec_counts["proposed"] + dec_counts["needs_review"] + dec_counts["unclassified"]
    rels = _ensure_relations(store, task_id) if rows else []
    rel_by_type: dict[str, int] = {}
    for rel in rels:
        rel_by_type[rel["relation_type"]] = rel_by_type.get(rel["relation_type"], 0) + 1
    validation = validation_view(store, task_id) if rows and rels else None
    execution_blockers: list[str] = []
    if tax["confirmed"] is None:
        execution_blockers.append("TAXONOMY_NOT_CONFIRMED")
    if any((r.get("decision") or {}).get("review_state") not in ("USER_CONFIRMED", "SKIPPED") for r in rows):
        execution_blockers.append("REVIEW_INCOMPLETE")
    if any(((r.get("name") or {}).get("conflict") or (r.get("name") or {}).get("collision") and not (r.get("name") or {}).get("renamed")) for r in rows):
        execution_blockers.append("NAME_CONFLICT")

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
        "pending_review_count": pending_review_count,
        "execution_blockers": execution_blockers,
        "relations_summary": {"total": len(rels), "by_type": rel_by_type},
        "global_validation": validation,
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
    decision = (row or {}).get("decision")
    prof_data = (prof or {}).get("profile") or {}
    meta_obj = (ex or {}).get("metadata") or {}
    meta_original = meta_obj.get("original_name")
    source_file = prof_data.get("source_file") or {}
    ev_file_ids = sorted({str(e.get("file_id")) for e in (prof_data.get("evidence") or []) if isinstance(e, dict) and e.get("file_id")})
    correspondence_ok = bool(
        (not ev_file_ids or ev_file_ids == [f["id"]])
        and (not meta_original or meta_original == f["original_name"])
        and (not source_file or source_file.get("file_id") in (None, f["id"]))
        and (not source_file or source_file.get("original_name") in (None, f["original_name"]))
    )
    identity = {
        "file_id": f["id"],
        "original_name": f["original_name"],
        "relative_path": f["relative_path"],
        "display_name": f["original_name"],
        "extraction_metadata_name": meta_original,
        "profile_source_file": source_file,
        "evidence_file_ids": ev_file_ids,
        "all_correspond": correspondence_ok,
    }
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
        "file_identity": identity,
        "extraction": (
            {
                "method": ex.get("extraction_method"),
                "status": ex.get("extraction_status"),
                "metadata_original_name": meta_original,
                "content_parsed": str(ex.get("extraction_status") or "") not in ("METADATA_ONLY", "UNKNOWN", "FAILED") and total_segments > 0,
                "warnings": ex.get("warnings") or [],
                "segments_total": total_segments,
                "segments": segments,
                "truncated": total_segments > SEGMENT_PREVIEW_MAX,
            }
            if ex is not None
            else None
        ),
        "profile": prof,
        "evidence_summary": evidence_summary(prof, {"server_fields": (decision or {}).get("server_fields") or {}}),
        "field_confirmations": ((decision or {}).get("server_fields") or {}).get("field_confirmations") or {},
        "relations": relations_view(store, task_id, file_id) if decision is not None else [],
        "decision": decision,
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
