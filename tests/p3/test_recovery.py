"""P3 recovery: SEC-11 crash points, T-17 partial completion, no auto-resume, remaining plan."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from backend.classification.errors import ClassificationError
from backend.execution.approval import confirm_and_start
from backend.execution.errors import ExecutionError
from backend.execution.executor import (
    SimulatedCrash,
    execution_report,
    reconcile_execution,
    remaining_plan,
    run_execution,
)
from tests.p1.util import snapshot_tree
from tests.p3.util import DEFAULT_FILES, build_env


def _target_files(root: Path) -> list[str]:
    out = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            out.append(str((Path(dirpath) / name).relative_to(root)))
    return sorted(out)


def _crash_hook(stage_name: str, *, on_nth: int = 1):
    state = {"n": 0}

    def hook(stage: str, item: dict) -> None:
        if stage == stage_name:
            state["n"] += 1
            if state["n"] == on_nth:
                raise SimulatedCrash(f"simulated crash at {stage} for {item['source_rel']}")

    return hook


def _confirm_plan(env, plan: dict) -> dict:
    return confirm_and_start(
        env.store, env.cfg, plan_id=plan["plan_id"], revision=plan["revision"], digest=plan["digest"],
        session_id=env.session.session_id, csrf_token=env.session.csrf_token, origin=env.origin,
        confirmation=True, session_store=env.sessions,
    )


def _items_by_state(env, eid: str) -> dict[str, str]:
    return {it["source_rel"]: it["state"] for it in env.store.list_execution_items(eid)}


@pytest.mark.parametrize("stage", ["before_copy", "after_temp", "before_publish"])
def test_crash_before_publish_leaves_no_output_and_remaining_plan_copies_all(tmp_path, stage) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    src_before = snapshot_tree(env.task.src)
    claimed = env.confirm()
    eid = claimed["execution_id"]
    target = Path(env.plan["target_root"])

    with pytest.raises(SimulatedCrash):
        run_execution(env.store, env.cfg, eid, fault_hook=_crash_hook(stage))
    ex = env.store.get_execution(eid)
    assert ex["state"] == "EXECUTING" and ex["finished_at"] is None
    # nothing was published; at most our own temp file exists
    files = _target_files(target)
    assert files == [] or all(n.startswith(".sfo-tmp-") for n in files)
    assert snapshot_tree(env.task.src) == src_before

    # re-running the interrupted execution never auto-resumes
    with pytest.raises(ExecutionError) as ei:
        run_execution(env.store, env.cfg, eid)
    assert ei.value.code == "RECOVERY_REQUIRED"
    with pytest.raises(ExecutionError) as ei:
        remaining_plan(env.store, env.cfg, eid)
    assert ei.value.code == "RECOVERY_REQUIRED"

    out = reconcile_execution(env.store, env.cfg, eid)
    assert out["reconciled"] is True
    rep = out["report"]
    assert rep["state"] == "FAILED" and rep["error"] == "INTERRUPTED"
    assert rep["counts"]["verified"] == 0 and rep["counts"]["not_run"] == 3 and rep["counts"]["closed"] is True
    assert all(v == "NOT_RUN" for v in _items_by_state(env, eid).values())
    assert _target_files(target) == []  # owned temp cleaned during reconcile, nothing published
    assert env.store.get_task(env.task_id)["state"] == "FAILED"
    # reconcile is idempotent and never copies
    again = reconcile_execution(env.store, env.cfg, eid)
    assert again["reconciled"] is False and again["report"]["state"] == "FAILED"
    assert _target_files(target) == []

    # remaining plan: all three still COPY, into a new non-existing root; needs new confirmation
    rem = remaining_plan(env.store, env.cfg, eid)
    rplan = rem["plan"]
    assert rplan["validation_status"] == "DRAFT"
    assert rem["preview"]["copy_count"] == 3 and rem["preview"]["skip_count"] == 0
    assert rplan["target_root"] != str(target) and not os.path.lexists(rplan["target_root"])
    claimed2 = _confirm_plan(env, rplan)
    rep2 = run_execution(env.store, env.cfg, claimed2["execution_id"])
    assert rep2["state"] == "COMPLETED" and rep2["counts"]["verified"] == 3 and rep2["counts"]["closed"] is True
    assert len(_target_files(Path(rplan["target_root"]))) == 3
    assert snapshot_tree(env.task.src) == src_before


@pytest.mark.parametrize("stage", ["after_publish", "after_publish_journal"])
def test_crash_after_publish_claims_verified_and_remaining_plan_skips_it(tmp_path, stage) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    src_before = snapshot_tree(env.task.src)
    claimed = env.confirm()
    eid = claimed["execution_id"]
    target = Path(env.plan["target_root"])

    with pytest.raises(SimulatedCrash):
        run_execution(env.store, env.cfg, eid, fault_hook=_crash_hook(stage))
    files = _target_files(target)
    assert len(files) == 1  # the first item was published before the crash
    published = files[0]
    before_bytes = (target / published).read_bytes()
    before_stat = (target / published).stat()

    out = reconcile_execution(env.store, env.cfg, eid)
    rep = out["report"]
    assert rep["state"] == "PARTIAL" and rep["error"] == "INTERRUPTED"
    assert rep["counts"]["verified"] == 1 and rep["counts"]["not_run"] == 2 and rep["counts"]["closed"] is True
    by_state = _items_by_state(env, eid)
    assert sorted(by_state.values()) == ["NOT_RUN", "NOT_RUN", "VERIFIED"]
    # the published output is claimed by digest, not rewritten
    assert (target / published).read_bytes() == before_bytes
    assert (target / published).stat().st_ino == before_stat.st_ino
    assert len(_target_files(target)) == 1
    assert env.store.get_task(env.task_id)["state"] == "PARTIAL"
    assert snapshot_tree(env.task.src) == src_before

    rem = remaining_plan(env.store, env.cfg, eid)
    rplan = rem["plan"]
    assert rplan["validation_status"] == "DRAFT"
    assert rem["preview"]["copy_count"] == 2 and rem["preview"]["skip_by_reason"] == {"ALREADY_VERIFIED": 1}
    assert rplan["target_root"] != str(target)
    claimed2 = _confirm_plan(env, rplan)
    rep2 = run_execution(env.store, env.cfg, claimed2["execution_id"])
    assert rep2["state"] == "COMPLETED" and rep2["counts"]["verified"] == 2
    # closed total across both executions: 3 unique outputs, sources unchanged
    all_files = _target_files(target) + _target_files(Path(rplan["target_root"]))
    assert len(all_files) == 3 and len(set(all_files)) == 3
    assert (target / published).read_bytes() == before_bytes
    assert snapshot_tree(env.task.src) == src_before


def test_crash_after_verify_reconciles_as_partial_without_recopying(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    claimed = env.confirm()
    eid = claimed["execution_id"]
    with pytest.raises(SimulatedCrash):
        run_execution(env.store, env.cfg, eid, fault_hook=_crash_hook("after_verify"))
    target = Path(env.plan["target_root"])
    assert len(_target_files(target)) == 1
    rep = reconcile_execution(env.store, env.cfg, eid)["report"]
    assert rep["state"] == "PARTIAL" and rep["counts"]["verified"] == 1 and rep["counts"]["not_run"] == 2
    by_state = _items_by_state(env, eid)
    assert sorted(by_state.values()) == ["NOT_RUN", "NOT_RUN", "VERIFIED"]
    assert rep["counts"]["closed"] is True
    assert len(_target_files(target)) == 1


def test_crash_then_tampered_target_is_recovery_required_and_blocks_remaining_plan(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    claimed = env.confirm()
    eid = claimed["execution_id"]
    with pytest.raises(SimulatedCrash):
        run_execution(env.store, env.cfg, eid, fault_hook=_crash_hook("after_publish"))
    target = Path(env.plan["target_root"])
    published = _target_files(target)[0]
    (target / published).write_bytes(b"TAMPERED AFTER PUBLISH")
    tampered_bytes = (target / published).read_bytes()

    rep = reconcile_execution(env.store, env.cfg, eid)["report"]
    assert rep["state"] == "FAILED" and rep["error"] == "RECOVERY_REQUIRED" and rep["recovery_required"] is True
    assert rep["counts"]["recovery_required"] == 1 and rep["counts"]["verified"] == 0
    assert rep["counts"]["closed"] is True
    assert any(it["state"] == "RECOVERY_REQUIRED" and "TARGET_DIGEST_MISMATCH" in (it["error"] or "") for it in rep["items"])
    # never overwritten or deleted
    assert (target / published).read_bytes() == tampered_bytes
    assert env.store.get_task(env.task_id)["state"] == "FAILED"

    rem = remaining_plan(env.store, env.cfg, eid)
    rplan = rem["plan"]
    assert rplan["validation_status"] == "INVALID"
    assert rem["preview"]["skip_by_reason"].get("PREVIOUS_ATTEMPT_UNRESOLVED") == 1
    assert rem["preview"]["copy_count"] == 2
    assert rem["preview"]["outcome"] == "PARTIAL"
    with pytest.raises(ExecutionError) as ei:
        _confirm_plan(env, rplan)
    assert ei.value.code == "UNRESOLVED_REVIEW"
    assert (target / published).read_bytes() == tampered_bytes


def test_queued_execution_interrupted_before_start_and_remaining_plan_validation(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    src_before = snapshot_tree(env.task.src)
    claimed = env.confirm()
    eid = claimed["execution_id"]
    rep = reconcile_execution(env.store, env.cfg, eid)["report"]
    assert rep["state"] == "FAILED" and rep["error"] == "INTERRUPTED_BEFORE_START"
    assert rep["counts"]["not_run"] == 3 and rep["counts"]["closed"] is True
    assert not os.path.lexists(env.plan["target_root"])
    assert snapshot_tree(env.task.src) == src_before

    # existing target for the remaining plan is rejected (read-only)
    existing = tmp_path / "already_there"
    existing.mkdir()
    with pytest.raises(ClassificationError) as ei:
        remaining_plan(env.store, env.cfg, eid, target_root=str(existing))
    assert ei.value.code == "TARGET_EXISTS"
    assert list(existing.iterdir()) == []
    # default remaining plan target is a new sibling directory and is not created
    rem = remaining_plan(env.store, env.cfg, eid)
    assert rem["plan"]["target_root"] == str(tmp_path / "src_organized")
    assert not os.path.lexists(rem["plan"]["target_root"])
    assert rem["preview"]["copy_count"] == 3


def test_published_journal_but_target_missing_requires_recovery(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    claimed = env.confirm()
    eid = claimed["execution_id"]
    with pytest.raises(SimulatedCrash):
        run_execution(env.store, env.cfg, eid, fault_hook=_crash_hook("after_publish_journal"))
    target = Path(env.plan["target_root"])
    published = _target_files(target)[0]
    (target / published).unlink()  # simulate external removal after publish was journaled
    rep = reconcile_execution(env.store, env.cfg, eid)["report"]
    assert rep["state"] == "FAILED" and rep["error"] == "RECOVERY_REQUIRED" and rep["recovery_required"] is True
    assert any("PUBLISHED_TARGET_MISSING" in (it["error"] or "") for it in rep["items"])
    assert rep["counts"]["recovery_required"] == 1 and rep["counts"]["closed"] is True
    rem = remaining_plan(env.store, env.cfg, eid)
    assert rem["plan"]["validation_status"] == "INVALID"
    assert rem["preview"]["skip_by_reason"].get("PREVIOUS_ATTEMPT_UNRESOLVED") == 1


def test_published_journal_but_target_missing_requires_recovery(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    claimed = env.confirm()
    eid = claimed["execution_id"]
    with pytest.raises(SimulatedCrash):
        run_execution(env.store, env.cfg, eid, fault_hook=_crash_hook("after_publish_journal"))
    target = Path(env.plan["target_root"])
    published = _target_files(target)[0]
    (target / published).unlink()  # simulate external removal after publish was journaled
    rep = reconcile_execution(env.store, env.cfg, eid)["report"]
    assert rep["state"] == "FAILED" and rep["error"] == "RECOVERY_REQUIRED" and rep["recovery_required"] is True
    assert any("PUBLISHED_TARGET_MISSING" in (it["error"] or "") for it in rep["items"])
    assert rep["counts"]["recovery_required"] == 1 and rep["counts"]["closed"] is True
    rem = remaining_plan(env.store, env.cfg, eid)
    assert rem["plan"]["validation_status"] == "INVALID"
    assert rem["preview"]["skip_by_reason"].get("PREVIOUS_ATTEMPT_UNRESOLVED") == 1
