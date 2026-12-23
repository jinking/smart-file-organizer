"""Fixed-UI confirmation gateway: create approval, claim execution, consume once.

This is the ONLY code path that creates an ApprovalRecord or an Execution.
Production callers are the fixed visual confirmation endpoint (P4) which
passes a validated local session + CSRF token + loopback Origin + explicit
confirmation. The CLI never calls this module and exposes no confirm/execute
command; tests use an isolated session store fixture against temp directories.
"""
from __future__ import annotations

from typing import Any

from backend.domain.models import new_id, utc_now
from backend.execution.errors import ExecutionError
from backend.planning.plan import (
    canonical_plan_digest,
    plan_is_review_complete,
    validate_plan_schema,
    validate_target_root,
)
from backend.security.safe_fs import PathSafetyError, TargetExistsError, canonicalize_root, preflight_target
from backend.security.session import LocalSessionStore, SessionError

PENDING_REASONS = {"PENDING_REVIEW", "UNRESOLVED_REVIEW", "NAME_CONFLICT", "NO_CATEGORY", "SOURCE_UNAVAILABLE"}


def _validate_session(session_store: LocalSessionStore, *, session_id: str, csrf_token: str, origin: str):
    try:
        return session_store.validate(session_id=session_id, csrf_token=csrf_token, origin=origin)
    except SessionError as exc:
        raise ExecutionError(exc.code, exc.message) from exc


def confirm_and_start(
    store: Any,
    cfg: Any,
    *,
    plan_id: str,
    revision: int,
    digest: str,
    session_id: str,
    csrf_token: str,
    origin: str,
    confirmation: bool,
    session_store: LocalSessionStore,
) -> dict[str, Any]:
    """Validate the visual confirmation proof and atomically claim one execution.

    The approval is created and consumed in the same BEGIN IMMEDIATE
    transaction as the execution row, so it can be used at most once and a
    repeated or concurrent request can never start a second execution.
    Nothing is written to the filesystem outside the app database here.
    """
    if confirmation is not True:
        raise ExecutionError("APPROVAL_REQUIRED", "explicit visual confirmation is required")
    session = _validate_session(
        session_store, session_id=session_id, csrf_token=csrf_token, origin=origin
    )
    if not isinstance(revision, int) or isinstance(revision, bool):
        raise ExecutionError("INVALID_SCHEMA", "revision must be an integer")
    if not isinstance(digest, str) or not digest:
        raise ExecutionError("INVALID_SCHEMA", "digest is required")

    row = store.get_plan(plan_id)
    if row is None:
        raise ExecutionError("PLAN_NOT_FOUND", f"unknown plan: {plan_id}")
    plan = row["plan"]
    task = store.get_task(row["task_id"])
    if task is None:
        raise ExecutionError("TASK_NOT_FOUND", f"unknown task: {row['task_id']}")

    schema_errors = validate_plan_schema(plan)
    if schema_errors:
        raise ExecutionError("INVALID_SCHEMA", "frozen plan failed schema validation", {"errors": schema_errors[:5]})

    if int(revision) != int(plan["revision"]):
        raise ExecutionError(
            "REVISION_CONFLICT",
            f"revision {revision} does not match plan revision {plan['revision']}",
        )
    latest = store.latest_plan(plan["task_id"])
    if latest is None or latest["id"] != plan_id:
        raise ExecutionError("APPROVAL_STALE", "plan is not the latest plan for this task")
    if int(task["revision"]) != int(plan["revision"]):
        raise ExecutionError(
            "APPROVAL_STALE",
            f"task revision changed since the plan was built (plan={plan['revision']}, now={task['revision']})",
        )
    recomputed = canonical_plan_digest(plan)
    if digest != plan["digest"] or recomputed != plan["digest"] or row["digest"] != plan["digest"]:
        raise ExecutionError("APPROVAL_STALE", "plan digest mismatch")

    # single use: a plan can be approved/claimed at most once, even after its target exists
    existing = store.get_approval_by_plan(plan_id)
    if existing is not None:
        if existing.get("consumed_at"):
            raise ExecutionError(
                "APPROVAL_CONSUMED",
                "this plan was already confirmed and consumed",
                {"execution_id": existing.get("consumed_by_execution_id"), "approval_id": existing["id"]},
            )
        raise ExecutionError("APPROVAL_STALE", "an unconsumed approval already exists for this plan")

    status = plan.get("validation_status")
    if status == "INVALID":
        raise ExecutionError("UNRESOLVED_REVIEW", "plan is invalid: unresolved review items or conflicts remain")
    if status == "STALE":
        raise ExecutionError("APPROVAL_STALE", "plan is marked stale")
    if status != "DRAFT":
        raise ExecutionError("INVALID_SCHEMA", f"plan cannot be approved in status {status!r}")
    if not plan_is_review_complete(store, plan["task_id"]):
        raise ExecutionError("UNRESOLVED_REVIEW", "review is not complete for this task")

    try:
        src_real = canonicalize_root(task["source_root"])
        plan_src_real = canonicalize_root(plan["source_root"])
    except PathSafetyError as exc:
        raise ExecutionError("PATH_OUT_OF_SCOPE", str(exc)) from exc
    if src_real != plan_src_real:
        raise ExecutionError("SOURCE_CHANGED", "plan source root no longer matches the task source root")
    try:
        validate_target_root(plan["source_root"], plan["target_root"], cfg.data_dir)
        pre = preflight_target(plan["source_root"], plan["target_root"], cfg.data_dir)
    except TargetExistsError as exc:
        raise ExecutionError("TARGET_EXISTS", str(exc)) from exc
    except PathSafetyError as exc:
        raise ExecutionError("PATH_OUT_OF_SCOPE", str(exc)) from exc
    except Exception as exc:  # ClassificationError from validate_target_root
        code = getattr(exc, "code", "")
        if code == "TARGET_EXISTS":
            raise ExecutionError("TARGET_EXISTS", str(exc)) from exc
        if code in (
            "INVALID_TARGET_PATH", "TARGET_PARENT_MISSING", "TARGET_INSIDE_SOURCE",
            "SOURCE_INSIDE_TARGET", "TARGET_IN_APP_DATA", "APP_DATA_INSIDE_TARGET",
        ):
            raise ExecutionError("PATH_OUT_OF_SCOPE", str(exc)) from exc
        raise

    entries = sorted(plan.get("entries", []), key=lambda e: (e["source_rel"], e["file_id"]))
    copy_entries = [e for e in entries if e["operation"] == "COPY"]
    skip_entries = [e for e in entries if e["operation"] == "SKIP"]
    bytes_planned = sum(int(e["size"]) for e in copy_entries)
    if pre.free_bytes < bytes_planned:
        raise ExecutionError(
            "INSUFFICIENT_SPACE",
            f"not enough free space: need {bytes_planned} bytes, free {pre.free_bytes}",
        )
    for e in copy_entries:
        if not e.get("expected_sha256"):
            raise ExecutionError("INVALID_SCHEMA", f"COPY entry without digest: {e['source_rel']}")
        if e.get("skip_reason") is not None or not e.get("target_rel"):
            raise ExecutionError("INVALID_SCHEMA", f"malformed COPY entry: {e['source_rel']}")

    existing = store.get_approval_by_plan(plan_id)
    if existing is not None:
        if existing.get("consumed_at"):
            raise ExecutionError(
                "APPROVAL_CONSUMED",
                "this plan was already confirmed and consumed",
                {"execution_id": existing.get("consumed_by_execution_id"), "approval_id": existing["id"]},
            )
        raise ExecutionError("APPROVAL_STALE", "an unconsumed approval already exists for this plan")

    # single active execution per task: a second plan cannot start while one is queued/executing
    for ex in store.list_executions(plan["task_id"]):
        if ex["state"] in ("QUEUED", "EXECUTING"):
            if ex.get("plan_id") == plan_id:
                # A concurrent confirm for this same plan committed between our two
                # pre-checks: report the same single-use error instead of a state error.
                raise ExecutionError(
                    "APPROVAL_CONSUMED",
                    "this plan was already confirmed and consumed",
                    {"execution_id": ex["id"], "state": ex["state"]},
                )
            raise ExecutionError(
                "INVALID_EXECUTION_STATE",
                "task already has an active execution; finish or reconcile it before starting another",
                {"execution_id": ex["id"], "state": ex["state"]},
            )

    now = utc_now()
    approval_id = new_id()
    execution_id = new_id()
    approval = {
        "id": approval_id,
        "task_id": plan["task_id"],
        "plan_id": plan_id,
        "revision": int(plan["revision"]),
        "digest": plan["digest"],
        "session_id": session.session_id,
        "actor": session.actor,
        "channel": session.channel,
        "confirmed_at": now,
        "consumed_at": now,
        "consumed_by_execution_id": execution_id,
    }
    execution = {
        "id": execution_id,
        "task_id": plan["task_id"],
        "plan_id": plan_id,
        "approval_id": approval_id,
        "state": "QUEUED",
        "outcome": None,
        "error": None,
        "recovery_required": False,
        "cancel_requested": False,
        "files_total": len(entries),
        "copy_total": len(copy_entries),
        "skip_total": len(skip_entries),
        "bytes_planned": bytes_planned,
        "bytes_written": 0,
        "started_at": None,
        "finished_at": None,
        "created_at": now,
        "updated_at": now,
    }
    items = []
    for seq, e in enumerate(entries):
        is_copy = e["operation"] == "COPY"
        items.append(
            {
                "id": new_id(),
                "execution_id": execution_id,
                "plan_id": plan_id,
                "seq": seq,
                "file_id": e["file_id"],
                "source_rel": e["source_rel"],
                "target_rel": e.get("target_rel"),
                "operation": e["operation"],
                "skip_reason": e.get("skip_reason"),
                "expected_sha256": e.get("expected_sha256"),
                "size": int(e.get("size") or 0),
                "state": "PENDING" if is_copy else "SKIPPED",
                "error": None,
                "actual_sha256": None,
                "bytes_written": 0,
                "temp_ref": None,
                "owned_output_ref": None,
                "published_at": None,
                "verified_at": None,
                "created_at": now,
                "updated_at": now,
            }
        )
    audit = {
        "task_id": plan["task_id"],
        "taxonomy_id": None,
        "subject_id": plan_id,
        "action": "APPROVAL_CONFIRMED",
        "before": {"plan_id": plan_id, "revision": plan["revision"], "digest": plan["digest"]},
        "after": {
            "approval_id": approval_id,
            "execution_id": execution_id,
            "session_id": session.session_id,
            "channel": session.channel,
        },
        "actor": session.actor,
        "revision": int(plan["revision"]),
        "timestamp": now,
    }
    try:
        store.claim_execution(approval=approval, execution=execution, items=items, audit=audit)
    except ValueError as exc:
        msg = str(exc)
        if msg.startswith("PLAN_ALREADY_APPROVED"):
            existing = store.get_approval_by_plan(plan_id)
            raise ExecutionError(
                "APPROVAL_CONSUMED",
                "this plan was already confirmed and consumed",
                {"execution_id": existing.get("consumed_by_execution_id") if existing else None},
            ) from exc
        raise
    return {
        "execution_id": execution_id,
        "approval_id": approval_id,
        "plan_id": plan_id,
        "task_id": plan["task_id"],
        "state": "QUEUED",
        "revision": int(plan["revision"]),
        "digest": plan["digest"],
        "target_root": plan["target_root"],
        "counts": {
            "files_total": len(entries),
            "copy_count": len(copy_entries),
            "skip_count": len(skip_entries),
            "bytes_planned": bytes_planned,
        },
        "approval": {
            "id": approval_id,
            "session_id": session.session_id,
            "actor": session.actor,
            "channel": session.channel,
            "confirmed_at": now,
            "consumed_at": now,
            "consumed_by_execution_id": execution_id,
        },
    }
