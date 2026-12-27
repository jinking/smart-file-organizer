"""P3 execution kernel: the single service allowed to create output files.

COPY only. Every run requires a consumed ApprovalRecord bound to the frozen
plan (plan_id + revision + digest) and to this execution. Sources are opened
read-only without following symlinks; bytes are copied to an exclusive temp
file inside the newly created target root, stream-hashed, published with
linkat() (no-overwrite), then re-read and verified. Nothing here modifies,
moves, deletes or overwrites a source file, and no target file is overwritten.

Interrupted executions are never resumed automatically: ``reconcile_execution``
only inspects and classifies journal state (claim provable VERIFIED outputs,
release unpublished temp files, flag anything unprovable as RECOVERY_REQUIRED);
``remaining_plan`` produces a new frozen DRAFT that must be confirmed again.
"""
from __future__ import annotations

import errno
import hashlib
import os
import stat
from datetime import datetime
from typing import Any, Callable

from backend.domain.models import new_id, utc_now
from backend.execution.errors import ExecutionError
from backend.planning.plan import (
    PENDING_REASONS,
    canonical_plan_digest,
    default_target_root,
    summarize_plan,
    validate_plan_schema,
    validate_target_root,
)
from backend.security.safe_fs import (
    PathSafetyError,
    TargetExistsError,
    canonicalize_root,
    create_dir_exclusive,
    create_exclusive_file_beneath,
    hash_file_beneath,
    normalize_relpath,
    open_file_beneath,
    open_root_fd,
    preflight_target,
    publish_no_overwrite,
    unlink_beneath,
)

CHUNK = 1 << 20
TEMP_PREFIX = ".sfo-tmp-"
UNRESOLVED_SKIP_REASONS = {"PREVIOUS_ATTEMPT_UNRESOLVED"}


class SimulatedCrash(RuntimeError):
    """Test-only fault injection: leaves the execution mid-flight like a power loss."""


def _errno_name(exc: OSError) -> str:
    return errno.errorcode.get(exc.errno or 0, "UNKNOWN")


def _iso_seconds(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    try:
        a = datetime.fromisoformat(start)
        b = datetime.fromisoformat(end)
        return round(max(0.0, (b - a).total_seconds()), 3)
    except ValueError:
        return None


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:  # pragma: no cover - defensive
            raise OSError(errno.EIO, "short write")
        view = view[written:]


def _authorize(store: Any, execution_id: str) -> dict[str, Any]:
    ex = store.get_execution(execution_id)
    if ex is None:
        raise ExecutionError("EXECUTION_NOT_FOUND", f"unknown execution: {execution_id}")
    plan_row = store.get_plan(ex["plan_id"])
    if plan_row is None:
        raise ExecutionError("PLAN_NOT_FOUND", f"unknown plan: {ex['plan_id']}")
    approval = store.get_approval(ex["approval_id"])
    if approval is None:
        raise ExecutionError("APPROVAL_REQUIRED", "execution has no approval record")
    if approval.get("consumed_at") is None:
        raise ExecutionError("APPROVAL_REQUIRED", "approval was never consumed")
    if approval.get("consumed_by_execution_id") != execution_id:
        raise ExecutionError("APPROVAL_REQUIRED", "approval is bound to a different execution")
    if approval.get("revoked_at"):
        raise ExecutionError("APPROVAL_STALE", "approval was revoked")
    if approval.get("channel") != "fixed_ui":
        raise ExecutionError("APPROVAL_REQUIRED", "approval did not come from the fixed visual UI")
    plan = plan_row["plan"]
    if (
        approval["plan_id"] != ex["plan_id"]
        or approval["task_id"] != ex["task_id"]
        or plan["plan_id"] != ex["plan_id"]
        or plan["task_id"] != ex["task_id"]
        or int(approval["revision"]) != int(plan["revision"])
        or approval["digest"] != plan["digest"]
        or plan_row["digest"] != plan["digest"]
    ):
        raise ExecutionError("APPROVAL_STALE", "approval does not match the frozen plan")
    if canonical_plan_digest(plan) != plan["digest"]:
        raise ExecutionError("APPROVAL_STALE", "frozen plan content no longer matches its digest")
    task = store.get_task(ex["task_id"])
    if task is None:
        raise ExecutionError("TASK_NOT_FOUND", f"unknown task: {ex['task_id']}")
    return {"execution": ex, "plan_row": plan_row, "plan": plan, "approval": approval, "task": task}


def _finish(
    store: Any,
    execution_id: str,
    task_id: str,
    *,
    state: str,
    outcome: str,
    error: str | None,
    task_state: str,
    recovery_required: bool = False,
    bytes_written: int | None = None,
) -> None:
    fields: dict[str, Any] = {
        "state": state,
        "outcome": outcome,
        "error": error,
        "finished_at": utc_now(),
        "recovery_required": recovery_required,
    }
    if bytes_written is not None:
        fields["bytes_written"] = bytes_written
    store.update_execution(execution_id, **fields)
    store.set_task_state(task_id, task_state, error)


def _set_item(store: Any, item: dict[str, Any], **fields: Any) -> None:
    store.update_execution_item(item["id"], **fields)
    item.update(fields)


def _open_source_readonly(source_root: str, source_rel: str) -> tuple[int, os.stat_result]:
    try:
        normalize_relpath(source_rel)
        fd, st = open_file_beneath(source_root, source_rel)
    except PathSafetyError as exc:
        msg = str(exc)
        if "file not found" in msg or "path component missing" in msg:
            raise ExecutionError("SOURCE_CHANGED", f"source file is missing: {source_rel}") from exc
        raise ExecutionError("PATH_OUT_OF_SCOPE", msg) from exc
    if not stat.S_ISREG(st.st_mode):  # pragma: no cover - open_file_beneath already enforces
        os.close(fd)
        raise ExecutionError("PATH_OUT_OF_SCOPE", f"source is not a regular file: {source_rel}")
    return fd, st


def _preflight_copy_items(store: Any, plan: dict[str, Any], copy_items: list[dict[str, Any]]) -> tuple[bool, str | None, str | None]:
    """Read-only revalidation of every source digest/size and target path before any mkdir."""
    source_root = plan["source_root"]
    for idx, it in enumerate(copy_items):
        code: str | None = None
        msg = ""
        try:
            normalize_relpath(it["target_rel"] or "")
            normalize_relpath(it["source_rel"])
            sha, size = hash_file_beneath(source_root, it["source_rel"])
            if sha != it["expected_sha256"] or size != int(it["size"]):
                code, msg = "SOURCE_CHANGED", f"source digest/size changed since the plan was built: {it['source_rel']}"
        except PathSafetyError as exc:
            if "file not found" in str(exc) or "path component missing" in str(exc):
                code, msg = "SOURCE_CHANGED", f"source file is missing: {it['source_rel']}"
            else:
                code, msg = "PATH_OUT_OF_SCOPE", str(exc)
        except OSError as exc:
            code, msg = f"IO_ERROR:{_errno_name(exc)}", f"cannot read source {it['source_rel']}: {exc}"
        except ExecutionError as exc:
            code, msg = exc.code, exc.message
        if code is not None:
            _set_item(store, it, state="FAILED", error=f"{code}: {msg}")
            for rest in copy_items[idx + 1:]:
                _set_item(store, rest, state="NOT_RUN")
            return False, code, msg
    return True, None, None


def run_execution(
    store: Any,
    cfg: Any,
    execution_id: str,
    *,
    fault_hook: Callable[[str, dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    """Execute a claimed plan. Requires a consumed approval bound to this execution."""
    auth = _authorize(store, execution_id)
    ex = auth["execution"]
    plan = auth["plan"]
    if ex["state"] == "EXECUTING":
        raise ExecutionError("RECOVERY_REQUIRED", "execution was interrupted; reconcile it before any further action")
    if ex["state"] != "QUEUED":
        raise ExecutionError("INVALID_EXECUTION_STATE", f"execution is already {ex['state']}")
    if plan.get("validation_status") != "DRAFT":  # pragma: no cover - approval gateway enforces
        raise ExecutionError("APPROVAL_STALE", "frozen plan is not approvable")

    items = store.list_execution_items(execution_id)
    copy_items = [it for it in items if it["operation"] == "COPY"]
    task_id = ex["task_id"]
    store.update_execution(execution_id, state="EXECUTING", started_at=utc_now())

    # ---- read-only revalidation of target + all sources before any mkdir ----
    try:
        if canonicalize_root(plan["source_root"]) != canonicalize_root(auth["task"]["source_root"]):
            raise ExecutionError("SOURCE_CHANGED", "plan source root no longer matches the task source root")
        pre = preflight_target(plan["source_root"], plan["target_root"], cfg.data_dir)
    except TargetExistsError as exc:
        for it in copy_items:
            _set_item(store, it, state="NOT_RUN")
        _finish(store, execution_id, task_id, state="FAILED", outcome="FAILED", error=f"TARGET_EXISTS: {exc}", task_state="FAILED")
        return execution_report(store, execution_id)
    except ExecutionError as exc:
        for it in copy_items:
            _set_item(store, it, state="NOT_RUN")
        _finish(store, execution_id, task_id, state="FAILED", outcome="FAILED", error=f"{exc.code}: {exc.message}", task_state="FAILED")
        return execution_report(store, execution_id)
    except PathSafetyError as exc:
        for it in copy_items:
            _set_item(store, it, state="NOT_RUN")
        _finish(store, execution_id, task_id, state="FAILED", outcome="FAILED", error=f"PATH_OUT_OF_SCOPE: {exc}", task_state="FAILED")
        return execution_report(store, execution_id)

    if pre.free_bytes < int(ex["bytes_planned"]):
        for it in copy_items:
            _set_item(store, it, state="NOT_RUN")
        _finish(
            store, execution_id, task_id, state="FAILED", outcome="FAILED",
            error=f"INSUFFICIENT_SPACE: need {ex['bytes_planned']} bytes, free {pre.free_bytes}", task_state="FAILED",
        )
        return execution_report(store, execution_id)

    ok, code, msg = _preflight_copy_items(store, plan, copy_items)
    if not ok:
        task_state = "STALE" if code == "SOURCE_CHANGED" else "FAILED"
        _finish(
            store, execution_id, task_id, state="FAILED", outcome="FAILED",
            error=f"{code}: {msg}", task_state=task_state,
        )
        return execution_report(store, execution_id)

    # ---- no COPY items: explicit no-operation, no target directory is created ----
    if not copy_items:
        _finish(store, execution_id, task_id, state="COMPLETED", outcome="NO_OPERATION", error=None, task_state="COMPLETED", bytes_written=0)
        return execution_report(store, execution_id)

    # ---- cancelled before any write: do not create the target root ----
    if store.cancel_execution_requested(execution_id):
        for it in copy_items:
            _set_item(store, it, state="NOT_RUN")
        _finish(
            store, execution_id, task_id, state="CANCELLED", outcome="CANCELLED",
            error="CANCELLED_BY_USER", task_state="CANCELLED", bytes_written=0,
        )
        return execution_report(store, execution_id)

    # ---- create the target root exclusively (only now, after approval + revalidation) ----
    try:
        create_dir_exclusive(plan["target_root"])
    except TargetExistsError as exc:
        for it in copy_items:
            _set_item(store, it, state="NOT_RUN")
        _finish(store, execution_id, task_id, state="FAILED", outcome="FAILED", error=f"TARGET_EXISTS: {exc}", task_state="FAILED")
        return execution_report(store, execution_id)
    except PathSafetyError as exc:
        for it in copy_items:
            _set_item(store, it, state="NOT_RUN")
        _finish(store, execution_id, task_id, state="FAILED", outcome="FAILED", error=f"PATH_OUT_OF_SCOPE: {exc}", task_state="FAILED")
        return execution_report(store, execution_id)
    except OSError as exc:
        for it in copy_items:
            _set_item(store, it, state="NOT_RUN")
        _finish(
            store, execution_id, task_id, state="FAILED", outcome="FAILED",
            error=f"IO_ERROR:{_errno_name(exc)}: {exc}", task_state="FAILED",
        )
        return execution_report(store, execution_id)

    target_root = plan["target_root"]
    source_root = plan["source_root"]
    verified = 0
    bytes_written_total = 0
    failed_code: str | None = None
    cancelled = False

    def hook(stage: str, item: dict[str, Any]) -> None:
        if fault_hook is not None:
            fault_hook(stage, dict(item))

    for idx, it in enumerate(copy_items):
        if store.cancel_execution_requested(execution_id):
            cancelled = True
            break
        hook("before_copy", it)
        temp_name = f"{TEMP_PREFIX}{execution_id[:16]}-{it['file_id'][:16]}.part"
        _set_item(store, it, state="COPYING", temp_ref=temp_name, error=None)
        temp_created = False

        def cleanup_own_temp() -> None:
            if temp_created:
                try:
                    unlink_beneath(target_root, temp_name)
                except (PathSafetyError, OSError):
                    pass

        # --- stream copy source -> exclusive temp ---
        src_fd: int | None = None
        dst_fd: int | None = None
        try:
            try:
                src_fd, st1 = _open_source_readonly(source_root, it["source_rel"])
            except ExecutionError as exc:
                failed_code = exc.code
                _set_item(store, it, state="FAILED", error=f"{exc.code}: {exc.message}")
                break
            except OSError as exc:
                failed_code = f"IO_ERROR:{_errno_name(exc)}"
                _set_item(store, it, state="FAILED", error=f"{failed_code}: {exc}")
                break
            try:
                dst_fd = create_exclusive_file_beneath(target_root, temp_name, mode=0o644)
                temp_created = True
            except TargetExistsError as exc:
                failed_code = "TEMP_EXISTS"
                _set_item(store, it, state="FAILED", error=f"{failed_code}: {exc}")
                break
            except PathSafetyError as exc:
                failed_code = "PATH_OUT_OF_SCOPE"
                _set_item(store, it, state="FAILED", error=f"{failed_code}: {exc}")
                break
            except OSError as exc:
                failed_code = f"IO_ERROR:{_errno_name(exc)}"
                _set_item(store, it, state="FAILED", error=f"{failed_code}: {exc}")
                break
            h = hashlib.sha256()
            n = 0
            try:
                while True:
                    chunk = os.read(src_fd, CHUNK)
                    if not chunk:
                        break
                    _write_all(dst_fd, chunk)
                    h.update(chunk)
                    n += len(chunk)
                os.fsync(dst_fd)
            except OSError as exc:
                failed_code = f"IO_ERROR:{_errno_name(exc)}"
                cleanup_own_temp()
                _set_item(store, it, state="FAILED", error=f"{failed_code}: {exc}")
                break
            st2 = os.fstat(src_fd)
            if (st2.st_size, st2.st_mtime_ns, st2.st_ino, st2.st_dev) != (
                st1.st_size, st1.st_mtime_ns, st1.st_ino, st1.st_dev
            ):
                failed_code = "SOURCE_CHANGED"
                cleanup_own_temp()
                _set_item(store, it, state="FAILED", error=f"{failed_code}: source changed during copy")
                break
            if n != int(it["size"]) or h.hexdigest() != it["expected_sha256"]:
                failed_code = "SOURCE_CHANGED"
                cleanup_own_temp()
                _set_item(
                    store, it, state="FAILED",
                    error=f"{failed_code}: copied bytes do not match the planned digest/size",
                )
                break
            _set_item(store, it, state="TEMP_WRITTEN", actual_sha256=h.hexdigest(), bytes_written=n)
        finally:
            for fd in (src_fd, dst_fd):
                if fd is not None:
                    try:
                        os.close(fd)
                    except OSError:
                        pass

        if failed_code:
            break
        hook("after_temp", it)

        # --- verify the temp file by re-reading it ---
        try:
            temp_sha, temp_size = hash_file_beneath(target_root, temp_name)
        except PathSafetyError as exc:
            failed_code = "TEMP_VERIFY_FAILED"
            cleanup_own_temp()
            _set_item(store, it, state="FAILED", error=f"{failed_code}: {exc}")
            break
        if temp_sha != it["expected_sha256"] or temp_size != int(it["size"]):
            failed_code = "TEMP_VERIFY_FAILED"
            cleanup_own_temp()
            _set_item(store, it, state="FAILED", error=f"{failed_code}: temp digest mismatch")
            break

        hook("before_publish", it)

        # --- atomic publish without overwrite (linkat fails with EEXIST) ---
        try:
            tfd = open_root_fd(target_root)
            try:
                publish_no_overwrite(tfd, temp_name, target_root, it["target_rel"])
            finally:
                os.close(tfd)
            temp_created = False  # linkat+unlink succeeded; temp name no longer exists
        except TargetExistsError as exc:
            failed_code = "TARGET_EXISTS"
            cleanup_own_temp()
            _set_item(store, it, state="FAILED", error=f"{failed_code}: {exc}")
            break
        except PathSafetyError as exc:
            failed_code = "PATH_OUT_OF_SCOPE"
            cleanup_own_temp()
            _set_item(store, it, state="FAILED", error=f"{failed_code}: {exc}")
            break
        except OSError as exc:
            if exc.errno == errno.EEXIST:
                failed_code = "TARGET_EXISTS"
            else:
                failed_code = f"IO_ERROR:{_errno_name(exc)}"
            cleanup_own_temp()
            _set_item(store, it, state="FAILED", error=f"{failed_code}: {exc}")
            break

        # Crash window: target exists on disk, journal still says TEMP_WRITTEN.
        hook("after_publish", it)
        _set_item(store, it, state="PUBLISHED", published_at=utc_now(), owned_output_ref=it["target_rel"])
        hook("after_publish_journal", it)

        # --- verify the published file ---
        try:
            pub_sha, pub_size = hash_file_beneath(target_root, it["target_rel"])
        except (PathSafetyError, OSError) as exc:
            failed_code = "VERIFY_FAILED"
            _set_item(store, it, state="RECOVERY_REQUIRED", error=f"RECOVERY_REQUIRED:{failed_code}: {exc}")
            break
        if pub_sha != it["expected_sha256"] or pub_size != int(it["size"]):
            failed_code = "VERIFY_FAILED"
            _set_item(
                store, it, state="RECOVERY_REQUIRED",
                error="RECOVERY_REQUIRED:VERIFY_FAILED: published digest mismatch",
            )
            break
        _set_item(
            store, it, state="VERIFIED", actual_sha256=pub_sha, bytes_written=pub_size,
            verified_at=utc_now(), owned_output_ref=it["target_rel"], error=None,
        )
        verified += 1
        bytes_written_total += pub_size
        hook("after_verify", it)

    # ---- finalize ----
    for rest in copy_items:
        cur = store.get_execution_item(execution_id, rest["file_id"])
        if cur is not None and cur["state"] == "PENDING":
            _set_item(store, rest, state="NOT_RUN")
    if failed_code:
        state = "PARTIAL" if verified > 0 else "FAILED"
        task_state = "STALE" if failed_code == "SOURCE_CHANGED" else state
        _finish(
            store, execution_id, task_id, state=state, outcome=state,
            error=failed_code, task_state=task_state, bytes_written=bytes_written_total,
        )
    elif cancelled:
        _finish(
            store, execution_id, task_id, state="CANCELLED", outcome="CANCELLED",
            error="CANCELLED_BY_USER", task_state="CANCELLED", bytes_written=bytes_written_total,
        )
    else:
        _finish(
            store, execution_id, task_id, state="COMPLETED", outcome="ALL_COPY",
            error=None, task_state="COMPLETED", bytes_written=bytes_written_total,
        )
    return execution_report(store, execution_id)


def _hash_under_target(target_root: str, rel: str) -> tuple[str, str | None, int]:
    """Return (status, sha, size): status in ok | missing | unsafe."""
    if not os.path.lexists(target_root):
        return "missing", None, 0
    if os.path.islink(target_root) or not os.path.isdir(target_root):
        return "unsafe", None, 0
    try:
        sha, size = hash_file_beneath(target_root, rel)
        return "ok", sha, size
    except PathSafetyError as exc:
        if "file not found" in str(exc) or "path component missing" in str(exc):
            return "missing", None, 0
        return "unsafe", None, 0
    except OSError:
        return "unsafe", None, 0


def reconcile_execution(store: Any, cfg: Any, execution_id: str) -> dict[str, Any]:
    """Reconcile an interrupted execution from the journal. Never copies, never auto-resumes."""
    ex = store.get_execution(execution_id)
    if ex is None:
        raise ExecutionError("EXECUTION_NOT_FOUND", f"unknown execution: {execution_id}")
    if ex["state"] not in ("EXECUTING", "QUEUED"):
        report = execution_report(store, execution_id)
        return {"reconciled": False, "report": report}
    plan_row = store.get_plan(ex["plan_id"])
    if plan_row is None:  # pragma: no cover - FK guarantees
        raise ExecutionError("PLAN_NOT_FOUND", f"unknown plan: {ex['plan_id']}")
    plan = plan_row["plan"]
    target_root = plan["target_root"]
    items = store.list_execution_items(execution_id)
    copy_items = [it for it in items if it["operation"] == "COPY"]

    if ex["state"] == "QUEUED":
        for it in copy_items:
            if it["state"] == "PENDING":
                _set_item(store, it, state="NOT_RUN", error="INTERRUPTED_BEFORE_START")
        _finish(
            store, execution_id, ex["task_id"], state="FAILED", outcome="FAILED",
            error="INTERRUPTED_BEFORE_START", task_state="FAILED",
        )
        return {"reconciled": True, "report": execution_report(store, execution_id)}

    for it in copy_items:
        st = it["state"]
        if st in ("COPYING", "TEMP_WRITTEN", "PUBLISHED"):
            status, sha, size = _hash_under_target(target_root, it["target_rel"])
            if status == "ok":
                if sha == it["expected_sha256"] and size == int(it["size"]):
                    _set_item(
                        store, it, state="VERIFIED", actual_sha256=sha, bytes_written=size,
                        owned_output_ref=it["target_rel"],
                        published_at=it.get("published_at") or utc_now(),
                        verified_at=utc_now(), error="CLAIMED_AFTER_CRASH",
                    )
                else:
                    _set_item(
                        store, it, state="RECOVERY_REQUIRED",
                        error="RECOVERY_REQUIRED:TARGET_DIGEST_MISMATCH",
                    )
            elif status == "unsafe":
                _set_item(store, it, state="RECOVERY_REQUIRED", error="RECOVERY_REQUIRED:TARGET_PATH_UNSAFE")
            else:  # missing
                if st == "PUBLISHED":
                    _set_item(
                        store, it, state="RECOVERY_REQUIRED",
                        error="RECOVERY_REQUIRED:PUBLISHED_TARGET_MISSING",
                    )
                else:
                    temp_ref = it.get("temp_ref") or ""
                    if temp_ref.startswith(f"{TEMP_PREFIX}{execution_id[:16]}-"):
                        try:
                            unlink_beneath(target_root, temp_ref)
                        except (PathSafetyError, OSError):
                            pass
                    _set_item(store, it, state="NOT_RUN", error="INTERRUPTED_BEFORE_PUBLISH")
        elif st == "PENDING":
            _set_item(store, it, state="NOT_RUN", error="INTERRUPTED")

    after = store.list_execution_items(execution_id)
    copy_after = [it for it in after if it["operation"] == "COPY"]
    verified = sum(1 for it in copy_after if it["state"] == "VERIFIED")
    unresolved = sum(1 for it in copy_after if it["state"] == "RECOVERY_REQUIRED")
    bytes_written = sum(int(it.get("bytes_written") or 0) for it in copy_after if it["state"] == "VERIFIED")
    if unresolved:
        state = "PARTIAL" if verified > 0 else "FAILED"
        _finish(
            store, execution_id, ex["task_id"], state=state, outcome=state,
            error="RECOVERY_REQUIRED", task_state=state, recovery_required=True, bytes_written=bytes_written,
        )
    elif copy_after and verified == len(copy_after):
        _finish(
            store, execution_id, ex["task_id"], state="COMPLETED", outcome="ALL_COPY",
            error=None, task_state="COMPLETED", bytes_written=bytes_written,
        )
    elif not copy_after:
        _finish(
            store, execution_id, ex["task_id"], state="COMPLETED", outcome="NO_OPERATION",
            error=None, task_state="COMPLETED", bytes_written=0,
        )
    else:
        state = "PARTIAL" if verified > 0 else "FAILED"
        _finish(
            store, execution_id, ex["task_id"], state=state, outcome=state,
            error="INTERRUPTED", task_state=state, bytes_written=bytes_written,
        )
    return {"reconciled": True, "report": execution_report(store, execution_id)}


def remaining_plan(
    store: Any, cfg: Any, execution_id: str, *, target_root: str | None = None
) -> dict[str, Any]:
    """Build a new frozen DRAFT plan with the unfinished COPY items of an execution.

    Verified outputs are SKIPPED (ALREADY_VERIFIED); items that failed or need
    recovery are SKIPPED (PREVIOUS_ATTEMPT_UNRESOLVED) and make the plan INVALID
    until the user resolves them. The new plan targets a new, non-existing
    directory (default: next free sibling name) and must be confirmed again.
    """
    ex = store.get_execution(execution_id)
    if ex is None:
        raise ExecutionError("EXECUTION_NOT_FOUND", f"unknown execution: {execution_id}")
    if ex["state"] in ("QUEUED", "EXECUTING"):
        raise ExecutionError("RECOVERY_REQUIRED", "reconcile the interrupted execution before building a remaining plan")
    plan_row = store.get_plan(ex["plan_id"])
    if plan_row is None:  # pragma: no cover
        raise ExecutionError("PLAN_NOT_FOUND", f"unknown plan: {ex['plan_id']}")
    old_plan = plan_row["plan"]
    task = store.get_task(ex["task_id"])
    if task is None:  # pragma: no cover
        raise ExecutionError("TASK_NOT_FOUND", f"unknown task: {ex['task_id']}")
    items_by_fid = {it["file_id"]: it for it in store.list_execution_items(execution_id)}

    new_target = (
        validate_target_root(old_plan["source_root"], target_root, cfg.data_dir)
        if target_root is not None
        else validate_target_root(old_plan["source_root"], default_target_root(old_plan["source_root"]), cfg.data_dir)
    )
    entries: list[dict[str, Any]] = []
    unresolved = 0
    for e in sorted(old_plan["entries"], key=lambda x: (x["source_rel"], x["file_id"])):
        it = items_by_fid.get(e["file_id"])
        base = {
            "file_id": e["file_id"],
            "source_rel": e["source_rel"],
            "expected_sha256": e.get("expected_sha256"),
            "size": int(e.get("size") or 0),
        }
        if e["operation"] == "SKIP":
            entries.append({**base, "target_rel": None, "operation": "SKIP", "skip_reason": e["skip_reason"]})
            continue
        st = it["state"] if it else "NOT_RUN"
        if st == "VERIFIED":
            entries.append({**base, "target_rel": None, "operation": "SKIP", "skip_reason": "ALREADY_VERIFIED"})
        elif st == "CLEANED":
            entries.append({**base, "target_rel": None, "operation": "SKIP", "skip_reason": "OUTPUT_CLEANED"})
        elif st in ("FAILED", "RECOVERY_REQUIRED", "PUBLISHED", "TEMP_WRITTEN", "COPYING"):
            unresolved += 1
            entries.append(
                {**base, "target_rel": None, "operation": "SKIP", "skip_reason": "PREVIOUS_ATTEMPT_UNRESOLVED"}
            )
        else:  # NOT_RUN / PENDING / CANCELLED
            entries.append(
                {**base, "target_rel": e["target_rel"], "operation": "COPY", "skip_reason": None}
            )

    plan: dict[str, Any] = {
        "plan_id": new_id(),
        "task_id": ex["task_id"],
        "revision": int(task["revision"]),
        "taxonomy_version": int(old_plan["taxonomy_version"]),
        "naming_version": int(old_plan["naming_version"]),
        "source_root": old_plan["source_root"],
        "target_root": new_target,
        "entries": entries,
        "digest": "",
        "validation_status": "DRAFT",
    }
    pending = sum(
        1
        for e in entries
        if e["operation"] == "SKIP"
        and (e.get("skip_reason") in PENDING_REASONS or e.get("skip_reason") in UNRESOLVED_SKIP_REASONS)
    )
    plan["validation_status"] = "INVALID" if pending else "DRAFT"
    plan["digest"] = canonical_plan_digest(plan)
    schema_errors = validate_plan_schema(plan)
    if schema_errors:  # pragma: no cover - internal invariant
        raise ExecutionError("PLAN_SCHEMA_INVALID", "; ".join(schema_errors[:5]), {"errors": schema_errors})
    store.insert_plan(plan)
    preview = summarize_plan(plan)
    copy_count = preview["copy_count"]
    if copy_count == 0 and pending == 0:
        outcome = "NO_OPERATION"
    elif copy_count == 0:
        outcome = "BLOCKED"
    elif pending:
        outcome = "PARTIAL"
    else:
        outcome = "ALL_COPY"
    preview.update(
        {
            "outcome": outcome,
            "previous_execution_id": execution_id,
            "previous_plan_id": old_plan["plan_id"],
            "previous_target_root": old_plan["target_root"],
            "unresolved_previous_items": unresolved,
            "target_exists": os.path.lexists(new_target),
            "entries": [
                {
                    **e,
                    "previous_state": (items_by_fid.get(e["file_id"]) or {}).get("state"),
                    "previous_error": (items_by_fid.get(e["file_id"]) or {}).get("error"),
                }
                for e in entries
            ],
        }
    )
    return {"plan": plan, "preview": preview}


def cleanup_outputs(
    store: Any,
    cfg: Any,
    execution_id: str,
    *,
    session_id: str,
    csrf_token: str,
    origin: str,
    confirmation: bool,
    session_store: Any,
) -> dict[str, Any]:
    """Explicitly remove published copies owned by this execution and still unmodified.

    Requires a validated fixed-UI session and explicit confirmation. Only files
    recorded as owned outputs of this execution are considered; any file whose
    digest differs from the plan is refused and left in place. Never recursive.
    """
    from backend.security.session import SessionError

    if confirmation is not True:
        raise ExecutionError("APPROVAL_REQUIRED", "explicit confirmation is required to clean outputs")
    try:
        session = session_store.validate(session_id=session_id, csrf_token=csrf_token, origin=origin)
    except SessionError as exc:
        raise ExecutionError(exc.code, exc.message) from exc
    ex = store.get_execution(execution_id)
    if ex is None:
        raise ExecutionError("EXECUTION_NOT_FOUND", f"unknown execution: {execution_id}")
    if ex["state"] in ("QUEUED", "EXECUTING"):
        raise ExecutionError("INVALID_EXECUTION_STATE", "cannot clean outputs while the execution is unfinished")
    plan_row = store.get_plan(ex["plan_id"])
    if plan_row is None:  # pragma: no cover
        raise ExecutionError("PLAN_NOT_FOUND", f"unknown plan: {ex['plan_id']}")
    plan = plan_row["plan"]
    target_root = plan["target_root"]
    removed: list[dict[str, Any]] = []
    refused: list[dict[str, Any]] = []
    bytes_removed = 0
    for it in store.list_execution_items(execution_id):
        if it["operation"] != "COPY" or it["state"] != "VERIFIED":
            continue
        rel = it.get("owned_output_ref")
        if not rel or rel != it["target_rel"]:
            refused.append({"file_id": it["file_id"], "target_rel": it["target_rel"], "reason": "NOT_OWNED_OUTPUT"})
            continue
        status, sha, size = _hash_under_target(target_root, rel)
        if status != "ok":
            refused.append({"file_id": it["file_id"], "target_rel": rel, "reason": f"TARGET_{status.upper()}"})
            continue
        if sha != it["expected_sha256"] or size != int(it["size"]):
            refused.append({"file_id": it["file_id"], "target_rel": rel, "reason": "MODIFIED_COPY"})
            continue
        try:
            unlink_beneath(target_root, rel)
        except (PathSafetyError, OSError) as exc:
            refused.append({"file_id": it["file_id"], "target_rel": rel, "reason": f"UNLINK_FAILED:{exc}"})
            continue
        _set_item(store, it, state="CLEANED", error="CLEANED_BY_USER")
        removed.append({"file_id": it["file_id"], "target_rel": rel, "sha256": sha, "size": size})
        bytes_removed += size
    store.add_review(
        task_id=ex["task_id"],
        taxonomy_id=None,
        subject_id=execution_id,
        action="OUTPUT_CLEANUP",
        before={"removed_count": 0},
        after={"removed": [r["target_rel"] for r in removed], "refused": refused},
        actor=session.actor,
        revision=int(store.get_task(ex["task_id"])["revision"]),
    )
    return {
        "execution_id": execution_id,
        "removed": removed,
        "refused": refused,
        "bytes_removed": bytes_removed,
    }


def execution_report(store: Any, execution_id: str, *, rehash: bool = True) -> dict[str, Any]:
    """Closed, auditable execution report computed from the journal and verified hashes.

    ``rehash`` controls the full source/output SHA-256 re-read.  While an
    execution is still QUEUED/EXECUTING the result is not final and the UI
    polls this view every 400 ms, so callers that only need progress read it
    with ``rehash=False`` (see service.execution_view); terminal-state reports
    and report downloads always re-verify.
    """
    ex = store.get_execution(execution_id)
    if ex is None:
        raise ExecutionError("EXECUTION_NOT_FOUND", f"unknown execution: {execution_id}")
    plan_row = store.get_plan(ex["plan_id"])
    plan = plan_row["plan"] if plan_row else {}
    approval = store.get_approval(ex["approval_id"])
    items = store.list_execution_items(execution_id)
    copy_items = [it for it in items if it["operation"] == "COPY"]
    skip_items = [it for it in items if it["operation"] == "SKIP"]
    integrity_computed = bool(rehash) and ex["state"] not in ("QUEUED", "EXECUTING")

    item_counts: dict[str, int] = {}
    for it in items:
        item_counts[it["state"]] = item_counts.get(it["state"], 0) + 1
    skip_by_reason: dict[str, int] = {}
    for it in skip_items:
        r = it.get("skip_reason") or "UNKNOWN"
        skip_by_reason[r] = skip_by_reason.get(r, 0) + 1
    copy_counts = {k: v for k, v in item_counts.items() if k != "SKIPPED"}
    planned = len(copy_items)
    verified = copy_counts.get("VERIFIED", 0)
    failed = copy_counts.get("FAILED", 0)
    not_run = copy_counts.get("NOT_RUN", 0)
    recovery = copy_counts.get("RECOVERY_REQUIRED", 0)
    cleaned = copy_counts.get("CLEANED", 0)
    in_flight = sum(copy_counts.get(s, 0) for s in ("PENDING", "COPYING", "TEMP_WRITTEN", "PUBLISHED"))
    closed = planned == verified + failed + not_run + recovery + cleaned + in_flight

    target_root = plan.get("target_root", "")
    source_root = plan.get("source_root", "")
    source_checks: list[dict[str, Any]] = []
    output_checks: list[dict[str, Any]] = []
    # Full re-hash only when it can be meaningful: a running execution's files
    # are still being written and polling must stay cheap (was ~1 s per 400 ms
    # poll on a 90 MB dataset, competing with the copy itself).
    if integrity_computed:
        for it in copy_items:
            if not it.get("expected_sha256"):
                continue
            try:
                sha, size = hash_file_beneath(source_root, it["source_rel"])
                ok = sha == it["expected_sha256"] and size == int(it["size"])
                source_checks.append(
                    {"file_id": it["file_id"], "source_rel": it["source_rel"], "ok": ok, "sha256": sha, "size": size}
                )
            except PathSafetyError as exc:
                source_checks.append(
                    {"file_id": it["file_id"], "source_rel": it["source_rel"], "ok": False, "error": str(exc)}
                )
            except OSError as exc:
                source_checks.append(
                    {"file_id": it["file_id"], "source_rel": it["source_rel"], "ok": False, "error": str(exc)}
                )
        for it in copy_items:
            if it["state"] != "VERIFIED":
                continue
            status, sha, size = _hash_under_target(target_root, it["owned_output_ref"] or it["target_rel"] or "")
            ok = status == "ok" and sha == it["expected_sha256"] and size == int(it["size"])
            output_checks.append(
                {
                    "file_id": it["file_id"],
                    "target_rel": it["target_rel"],
                    "ok": ok,
                    "sha256": sha,
                    "status": status,
                }
            )

    duration = _iso_seconds(ex.get("started_at"), ex.get("finished_at"))
    return {
        "execution_id": execution_id,
        "task_id": ex["task_id"],
        "plan_id": ex["plan_id"],
        "approval_id": ex["approval_id"],
        "state": ex["state"],
        "outcome": ex.get("outcome"),
        "error": ex.get("error"),
        "recovery_required": bool(ex.get("recovery_required")),
        "cancel_requested": bool(ex.get("cancel_requested")),
        "started_at": ex.get("started_at"),
        "finished_at": ex.get("finished_at"),
        "duration_s": duration,
        "source_root": source_root,
        "target_root": target_root,
        "plan_digest": plan.get("digest"),
        "plan_revision": plan.get("revision"),
        "taxonomy_version": plan.get("taxonomy_version"),
        "naming_version": plan.get("naming_version"),
        "approval": {
            "id": approval["id"] if approval else None,
            "session_id": approval.get("session_id") if approval else None,
            "actor": approval.get("actor") if approval else None,
            "channel": approval.get("channel") if approval else None,
            "confirmed_at": approval.get("confirmed_at") if approval else None,
            "consumed_at": approval.get("consumed_at") if approval else None,
            "consumed_by_execution_id": approval.get("consumed_by_execution_id") if approval else None,
        },
        "counts": {
            "files_total": len(items),
            "copy_planned": planned,
            "skip_total": len(skip_items),
            "verified": verified,
            "failed": failed,
            "not_run": not_run,
            "recovery_required": recovery,
            "cleaned": cleaned,
            "in_flight": in_flight,
            "closed": closed,
            "skip_by_reason": skip_by_reason,
        },
        "item_states": item_counts,
        "bytes_planned": int(ex["bytes_planned"]),
        "bytes_written": int(ex["bytes_written"]),
        "source_integrity": {
            "scope": "planned COPY source files re-hashed after the run",
            "computed": integrity_computed,
            "checked": len(source_checks),
            "all_unchanged": all(c["ok"] for c in source_checks) if source_checks else None,
            "files": source_checks,
            "note": "verifiable evidence only; cannot rule out external processes outside this process",
        },
        "output_integrity": {
            "computed": integrity_computed,
            "checked": len(output_checks),
            "all_verified": all(c["ok"] for c in output_checks) if output_checks else None,
            "files": output_checks,
        },
        "items": [
            {
                "seq": it["seq"],
                "file_id": it["file_id"],
                "operation": it["operation"],
                "source_rel": it["source_rel"],
                "target_rel": it["target_rel"],
                "skip_reason": it["skip_reason"],
                "state": it["state"],
                "error": it["error"],
                "expected_sha256": it["expected_sha256"],
                "actual_sha256": it["actual_sha256"],
                "size": int(it["size"]),
                "bytes_written": it["bytes_written"],
                "published_at": it["published_at"],
                "verified_at": it["verified_at"],
            }
            for it in items
        ],
    }
