"""OperationPlan draft (P2): frozen snapshot + canonical digest + read-only preview.

P2 only produces DRAFT / INVALID previews. It never creates the target root,
never writes to the source and never authorizes execution (P3/P4 own that).
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import jsonschema

from backend.classification.errors import ClassificationError
from backend.classification.taxonomy import REMOTE_LLM_SCOPE  # noqa: F401  (documented scope constant)
from backend.config import AppConfig
from backend.domain.models import new_id
from backend.naming.naming import category_paths, compute_task_names
from backend.naming.policy import ensure_naming_policy

ROOT = Path(__file__).resolve().parents[2]
PLAN_SCHEMA_PATH = ROOT / "specs" / "operation_plan.schema.json"

PENDING_REASONS = {"PENDING_REVIEW", "UNRESOLVED_REVIEW", "NAME_CONFLICT", "NO_CATEGORY", "SOURCE_UNAVAILABLE"}
_HEX = set("0123456789abcdef")


@lru_cache(maxsize=4)
def load_plan_schema() -> dict[str, Any]:
    return json.loads(PLAN_SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=4)
def plan_schema_version() -> str:
    return hashlib.sha256(PLAN_SCHEMA_PATH.read_bytes()).hexdigest()[:12]


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in _HEX for c in value)


def canonical_plan_digest(plan: dict[str, Any]) -> str:
    """SHA-256 of canonical plan content. Excludes digest and validation_status."""
    entries = []
    for e in sorted(plan.get("entries", []), key=lambda x: (x["source_rel"], x["file_id"])):
        entries.append(
            {
                "file_id": e["file_id"],
                "source_rel": e["source_rel"],
                "target_rel": e["target_rel"],
                "expected_sha256": e["expected_sha256"],
                "size": e["size"],
                "operation": e["operation"],
                "skip_reason": e["skip_reason"],
            }
        )
    body = {
        "plan_id": plan["plan_id"],
        "task_id": plan["task_id"],
        "revision": plan["revision"],
        "taxonomy_version": plan["taxonomy_version"],
        "naming_version": plan["naming_version"],
        "source_root": plan["source_root"],
        "target_root": plan["target_root"],
        "entries": entries,
    }
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_plan_schema(plan: dict[str, Any]) -> list[str]:
    validator = jsonschema.Draft202012Validator(load_plan_schema())
    errors = sorted(validator.iter_errors(plan), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.message}" for e in errors]


def default_target_root(source_root: str) -> str:
    """Sibling new directory suggestion; never existing, never created here."""
    src = Path(source_root)
    parent = src.parent
    base_name = f"{src.name}_organized"
    candidate = parent / base_name
    n = 2
    while os.path.lexists(str(candidate)):
        candidate = parent / f"{base_name}_{n}"
        n += 1
    return str(candidate)


def validate_target_root(source_root: str, target_root: str, data_dir: str | Path) -> str:
    """Read-only structural validation of the target root; no filesystem writes."""
    raw = str(target_root or "").strip()
    if not raw:
        raise ClassificationError("INVALID_TARGET_PATH", "target_root must not be empty")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        raise ClassificationError("INVALID_TARGET_PATH", "target_root must be an absolute path")
    if p.name in ("", ".", ".."):
        raise ClassificationError("INVALID_TARGET_PATH", f"target_root is not a valid directory name: {raw}")
    parent_real = os.path.realpath(str(p.parent))
    if not os.path.isdir(parent_real):
        raise ClassificationError("TARGET_PARENT_MISSING", f"target parent directory does not exist: {p.parent}")
    target_norm = os.path.join(parent_real, p.name)
    src_real = os.path.realpath(str(source_root))
    data_real = os.path.realpath(str(data_dir))

    if os.path.lexists(target_norm):
        raise ClassificationError("TARGET_EXISTS", f"target_root already exists: {target_norm}")
    if target_norm == src_real or target_norm.startswith(src_real + os.sep):
        raise ClassificationError("TARGET_INSIDE_SOURCE", "target_root must not be the source root or inside it")
    if src_real.startswith(target_norm + os.sep):
        raise ClassificationError("SOURCE_INSIDE_TARGET", "source root must not be inside target_root")
    if target_norm == data_real or target_norm.startswith(data_real + os.sep):
        raise ClassificationError("TARGET_IN_APP_DATA", "target_root must not be inside the application data directory")
    if data_real.startswith(target_norm + os.sep):
        raise ClassificationError("APP_DATA_INSIDE_TARGET", "application data must not be inside target_root")
    return target_norm


def _skip_entry(
    file_rec: dict[str, Any],
    skip_reason: str,
) -> dict[str, Any]:
    sha = file_rec.get("sha256")
    return {
        "file_id": file_rec["id"],
        "source_rel": file_rec["relative_path"],
        "target_rel": None,
        "expected_sha256": sha if _is_sha256(sha) else None,
        "size": int(file_rec.get("size") or 0),
        "operation": "SKIP",
        "skip_reason": skip_reason,
    }


def _copy_entry(file_rec: dict[str, Any], target_rel: str) -> dict[str, Any]:
    return {
        "file_id": file_rec["id"],
        "source_rel": file_rec["relative_path"],
        "target_rel": target_rel,
        "expected_sha256": file_rec["sha256"],
        "size": int(file_rec.get("size") or 0),
        "operation": "COPY",
        "skip_reason": None,
    }


def _plan_outcome(copy_count: int, has_failed: bool, pending: int) -> str:
    if copy_count == 0 and not has_failed and pending == 0:
        return "NO_OPERATION"
    if copy_count == 0 and (has_failed or pending):
        return "BLOCKED"
    if has_failed or pending > 0:
        return "PARTIAL"
    return "ALL_COPY"


def summarize_plan(
    plan: dict[str, Any],
    *,
    extra_conflicts: list[dict[str, Any]] | None = None,
    failed_source_count: int | None = None,
) -> dict[str, Any]:
    entries = plan.get("entries", [])
    copy_entries = [e for e in entries if e["operation"] == "COPY"]
    skip_entries = [e for e in entries if e["operation"] == "SKIP"]
    skip_by_reason: dict[str, int] = {}
    for e in skip_entries:
        r = e.get("skip_reason") or "UNKNOWN"
        skip_by_reason[r] = skip_by_reason.get(r, 0) + 1
    pending = sum(skip_by_reason.get(r, 0) for r in PENDING_REASONS)
    failed_present = any(r in skip_by_reason for r in ("PARSE_FAILED", "SOURCE_UNAVAILABLE"))
    has_failed_sources = failed_present or (failed_source_count or 0) > 0 or any(
        "FAILED" in r for r in skip_by_reason
    )
    copy_count = len(copy_entries)
    outcome = _plan_outcome(copy_count, has_failed_sources, pending)
    return {
        "plan_id": plan["plan_id"],
        "task_id": plan["task_id"],
        "revision": plan["revision"],
        "taxonomy_version": plan["taxonomy_version"],
        "naming_version": plan["naming_version"],
        "source_root": plan["source_root"],
        "target_root": plan["target_root"],
        "digest": plan["digest"],
        "validation_status": plan["validation_status"],
        "files_total": len(entries),
        "copy_count": copy_count,
        "skip_count": len(skip_entries),
        "skip_by_reason": skip_by_reason,
        "bytes_to_copy": sum(int(e["size"]) for e in copy_entries),
        "pending_review": sum(skip_by_reason.get(r, 0) for r in ("PENDING_REVIEW", "UNRESOLVED_REVIEW")),
        "name_conflicts": skip_by_reason.get("NAME_CONFLICT", 0) + len(extra_conflicts or []),
        "no_operation": copy_count == 0,
        "has_failed_sources": has_failed_sources,
        "outcome": outcome,
        "conflicts": list(extra_conflicts or []),
    }


def build_plan_draft(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    *,
    target_root: str | None = None,
    taxonomy_version: int | None = None,
    naming_version: int | None = None,
) -> dict[str, Any]:
    """Build, validate and freeze a DRAFT OperationPlan. Read-only outside the app DB."""
    task = store.get_task(task_id)
    if task is None:
        raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {task_id}")
    taxonomy = store.confirmed_taxonomy(task_id)
    if taxonomy is None:
        raise ClassificationError("TAXONOMY_NOT_CONFIRMED", "confirm the taxonomy before building a plan")
    if taxonomy_version is not None and int(taxonomy_version) != int(taxonomy["version"]):
        raise ClassificationError(
            "TAXONOMY_NOT_CONFIRMED",
            f"requested taxonomy version {taxonomy_version} is not the confirmed version {taxonomy['version']}",
        )
    if naming_version is not None:
        policy = store.get_naming_policy(task_id, int(naming_version))
        if policy is None:
            raise ClassificationError("NAMING_POLICY_NOT_FOUND", f"naming policy version {naming_version} not found")
    else:
        policy = ensure_naming_policy(store, cfg, task_id)

    files = store.list_files(task_id)
    files_by_id = {f["id"]: f for f in files}
    decisions = store.list_decisions(task_id, taxonomy["id"])
    dec_by_file = {d["file_id"]: d for d in decisions}
    missing = [f for f in files if f["id"] not in dec_by_file]
    if missing:
        raise ClassificationError(
            "INCOMPLETE_DECISIONS",
            "every scanned file must have a classification decision before planning",
            details={"file_ids": [f["id"] for f in missing][:20]},
        )
    profiles = {f["id"]: store.get_profile(f["id"]) for f in files}
    names = compute_task_names(
        files=files,
        profiles=profiles,
        decisions=decisions,
        taxonomy=taxonomy["taxonomy"],
        policy=policy,
    )
    cat_paths = category_paths(taxonomy["taxonomy"])

    if target_root is None:
        resolved_target = default_target_root(task["source_root"])
        # default is guaranteed not to exist by construction; validate structural rules too
        validate_target_root(task["source_root"], resolved_target, cfg.data_dir)
    else:
        resolved_target = validate_target_root(task["source_root"], target_root, cfg.data_dir)

    entries: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    review_queue: list[str] = []
    for f in sorted(files, key=lambda x: (x["relative_path"], x["id"])):
        d = dec_by_file[f["id"]]
        state = d["review_state"]
        cid = d.get("category_id")
        if state in ("PROPOSED", "NEEDS_REVIEW"):
            review_queue.append(f["id"])
        if f.get("kind") != "file":
            entries.append(_skip_entry(f, f.get("skip_reason") or str(f.get("kind") or "NON_REGULAR").upper()))
            continue
        if state == "SKIPPED":
            # A file skipped by a system rule (e.g. SYSTEM_FILE, USER_EXCLUDED_DIR)
            # keeps its own reason instead of being reported as a user skip.
            entries.append(_skip_entry(f, f.get("skip_reason") or "USER_SKIPPED"))
            continue
        if state == "NEEDS_REVIEW" or d.get("needs_review"):
            entries.append(_skip_entry(f, "UNRESOLVED_REVIEW"))
            continue
        if state == "PROPOSED":
            entries.append(_skip_entry(f, "PENDING_REVIEW"))
            continue
        if state != "USER_CONFIRMED":
            entries.append(_skip_entry(f, "UNKNOWN_REVIEW_STATE"))
            continue
        if not cid or cid not in cat_paths:
            entries.append(_skip_entry(f, "NO_CATEGORY"))
            conflicts.append({"file_id": f["id"], "type": "NO_CATEGORY", "message": "confirmed item has no valid category"})
            continue
        if not _is_sha256(f.get("sha256")):
            entries.append(_skip_entry(f, "SOURCE_UNAVAILABLE"))
            conflicts.append({"file_id": f["id"], "type": "SOURCE_UNAVAILABLE", "message": "source digest missing"})
            continue
        nm = names.get(f["id"])
        if nm is None:
            entries.append(_skip_entry(f, "NO_NAME"))
            conflicts.append({"file_id": f["id"], "type": "NO_NAME", "message": "name could not be computed"})
            continue
        if nm.get("conflict"):
            entries.append(_skip_entry(f, "NAME_CONFLICT"))
            conflicts.append(
                {
                    "file_id": f["id"],
                    "type": "NAME_CONFLICT",
                    "message": nm.get("conflict_reason") or "name conflict",
                    "name": nm.get("name"),
                    "folder": nm.get("folder"),
                }
            )
            continue
        target_rel = f"{nm['folder']}/{nm['name']}" if nm.get("folder") else nm["name"]
        entries.append(_copy_entry(f, target_rel))

    # duplicate target paths (defensive; should be prevented by naming engine)
    seen_targets: dict[str, str] = {}
    for e in entries:
        if e["operation"] != "COPY":
            continue
        key = e["target_rel"].casefold()
        if key in seen_targets:
            conflicts.append(
                {
                    "file_id": e["file_id"],
                    "type": "DUPLICATE_TARGET_PATH",
                    "message": f"target path duplicates {seen_targets[key]}: {e['target_rel']}",
                }
            )
        else:
            seen_targets[key] = e["file_id"]

    plan: dict[str, Any] = {
        "plan_id": new_id(),
        "task_id": task_id,
        "revision": int(task["revision"]),
        "taxonomy_version": int(taxonomy["version"]),
        "naming_version": int(policy["version"]),
        "source_root": task["source_root"],
        "target_root": resolved_target,
        "entries": entries,
        "digest": "",
        "validation_status": "DRAFT",
    }
    pending_count = sum(
        1
        for e in entries
        if e["operation"] == "SKIP" and (e.get("skip_reason") or "") in PENDING_REASONS
    )
    plan["validation_status"] = "INVALID" if (pending_count or conflicts) else "DRAFT"
    plan["digest"] = canonical_plan_digest(plan)
    schema_errors = validate_plan_schema(plan)
    if schema_errors:  # pragma: no cover - internal invariant
        raise ClassificationError("PLAN_SCHEMA_INVALID", "; ".join(schema_errors[:5]), details={"errors": schema_errors})
    store.insert_plan(plan)

    preview = summarize_plan(
        plan,
        extra_conflicts=conflicts,
        failed_source_count=sum(1 for f in files if f.get("status") == "ERROR"),
    )
    preview.update(
        {
            "review_queue_file_ids": review_queue,
            "entries": [
                {
                    **e,
                    "category_id": dec_by_file[e["file_id"]].get("category_id"),
                    "review_state": dec_by_file[e["file_id"]]["review_state"],
                    "review_reasons": dec_by_file[e["file_id"]]["review_reasons"],
                    "template": (names.get(e["file_id"]) or {}).get("template"),
                    "name_override": bool((names.get(e["file_id"]) or {}).get("override")),
                    "kept_original": bool((names.get(e["file_id"]) or {}).get("kept_original")),
                    "name_status": (
                        "conflict" if (names.get(e["file_id"]) or {}).get("conflict")
                        else "kept_original" if (names.get(e["file_id"]) or {}).get("kept_original")
                        else "manual" if (names.get(e["file_id"]) or {}).get("override")
                        else "renamed" if (names.get(e["file_id"]) or {}).get("name")
                        else None
                    ),
                }
                for e in entries
            ],
            "names": {
                fid: {
                    "name": n["name"],
                    "folder": n["folder"],
                    "template": n["template"],
                    "fields_used": n["fields_used"],
                    "fallback": n["fallback"],
                    "override": n["override"],
                    "collision": n["collision"],
                    "renamed": n["renamed"],
                    "conflict": n["conflict"],
                    "kept_original": n.get("kept_original", False),
                    "strategy": n.get("strategy"),
                    "reason_codes": n.get("reason_codes") or [],
                    "reason_text": n.get("reason_text") or "",
                    "quality": n.get("quality") or {},
                }
                for fid, n in names.items()
            },
            "target_exists": os.path.lexists(resolved_target),
        }
    )
    return {"plan": plan, "preview": preview}


def plan_preview(store: Any, plan_id: str) -> dict[str, Any]:
    row = store.get_plan(plan_id)
    if row is None:
        raise ClassificationError("PLAN_NOT_FOUND", f"unknown plan: {plan_id}")
    plan = row["plan"]
    task = store.get_task(row["task_id"])
    preview = summarize_plan(plan)
    latest = store.latest_plan(row["task_id"])
    preview.update(
        {
            "stored": True,
            "created_at": row["created_at"],
            "frozen_plan": plan,
            "target_exists": os.path.lexists(plan["target_root"]),
            "is_latest_plan": bool(latest and latest["id"] == plan_id),
            "task_revision_now": int(task["revision"]) if task else None,
            "stale": bool(
                latest is None
                or latest["id"] != plan_id
                or (task is not None and int(task["revision"]) != int(plan["revision"]))
            ),
        }
    )
    return preview


def plan_is_review_complete(store: Any, task_id: str) -> bool:
    taxonomy = store.confirmed_taxonomy(task_id)
    if taxonomy is None:
        return False
    decisions = store.list_decisions(task_id, taxonomy["id"])
    return all(d["review_state"] in ("USER_CONFIRMED", "SKIPPED") for d in decisions)
