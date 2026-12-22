"""P3 approval gateway: session/CSRF/origin, staleness, single use, concurrency (SEC-02/04/05)."""
from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from backend.execution.approval import confirm_and_start
from backend.execution.errors import ExecutionError
from backend.execution.executor import run_execution
from backend.planning.plan import build_plan_draft
from backend.security.session import LocalSessionStore, SessionError, normalize_loopback_origin
from backend.storage import Store
from tests.p1.util import snapshot_tree
from tests.p3.util import DEFAULT_FILES, ORIGIN, build_env


def _expect(code: str, fn, *args, **kwargs):
    with pytest.raises(ExecutionError) as ei:
        fn(*args, **kwargs)
    assert ei.value.code == code, f"expected {code}, got {ei.value.code}: {ei.value.message}"
    return ei.value


def test_confirm_requires_valid_session_csrf_origin_and_explicit_confirmation(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    src_before = snapshot_tree(env.task.src)
    assert env.preview["copy_count"] == 3 and env.plan["validation_status"] == "DRAFT"

    _expect("APPROVAL_REQUIRED", env.confirm, confirmation=False)
    _expect("APPROVAL_REQUIRED", env.confirm, confirmation=None)
    _expect("APPROVAL_REQUIRED", env.confirm, session_id="unknown-session")
    _expect("APPROVAL_REQUIRED", env.confirm, session_id="", csrf_token="")
    _expect("CSRF_INVALID", env.confirm, csrf_token="wrong-token")
    _expect("ORIGIN_REJECTED", env.confirm, origin="http://evil.example.com")
    _expect("ORIGIN_REJECTED", env.confirm, origin="http://127.0.0.1:9999")  # different port than session origin
    _expect("ORIGIN_REJECTED", env.confirm, origin="https://127.0.0.1:8765")
    _expect("ORIGIN_REJECTED", env.confirm, origin="http://127.0.0.1:8765/path")

    # session validation itself is strict too
    with pytest.raises(SessionError) as ei:
        normalize_loopback_origin("http://example.com")
    assert ei.value.code == "ORIGIN_REJECTED"
    assert normalize_loopback_origin("http://localhost:8000/") == "http://localhost:8000"

    # nothing was approved, executed, written or created
    assert env.store.list_approvals(env.task_id) == []
    assert env.store.list_executions(env.task_id) == []
    assert not os.path.lexists(env.plan["target_root"])
    assert snapshot_tree(env.task.src) == src_before

    # expired session is rejected
    sessions = LocalSessionStore(clock=lambda: 1000.0)
    sess = sessions.create_session(ORIGIN, ttl_s=10)
    sessions._clock = lambda: 2000.0
    _expect(
        "APPROVAL_REQUIRED",
        env.confirm,
        session_id=sess.session_id,
        csrf_token=sess.csrf_token,
        session_store=sessions,
    )
    # non fixed-UI channel cannot create a session
    with pytest.raises(SessionError):
        LocalSessionStore().create_session(ORIGIN, channel="cli")


def test_confirm_rejects_stale_plan_digest_revision_and_invalid_plans(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    _expect("APPROVAL_STALE", env.confirm, digest="0" * 64)
    _expect("REVISION_CONFLICT", env.confirm, revision=env.plan["revision"] + 1)
    _expect("INVALID_SCHEMA", env.confirm, revision="abc")

    # changing review state bumps revision -> the old plan is stale
    from backend.classification.review import review_file

    fid = env.task.fid("杂项/说明.txt")
    rev = env.store.get_task(env.task_id)["revision"]
    review_file(env.store, env.cfg, env.task_id, fid, expected_revision=rev, action="skip")
    _expect("APPROVAL_STALE", env.confirm)
    # a fresh plan for the new revision is confirmable, the old one stays stale
    new_out = build_plan_draft(env.store, env.cfg, env.task_id, target_root=env.plan["target_root"])
    _expect("APPROVAL_STALE", env.confirm)  # still pointing at the old plan
    ok = confirm_and_start(
        env.store, env.cfg, plan_id=new_out["plan"]["plan_id"], revision=new_out["plan"]["revision"],
        digest=new_out["plan"]["digest"], session_id=env.session.session_id, csrf_token=env.session.csrf_token,
        origin=env.origin, confirmation=True, session_store=env.sessions,
    )
    assert ok["state"] == "QUEUED" and ok["counts"]["copy_count"] == 2

    # INVALID plan (unresolved review items) cannot be confirmed
    env2 = build_env(tmp_path / "invalid", DEFAULT_FILES, confirm_ordinary=False)
    assert env2.plan["validation_status"] == "INVALID"
    _expect("UNRESOLVED_REVIEW", env2.confirm)
    assert env2.store.list_approvals(env2.task_id) == []


def test_confirm_is_single_use_and_second_confirm_returns_consumed(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    first = env.confirm()
    assert first["state"] == "QUEUED"
    approval = env.store.get_approval_by_plan(env.plan["plan_id"])
    assert approval["consumed_at"] and approval["consumed_by_execution_id"] == first["execution_id"]
    assert approval["channel"] == "fixed_ui" and approval["session_id"] == env.session.session_id
    # confirmation itself must not create the target directory
    assert not os.path.lexists(env.plan["target_root"])

    rep = run_execution(env.store, env.cfg, first["execution_id"])
    assert rep["state"] == "COMPLETED"

    # replaying the same confirmation is rejected and points at the existing execution
    err = _expect("APPROVAL_CONSUMED", env.confirm)
    assert err.details["execution_id"] == first["execution_id"]
    assert len(env.store.list_executions(env.task_id)) == 1
    assert len(env.store.list_approvals(env.task_id)) == 1

    # re-running a finished execution is refused, never copies twice
    _expect("INVALID_EXECUTION_STATE", run_execution, env.store, env.cfg, first["execution_id"])
    # approval audit recorded
    actions = [r["action"] for r in env.store.list_reviews(env.task_id)]
    assert actions.count("APPROVAL_CONFIRMED") == 1


def test_concurrent_confirm_starts_at_most_one_execution(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    results: list[object] = []
    barrier = threading.Barrier(4)
    lock = threading.Lock()

    def worker() -> None:
        store = Store(env.cfg.db_path)
        try:
            barrier.wait(timeout=5)
            try:
                res = confirm_and_start(
                    store, env.cfg, plan_id=env.plan["plan_id"], revision=env.plan["revision"],
                    digest=env.plan["digest"], session_id=env.session.session_id,
                    csrf_token=env.session.csrf_token, origin=env.origin, confirmation=True,
                    session_store=env.sessions,
                )
                with lock:
                    results.append(("ok", res["execution_id"]))
            except ExecutionError as exc:
                with lock:
                    results.append(("err", exc.code))
        finally:
            store.close()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=15)

    oks = [r for r in results if r[0] == "ok"]
    errs = [r for r in results if r[0] == "err"]
    assert len(oks) == 1, results
    assert len(errs) == 3 and all(code == "APPROVAL_CONSUMED" for _, code in errs)
    assert len(env.store.list_executions(env.task_id)) == 1
    assert len(env.store.list_approvals(env.task_id)) == 1
    assert not os.path.lexists(env.plan["target_root"])


def test_executor_requires_consumed_approval_bound_to_this_execution(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    _expect("EXECUTION_NOT_FOUND", run_execution, env.store, env.cfg, "nope")
    claimed = env.confirm()
    eid = claimed["execution_id"]
    approval = env.store.get_approval_by_plan(env.plan["plan_id"])

    # wrong binding: approval points at another execution
    env.store.conn.execute("UPDATE approvals SET consumed_by_execution_id = 'other' WHERE id = ?", (approval["id"],))
    env.store.conn.commit()
    _expect("APPROVAL_REQUIRED", run_execution, env.store, env.cfg, eid)
    assert not os.path.lexists(env.plan["target_root"])

    # unconsumed approval is rejected
    env.store.conn.execute(
        "UPDATE approvals SET consumed_by_execution_id = ?, consumed_at = NULL WHERE id = ?",
        (eid, approval["id"]),
    )
    env.store.conn.commit()
    _expect("APPROVAL_REQUIRED", run_execution, env.store, env.cfg, eid)

    # restore, then tamper with the frozen plan digest
    env.store.conn.execute(
        "UPDATE approvals SET consumed_at = ?, consumed_by_execution_id = ? WHERE id = ?",
        (approval["consumed_at"], eid, approval["id"]),
    )
    env.store.conn.commit()
    row = env.store.get_plan(env.plan["plan_id"])
    tampered = dict(row["plan"])
    tampered["target_root"] = tampered["target_root"] + "_tampered"
    env.store.conn.execute("UPDATE plans SET plan_json = ? WHERE id = ?", (__import__("json").dumps(tampered), row["id"]))
    env.store.conn.commit()
    _expect("APPROVAL_STALE", run_execution, env.store, env.cfg, eid)
    assert not os.path.lexists(env.plan["target_root"])
    assert not os.path.lexists(tampered["target_root"])


def test_target_preflight_errors_are_rejected_without_side_effects(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    target = env.plan["target_root"]
    # target already exists
    os.makedirs(target)
    _expect("TARGET_EXISTS", env.confirm)
    assert env.store.list_executions(env.task_id) == []

    # nested inside source (build a raw plan bypassing plan validation? plan builder rejects; check preflight via confirm)
    from backend.planning.plan import canonical_plan_digest
    from backend.domain.models import new_id

    def _insert_custom_plan(target_root: str) -> dict:
        cur = env.store.get_task(env.task_id)
        row = env.store.get_plan(env.plan["plan_id"])
        p = dict(row["plan"])
        p["plan_id"] = new_id()
        p["target_root"] = target_root
        p["revision"] = int(cur["revision"])
        p["digest"] = canonical_plan_digest(p)
        env.store.insert_plan(p)
        return p

    nested = _insert_custom_plan(str(env.task.src / "inside"))
    _expect("PATH_OUT_OF_SCOPE", env.confirm, plan_id=nested["plan_id"], revision=nested["revision"], digest=nested["digest"])
    in_data = _insert_custom_plan(str(env.cfg.data_dir / "out"))
    _expect("PATH_OUT_OF_SCOPE", env.confirm, plan_id=in_data["plan_id"], revision=in_data["revision"], digest=in_data["digest"])
    missing_parent = _insert_custom_plan(str(tmp_path / "no_such_parent" / "out"))
    _expect("PATH_OUT_OF_SCOPE", env.confirm, plan_id=missing_parent["plan_id"], revision=missing_parent["revision"], digest=missing_parent["digest"])
    assert not os.path.lexists(nested["target_root"])
    assert not os.path.lexists(in_data["target_root"])
    assert not os.path.lexists(missing_parent["target_root"])
    assert env.store.list_executions(env.task_id) == []
