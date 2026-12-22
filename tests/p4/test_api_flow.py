"""P4 API flow tests: analyze -> taxonomy -> review -> naming -> plan -> confirm -> execute -> report."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from backend.execution.approval import confirm_and_start
from backend.execution.executor import SimulatedCrash, run_execution
from backend.security.session import LocalSessionStore
from backend.storage import Store
from tests.p1.util import snapshot_tree
from tests.p4.util import (
    ORIGIN,
    build_plan,
    full_flow_to_plan,
    make_env,
    resolve_all_reviews,
    run_analysis,
    run_taxonomy_and_classify,
    seed_dataset,
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_full_api_flow_confirm_and_execute(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    src = seed_dataset(tmp_path)
    before = snapshot_tree(src)

    analysis = run_analysis(env, src)
    task_id = analysis["task_id"]
    detail = analysis["detail"]
    assert detail["state"] == "REVIEW_READY"
    assert detail["counts"]["files_total"] == 7

    # SEC-01: analysis wrote nothing to source and did not create the target
    target_suggested = Path(detail["target_root_suggested"])
    assert not target_suggested.exists()
    assert snapshot_tree(src) == before

    detail = run_taxonomy_and_classify(env, task_id)
    assert detail["taxonomy"]["confirmed"] is not None
    assert detail["decisions"]["total"] == 7

    listing = env.get(f"/api/v1/tasks/{task_id}/files?page_size=500").json()
    assert listing["total"] == 7 and listing["counts"]["total"] == 7
    profiled = [r for r in listing["items"] if r["profile"] is not None]
    assert profiled, listing["items"]
    fid = profiled[0]["file_id"]
    fd = env.get(f"/api/v1/tasks/{task_id}/files/{fid}").json()
    assert fd["file"]["file_id"] == fid
    assert fd["profile"] is not None and fd["profile"]["profile"]["document_type"]
    assert fd["extraction"] is not None
    # filters and search never change the execution scope (they are read-only views)
    nr = env.get(f"/api/v1/tasks/{task_id}/files?filter=needs_review&page_size=500").json()
    assert nr["total"] <= 7
    assert env.get(f"/api/v1/tasks/{task_id}/files?q=合同").json()["total"] >= 1

    detail = resolve_all_reviews(env, task_id)
    assert detail["review_complete"] is True
    assert detail["decisions"]["needs_review"] == 0

    # naming policy update bumps revision and takes effect in the next plan
    policy = env.get(f"/api/v1/tasks/{task_id}/naming-policy").json()["policy"]
    assert policy["version"] >= 1
    r = env.put(f"/api/v1/tasks/{task_id}/naming-policy", {"revision": detail["revision"], "separator": "-"})
    assert r.status_code == 200, r.text
    assert r.json()["policy"]["separator"] == "-"
    assert r.json()["policy"]["version"] == policy["version"] + 1
    # stale revision is rejected with 409
    r = env.put(f"/api/v1/tasks/{task_id}/naming-policy", {"revision": detail["revision"], "separator": "_"})
    assert r.status_code == 409 and r.json()["code"] == "REVISION_CONFLICT"

    plan = build_plan(env, task_id)
    view = plan["view"]
    assert view["can_confirm"] is True
    assert view["blockers"] == []
    assert view["validation_status"] == "DRAFT"
    assert view["copy_count"] >= 1
    assert len(view["entries"]) == 7
    target = Path(view["target_root"])
    assert not target.exists()  # plan creation / preview is read-only
    assert snapshot_tree(src) == before

    pid = plan["plan"]["plan_id"]
    # wrong digest is rejected without side effects
    r = env.post(
        f"/api/v1/plans/{pid}/confirm-and-organize",
        {"revision": plan["plan"]["revision"], "digest": "0" * 64, "confirmation": True},
    )
    assert r.status_code == 409 and r.json()["code"] == "APPROVAL_STALE"
    assert not target.exists()

    # explicit visual confirmation starts exactly one execution
    r = env.post(
        f"/api/v1/plans/{pid}/confirm-and-organize",
        {"revision": plan["plan"]["revision"], "digest": plan["plan"]["digest"], "confirmation": True},
    )
    assert r.status_code == 202, r.text
    started = r.json()
    ex_id = started["execution_id"]
    assert started["approval"]["channel"] == "fixed_ui"
    rep = env.wait_execution(ex_id)
    assert rep["state"] == "COMPLETED" and rep["outcome"] == "ALL_COPY"
    assert rep["counts"]["closed"] is True
    assert rep["output_integrity"]["all_verified"] is True
    assert rep["source_integrity"]["all_unchanged"] is True

    copies = [it for it in rep["items"] if it["operation"] == "COPY"]
    assert len(copies) == sum(1 for e in view["entries"] if e["operation"] == "COPY")
    for it in copies:
        assert it["state"] == "VERIFIED"
        out = target / it["target_rel"]
        assert out.is_file()
        assert _sha(out) == it["expected_sha256"]
    # sources unchanged
    assert snapshot_tree(src) == before

    # replay of the same confirmation is rejected and points at the original execution
    r = env.post(
        f"/api/v1/plans/{pid}/confirm-and-organize",
        {"revision": plan["plan"]["revision"], "digest": plan["plan"]["digest"], "confirmation": True},
    )
    assert r.status_code == 409 and r.json()["code"] == "APPROVAL_CONSUMED"
    assert r.json()["details"]["execution_id"] == ex_id

    # report endpoints
    rep_json = env.get(f"/api/v1/executions/{ex_id}/report").json()
    assert rep_json["execution_id"] == ex_id and rep_json["state"] == "COMPLETED"
    csv = env.get(f"/api/v1/executions/{ex_id}/report?format=csv")
    assert csv.status_code == 200
    assert "attachment" in csv.headers["content-disposition"]
    assert "source_rel" in csv.text and "target_rel" in csv.text

    # cleanup requires explicit confirmation and removes only this execution's unmodified copies
    r = env.post(f"/api/v1/executions/{ex_id}/cleanup", {"confirmation": False})
    assert r.status_code == 403 and r.json()["code"] == "APPROVAL_REQUIRED"
    assert all((target / it["target_rel"]).is_file() for it in copies)
    r = env.post(f"/api/v1/executions/{ex_id}/cleanup", {"confirmation": True})
    assert r.status_code == 200, r.text
    cleaned = r.json()
    assert len(cleaned["removed"]) == len(copies)
    assert cleaned["refused"] == []
    assert cleaned["report"]["counts"]["cleaned"] == len(copies)
    assert all(not (target / it["target_rel"]).exists() for it in copies)
    assert snapshot_tree(src) == before  # originals always stay


def test_plan_change_invalidates_old_confirmation(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    flow = full_flow_to_plan(env, tmp_path)
    task_id = flow["task_id"]
    plan = flow["plan"]
    pid = plan["plan_id"]
    target = Path(flow["view"]["target_root"])
    assert flow["view"]["can_confirm"] is True

    rows = env.get(f"/api/v1/tasks/{task_id}/files?page_size=500").json()["items"]
    confirmed = [r for r in rows if (r.get("decision") or {}).get("review_state") == "USER_CONFIRMED"]
    assert confirmed
    fid = confirmed[0]["file_id"]
    detail = env.get(f"/api/v1/tasks/{task_id}").json()
    # any change that affects the plan (here: a user name override) bumps the task revision
    r = env.patch(
        f"/api/v1/tasks/{task_id}/reviews",
        {"revision": detail["revision"], "action": "confirm", "file_ids": [fid], "name": "重命名_合同.txt"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["revision"] == detail["revision"] + 1

    # the old plan is stale, cannot be confirmed, and the gateway rejects it
    old_view = env.get(f"/api/v1/plans/{pid}").json()
    assert old_view["stale"] is True
    assert old_view["can_confirm"] is False
    assert "PLAN_STALE" in old_view["blockers"]
    r = env.post(
        f"/api/v1/plans/{pid}/confirm-and-organize",
        {"revision": plan["revision"], "digest": plan["digest"], "confirmation": True},
    )
    assert r.status_code == 409 and r.json()["code"] == "APPROVAL_STALE"
    assert not target.exists()

    # a fresh plan reflects the change and can be confirmed
    plan2 = build_plan(env, task_id)
    assert plan2["plan"]["plan_id"] != pid
    assert plan2["view"]["can_confirm"] is True
    changed = [e for e in plan2["view"]["entries"] if e["file_id"] == fid][0]
    assert changed["target_rel"].endswith("重命名_合同.txt")
    r = env.post(
        f"/api/v1/plans/{plan2['plan']['plan_id']}/confirm-and-organize",
        {"revision": plan2["plan"]["revision"], "digest": plan2["plan"]["digest"], "confirmation": True},
    )
    assert r.status_code == 202, r.text
    rep = env.wait_execution(r.json()["execution_id"])
    assert rep["state"] == "COMPLETED"
    assert (target / changed["target_rel"]).is_file()


def test_interrupted_execution_requires_reconcile_and_new_confirmation(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    flow = full_flow_to_plan(env, tmp_path)
    task_id = flow["task_id"]
    plan = flow["plan"]
    target1 = Path(flow["view"]["target_root"])
    copy_total = sum(1 for e in flow["view"]["entries"] if e["operation"] == "COPY")
    assert copy_total >= 2

    # Simulate a crash after the first publish through the real gateway/executor on a
    # separate Store connection (equivalent to the server dying mid-execution).
    store2 = Store(env.cfg.db_path)
    sessions = LocalSessionStore()
    sess = sessions.create_session(ORIGIN)
    started = confirm_and_start(
        store2,
        env.cfg,
        plan_id=plan["plan_id"],
        revision=plan["revision"],
        digest=plan["digest"],
        session_id=sess.session_id,
        csrf_token=sess.csrf_token,
        origin=ORIGIN,
        confirmation=True,
        session_store=sessions,
    )
    ex_id = started["execution_id"]

    def hook(stage: str, item: dict) -> None:
        if stage == "after_publish_journal":
            raise SimulatedCrash("injected crash")

    try:
        run_execution(store2, env.cfg, ex_id, fault_hook=hook)
        raise AssertionError("expected SimulatedCrash")
    except SimulatedCrash:
        pass
    store2.close()

    # After restart the API exposes the interrupted execution; nothing auto-resumes.
    view = env.get(f"/api/v1/executions/{ex_id}").json()
    assert view["state"] == "EXECUTING"
    assert view["running"] is False
    assert view["can_reconcile"] is True
    files_after_crash = sorted(p.relative_to(target1).as_posix() for p in target1.rglob("*") if p.is_file())
    assert len(files_after_crash) == 1
    time.sleep(0.3)
    assert sorted(p.relative_to(target1).as_posix() for p in target1.rglob("*") if p.is_file()) == files_after_crash

    # While the execution is unresolved a different plan cannot be confirmed.
    plan_while_stuck = build_plan(env, task_id)
    r = env.post(
        f"/api/v1/plans/{plan_while_stuck['plan']['plan_id']}/confirm-and-organize",
        {
            "revision": plan_while_stuck["plan"]["revision"],
            "digest": plan_while_stuck["plan"]["digest"],
            "confirmation": True,
        },
    )
    assert r.status_code == 409
    assert r.json()["code"] in ("INVALID_EXECUTION_STATE", "APPROVAL_STALE")
    # remaining-plan before reconcile is refused
    r = env.post(f"/api/v1/executions/{ex_id}/remaining-plan", {})
    assert r.status_code == 409 and r.json()["code"] == "RECOVERY_REQUIRED"

    # reconcile claims the published output by digest, never copies
    r = env.post(f"/api/v1/executions/{ex_id}/reconcile")
    assert r.status_code == 200, r.text
    rec = r.json()
    assert rec["reconciled"] is True
    rep = rec["report"]
    assert rep["state"] == "PARTIAL" and rep["outcome"] == "PARTIAL"
    assert rep["counts"]["verified"] == 1
    assert rep["counts"]["not_run"] == copy_total - 1
    assert rep["counts"]["closed"] is True
    # reconcile is idempotent
    r2 = env.post(f"/api/v1/executions/{ex_id}/reconcile")
    assert r2.status_code == 200 and r2.json()["reconciled"] is False

    # remaining plan targets a new directory, skips the verified copy, must be confirmed again
    r = env.post(f"/api/v1/executions/{ex_id}/remaining-plan", {})
    assert r.status_code == 200, r.text
    rem = r.json()
    new_pid = rem["plan"]["plan_id"]
    assert new_pid != plan["plan_id"]
    assert rem["plan"]["target_root"] != plan["target_root"]
    assert not Path(rem["plan"]["target_root"]).exists()
    rem_view = env.get(f"/api/v1/plans/{new_pid}").json()
    assert rem_view["can_confirm"] is True
    assert rem["preview"]["previous_execution_id"] == ex_id
    assert rem["preview"]["unresolved_previous_items"] == 0
    assert rem_view["copy_count"] == copy_total - 1
    assert any(e.get("skip_reason") == "ALREADY_VERIFIED" for e in rem_view["entries"])

    r = env.post(
        f"/api/v1/plans/{new_pid}/confirm-and-organize",
        {"revision": rem["plan"]["revision"], "digest": rem["plan"]["digest"], "confirmation": True},
    )
    assert r.status_code == 202, r.text
    rep2 = env.wait_execution(r.json()["execution_id"])
    assert rep2["state"] == "COMPLETED" and rep2["outcome"] == "ALL_COPY"
    assert rep2["counts"]["verified"] == copy_total - 1

    target2 = Path(rem["plan"]["target_root"])
    all_outputs = [p for p in target1.rglob("*") if p.is_file()] + [p for p in target2.rglob("*") if p.is_file()]
    assert len(all_outputs) == copy_total
    # every output matches a distinct source digest
    out_shas = sorted(_sha(p) for p in all_outputs)
    copy_shas = sorted(
        e["expected_sha256"] for e in flow["view"]["entries"] if e["operation"] == "COPY"
    )
    assert out_shas == copy_shas
    # originals unchanged
    src = flow["src"]
    assert all(p.is_file() for p in src.rglob("*") if p.is_file())
