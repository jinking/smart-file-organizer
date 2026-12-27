"""Human review operations (P2, T-11).

- Ordinary PROPOSED items may be confirmed in batch.
- NEEDS_REVIEW items must be resolved explicitly (set category / confirm with
  override / skip); batch confirmation is atomic and rejects unresolved items.
- Every change appends a ReviewRecord with actor + revision. Reviews are never
  attributed to the model.
"""
from __future__ import annotations

from typing import Any

from backend.classification.classify import compute_name_collisions, decisions_with_files
from backend.classification.errors import ClassificationError
from backend.config import AppConfig
from backend.domain.models import utc_now
from backend.naming.policy import ensure_naming_policy

MAX_BATCH = 500


def _snapshot(d: dict[str, Any]) -> dict[str, Any]:
    sf = d.get("server_fields") or {}
    return {
        "review_state": d["review_state"],
        "category_id": d.get("category_id"),
        "needs_review": bool(d.get("needs_review")),
        "review_reasons": list(d.get("review_reasons") or []),
        "name_override": sf.get("name_override"),
    }


def _require_task(store: Any, task_id: str, expected_revision: int) -> dict[str, Any]:
    task = store.get_task(task_id)
    if task is None:
        raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {task_id}")
    if int(task["revision"]) != int(expected_revision):
        raise ClassificationError(
            "REVISION_CONFLICT", f"expected revision {expected_revision}, current is {task['revision']}"
        )
    return task


def _require_confirmed(store: Any, task_id: str) -> dict[str, Any]:
    taxonomy = store.confirmed_taxonomy(task_id)
    if taxonomy is None:
        raise ClassificationError("TAXONOMY_NOT_CONFIRMED", "no confirmed taxonomy version for this task")
    return taxonomy


def batch_confirm(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    file_ids: list[str],
    *,
    expected_revision: int,
    actor: str = "local-user",
) -> dict[str, Any]:
    task = _require_task(store, task_id, expected_revision)
    taxonomy = _require_confirmed(store, task_id)
    if not isinstance(file_ids, list) or not file_ids:
        raise ClassificationError("INVALID_REQUEST", "file_ids must be a non-empty list")
    unique_ids = list(dict.fromkeys(file_ids))
    if len(unique_ids) > MAX_BATCH:
        raise ClassificationError("BATCH_TOO_LARGE", f"at most {MAX_BATCH} files per batch")
    files = {f["id"]: f for f in store.list_files(task_id)}
    decisions = {d["file_id"]: d for d in store.list_decisions(task_id, taxonomy["id"])}
    cat_ids = {c["category_id"] for c in taxonomy["taxonomy"].get("categories", [])}

    missing_files = [fid for fid in unique_ids if fid not in files]
    if missing_files:
        raise ClassificationError("FILE_NOT_FOUND", "unknown file ids in task", details={"file_ids": missing_files})
    missing_dec = [fid for fid in unique_ids if fid not in decisions]
    if missing_dec:
        raise ClassificationError("DECISION_NOT_FOUND", "file has no classification decision", details={"file_ids": missing_dec})

    unresolved: list[dict[str, Any]] = []
    invalid_state: list[dict[str, Any]] = []
    to_confirm: list[dict[str, Any]] = []
    noop: list[str] = []
    for fid in unique_ids:
        d = decisions[fid]
        state = d["review_state"]
        if state == "NEEDS_REVIEW" or d["needs_review"] or d.get("category_id") is None:
            unresolved.append({"file_id": fid, "review_reasons": d["review_reasons"]})
        elif state == "SKIPPED":
            invalid_state.append({"file_id": fid, "review_state": state})
        elif state == "PROPOSED":
            if d["category_id"] not in cat_ids:
                unresolved.append({"file_id": fid, "review_reasons": ["CATEGORY_NOT_IN_TAXONOMY"]})
            else:
                to_confirm.append(d)
        elif state == "USER_CONFIRMED":
            noop.append(fid)
        else:  # pragma: no cover - defensive
            invalid_state.append({"file_id": fid, "review_state": state})

    if unresolved:
        raise ClassificationError(
            "UNRESOLVED_REVIEW",
            "batch confirm rejected: unresolved items need explicit resolution or skip",
            details={"items": unresolved},
        )
    if invalid_state:
        raise ClassificationError(
            "INVALID_REVIEW_STATE", "skipped/invalid items cannot be batch confirmed", details={"items": invalid_state}
        )

    revision = int(task["revision"])
    if to_confirm:
        revision = store.bump_task_revision(task_id, phase="REVIEW")
        for d in to_confirm:
            before = _snapshot(d)
            d["review_state"] = "USER_CONFIRMED"
            d["needs_review"] = False
            sf = dict(d.get("server_fields") or {})
            sf["confirmed_by"] = "batch"
            fc = dict(sf.get("field_confirmations") or {})
            fc["business_category"] = {
                "field": "business_category",
                "source": "USER_CONFIRMATION",
                "actor": actor,
                "file_id": d["file_id"],
                "category_id": d.get("category_id"),
                "timestamp": utc_now(),
            }
            sf["field_confirmations"] = fc
            d["server_fields"] = sf
            store.upsert_decision(d)
            store.add_review(
                task_id=task_id,
                taxonomy_id=taxonomy["id"],
                subject_id=d["file_id"],
                action="CONFIRM",
                before=before,
                after=_snapshot(d),
                actor=actor,
                revision=revision,
            )
    # Any state transition here changes inputs of relations/global validation
    # (e.g. a newly confirmed item no longer counts as pending).  Invalidate so
    # the next read recomputes once instead of serving the classify-time snapshot.
    if to_confirm:
        store.mark_relations_dirty(task_id)
    # Re-evaluate name collisions (cheap, deterministic); never downgrades user-confirmed items.
    policy = ensure_naming_policy(store, cfg, task_id)
    compute_name_collisions(
        store=store,
        cfg=cfg,
        task_id=task_id,
        taxonomy_row=taxonomy,
        files=store.list_files(task_id),
        policy=policy,
    )
    return {
        "task_id": task_id,
        "confirmed": len(to_confirm),
        "noop_already_confirmed": len(noop),
        "revision": revision,
    }


def review_file(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    file_id: str,
    *,
    expected_revision: int,
    action: str,
    category_id: str | None = None,
    name: str | None = None,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Explicit single-file review action: confirm | set_category | skip | keep_original | use_suggestion."""
    action = (action or "").replace("-", "_")
    if action not in ("confirm", "set_category", "skip", "keep_original", "use_suggestion"):
        raise ClassificationError("INVALID_ACTION", f"unsupported review action: {action}")
    task = _require_task(store, task_id, expected_revision)
    taxonomy = _require_confirmed(store, task_id)
    files = {f["id"]: f for f in store.list_files(task_id)}
    if file_id not in files:
        raise ClassificationError("FILE_NOT_FOUND", f"unknown file id: {file_id}")
    decision = store.get_decision(taxonomy["id"], file_id)
    if decision is None:
        raise ClassificationError("DECISION_NOT_FOUND", f"no decision for file {file_id}")
    cat_ids = {c["category_id"] for c in taxonomy["taxonomy"].get("categories", [])}

    override_name: str | None = None
    if name is not None:
        candidate = str(name).strip()
        if not candidate:
            raise ClassificationError("INVALID_NAME", "name override must not be empty")
        if len(candidate) > 200:
            raise ClassificationError("INVALID_NAME", "name override exceeds 200 characters")
        if "/" in candidate or "\\" in candidate or any(ord(ch) < 32 for ch in candidate):
            raise ClassificationError("INVALID_NAME", "name override must not contain path separators or control chars")
        override_name = candidate
    if action == "keep_original":
        override_name = str(files[file_id]["original_name"])

    before = _snapshot(decision)
    sf = dict(decision.get("server_fields") or {})
    now = utc_now()

    def _require_confirmable() -> None:
        if decision["review_state"] == "SKIPPED":
            raise ClassificationError("INVALID_REVIEW_STATE", "file is skipped; use set_category to reclassify")
        if decision["needs_review"] or decision["review_reasons"] or decision.get("category_id") is None:
            raise ClassificationError(
                "UNRESOLVED_REVIEW",
                "item needs explicit resolution (set_category or skip) before confirmation",
                details={"file_id": file_id, "review_reasons": decision["review_reasons"]},
            )

    if action == "skip":
        decision["review_state"] = "SKIPPED"
        decision["needs_review"] = False
        decision["review_reasons"] = []
        sf["user_skipped"] = True
        if override_name is not None:
            sf["name_override"] = override_name
            sf["name_decision"] = {"choice": "manual", "actor": actor, "timestamp": now}
    elif action in ("confirm", "keep_original", "use_suggestion"):
        _require_confirmable()
        decision["review_state"] = "USER_CONFIRMED"
        decision["needs_review"] = False
        sf["confirmed_by"] = actor
        if action == "keep_original":
            sf["name_override"] = override_name
            sf["name_decision"] = {"choice": "keep_original", "actor": actor, "timestamp": now}
        elif action == "use_suggestion":
            sf.pop("name_override", None)
            sf["name_decision"] = {"choice": "use_suggestion", "actor": actor, "timestamp": now}
        elif override_name is not None:
            sf["name_override"] = override_name
            sf["name_decision"] = {"choice": "manual", "actor": actor, "timestamp": now}
    else:  # set_category
        if not category_id or category_id not in cat_ids:
            raise ClassificationError(
                "CATEGORY_NOT_FOUND", f"category_id does not exist in confirmed taxonomy: {category_id}"
            )
        previous = decision.get("category_id")
        decision["category_id"] = category_id
        decision["review_state"] = "USER_CONFIRMED"
        decision["needs_review"] = False
        decision["review_reasons"] = []
        sf["user_override"] = {
            "category_id": category_id,
            "previous_category_id": previous,
            "actor": actor,
            "timestamp": now,
        }
        sf["confirmed_by"] = actor
        if override_name is not None:
            sf["name_override"] = override_name
            sf["name_decision"] = {"choice": "manual", "actor": actor, "timestamp": now}

    # V1.1: record user confirmation as an explicit evidence source for key fields.
    fc = dict(sf.get("field_confirmations") or {})
    if decision.get("category_id"):
        fc["business_category"] = {
            "field": "business_category",
            "source": "USER_CONFIRMATION",
            "actor": actor,
            "file_id": file_id,
            "category_id": decision.get("category_id"),
            "timestamp": now,
        }
    if action == "use_suggestion":
        fc.pop("document_name", None)
    elif override_name is not None or sf.get("name_override"):
        fc["document_name"] = {
            "field": "document_name",
            "source": "USER_CONFIRMATION",
            "actor": actor,
            "file_id": file_id,
            "value": sf.get("name_override") or files[file_id]["original_name"],
            "timestamp": now,
        }
    else:
        fc.pop("document_name", None)
    sf["field_confirmations"] = fc
    decision["server_fields"] = sf
    revision = store.bump_task_revision(task_id, phase="REVIEW")
    store.upsert_decision(decision)
    # Category decisions feed validate_global_classification (split-related etc.);
    # invalidate so views never show the pre-edit verdict.
    store.mark_relations_dirty(task_id)
    store.add_review(
        task_id=task_id,
        taxonomy_id=taxonomy["id"],
        subject_id=file_id,
        action=action.upper(),
        before=before,
        after=_snapshot(decision),
        actor=actor,
        revision=revision,
    )
    policy = ensure_naming_policy(store, cfg, task_id)
    compute_name_collisions(
        store=store,
        cfg=cfg,
        task_id=task_id,
        taxonomy_row=taxonomy,
        files=store.list_files(task_id),
        policy=policy,
    )
    updated = store.get_decision(taxonomy["id"], file_id)
    return {"task_id": task_id, "file_id": file_id, "decision": updated, "revision": revision}


def review_queue(store: Any, task_id: str) -> list[dict[str, Any]]:
    """Items that need explicit human resolution or attention (NEEDS_REVIEW)."""
    task = store.get_task(task_id)
    if task is None:
        raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {task_id}")
    rows = decisions_with_files(store, task_id)
    return [r for r in rows if r["review_state"] == "NEEDS_REVIEW"]
