"""P3 executor: T-15 full copy, T-20 no-operation, cancel, report, CLI read-only (SEC-01)."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from backend.classification.review import review_file
from backend.cli.main import build_parser, main as cli_main
from backend.execution.approval import confirm_and_start
from backend.execution.errors import ExecutionError
from backend.execution.executor import (
    execution_report,
    reconcile_execution,
    remaining_plan,
    run_execution,
)
from backend.planning.plan import build_plan_draft
from tests.p1.util import snapshot_tree
from tests.p3.util import DEFAULT_FILES, build_env, contract_profile


def _target_files(root: Path) -> list[str]:
    out = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            out.append(str((Path(dirpath) / name).relative_to(root)))
    return sorted(out)


def test_t15_full_copy_originals_unchanged_and_report_closed(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    src_before = snapshot_tree(env.task.src)
    target = Path(env.plan["target_root"])
    assert not os.path.lexists(target)

    claimed = env.confirm()
    eid = claimed["execution_id"]
    assert not os.path.lexists(target)  # approval alone creates nothing

    rep = run_execution(env.store, env.cfg, eid)
    assert rep["state"] == "COMPLETED" and rep["outcome"] == "ALL_COPY"
    c = rep["counts"]
    assert c["files_total"] == 3 and c["copy_planned"] == 3 and c["skip_total"] == 0
    assert c["verified"] == 3 and c["failed"] == 0 and c["not_run"] == 0 and c["closed"] is True
    assert rep["bytes_written"] == rep["bytes_planned"] == sum(it["size"] for it in rep["items"])
    assert rep["source_integrity"]["all_unchanged"] is True and rep["source_integrity"]["checked"] == 3
    assert rep["output_integrity"]["all_verified"] is True and rep["output_integrity"]["checked"] == 3
    assert rep["approval"]["consumed_by_execution_id"] == eid

    # every planned COPY exists with the planned digest; no temp files or extra files remain
    expected = {}
    for it in rep["items"]:
        assert it["state"] == "VERIFIED" and it["actual_sha256"] == it["expected_sha256"]
        assert it["bytes_written"] > 0
        p = target / it["target_rel"]
        data = p.read_bytes()
        assert hashlib.sha256(data).hexdigest() == it["expected_sha256"]
        expected[it["target_rel"]] = it["expected_sha256"]
    assert sorted(expected) == _target_files(target)
    assert not any(n.startswith(".sfo-tmp-") for n in os.listdir(target))

    # originals: same paths, same bytes, same mtimes, nothing removed or added
    assert snapshot_tree(env.task.src) == src_before

    # execution + task state
    ex = env.store.get_execution(eid)
    assert ex["state"] == "COMPLETED" and ex["bytes_written"] == rep["bytes_planned"]
    task = env.store.get_task(env.task_id)
    assert task["state"] == "COMPLETED" and task["phase"] == "ORGANIZE"
    items = env.store.list_execution_items(eid)
    assert all(it["state"] == "VERIFIED" and it["verified_at"] and it["published_at"] for it in items)
    # approval audit trail
    actions = [r["action"] for r in env.store.list_reviews(env.task_id)]
    assert "APPROVAL_CONFIRMED" in actions
    # report is stable and recomputable
    assert execution_report(env.store, eid)["counts"] == c


def test_t15_duplicate_content_and_unicode_names_both_copied(tmp_path) -> None:
    files = {
        "合同/设备采购合同.docx": contract_profile(),
        "重复/设备采购合同副本.docx": contract_profile(),
        "会议/项目启动会.docx": DEFAULT_FILES["会议/项目启动会.docx"],
    }
    env = build_env(tmp_path, files)
    # the two contract files share content in this fixture (same seeded bytes only if same content passed)
    src_before = snapshot_tree(env.task.src)
    claimed = env.confirm()
    rep = run_execution(env.store, env.cfg, claimed["execution_id"])
    assert rep["state"] == "COMPLETED" and rep["counts"]["verified"] == 3 and rep["counts"]["closed"] is True
    targets = sorted(it["target_rel"] for it in rep["items"])
    assert len(set(targets)) == 3
    # both contract copies exist and match their own source digests
    contract_targets = [t for t in targets if "合同" in t]
    assert len(contract_targets) == 2
    for it in rep["items"]:
        p = Path(env.plan["target_root"]) / it["target_rel"]
        assert hashlib.sha256(p.read_bytes()).hexdigest() == it["expected_sha256"]
    assert snapshot_tree(env.task.src) == src_before


def test_t20_no_operation_plan_completes_without_creating_target(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    # user skips every file explicitly -> plan with zero COPY, still DRAFT
    for rel in DEFAULT_FILES:
        cur = env.store.get_task(env.task_id)["revision"]
        review_file(env.store, env.cfg, env.task_id, env.task.fid(rel), expected_revision=cur, action="skip")
    out = build_plan_draft(env.store, env.cfg, env.task_id)
    plan = out["plan"]
    assert plan["validation_status"] == "DRAFT"
    assert out["preview"]["copy_count"] == 0 and out["preview"]["outcome"] == "NO_OPERATION"
    assert not os.path.lexists(plan["target_root"])
    src_before = snapshot_tree(env.task.src)
    siblings_before = sorted(p.name for p in tmp_path.iterdir())

    claimed = confirm_and_start(
        env.store, env.cfg, plan_id=plan["plan_id"], revision=plan["revision"], digest=plan["digest"],
        session_id=env.session.session_id, csrf_token=env.session.csrf_token, origin=env.origin,
        confirmation=True, session_store=env.sessions,
    )
    rep = run_execution(env.store, env.cfg, claimed["execution_id"])
    assert rep["state"] == "COMPLETED" and rep["outcome"] == "NO_OPERATION"
    assert rep["counts"]["copy_planned"] == 0 and rep["counts"]["verified"] == 0
    assert rep["counts"]["skip_total"] == 3 and rep["counts"]["skip_by_reason"] == {"USER_SKIPPED": 3}
    assert rep["counts"]["closed"] is True and rep["bytes_written"] == 0
    assert not os.path.lexists(plan["target_root"])
    assert snapshot_tree(env.task.src) == src_before
    assert sorted(p.name for p in tmp_path.iterdir()) == siblings_before
    assert env.store.get_task(env.task_id)["state"] == "COMPLETED"


def test_cancel_before_start_creates_nothing(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    src_before = snapshot_tree(env.task.src)
    claimed = env.confirm()
    env.store.request_cancel_execution(claimed["execution_id"])
    rep = run_execution(env.store, env.cfg, claimed["execution_id"])
    assert rep["state"] == "CANCELLED" and rep["outcome"] == "CANCELLED"
    assert rep["counts"]["verified"] == 0 and rep["counts"]["not_run"] == 3 and rep["counts"]["closed"] is True
    assert not os.path.lexists(env.plan["target_root"])
    assert snapshot_tree(env.task.src) == src_before
    assert env.store.get_task(env.task_id)["state"] == "CANCELLED"


def test_cancel_between_items_keeps_verified_and_remaining_plan_requires_new_confirmation(tmp_path) -> None:
    env = build_env(tmp_path, DEFAULT_FILES)
    src_before = snapshot_tree(env.task.src)
    claimed = env.confirm()
    eid = claimed["execution_id"]
    calls = {"n": 0}

    def hook(stage: str, item: dict) -> None:
        if stage == "after_verify":
            calls["n"] += 1
            env.store.request_cancel_execution(eid)

    rep = run_execution(env.store, env.cfg, eid, fault_hook=hook)
    assert rep["state"] == "CANCELLED" and rep["outcome"] == "CANCELLED"
    assert rep["counts"]["verified"] == 1 and rep["counts"]["not_run"] == 2
    assert rep["counts"]["closed"] is True
    target = Path(env.plan["target_root"])
    assert len(_target_files(target)) == 1
    assert snapshot_tree(env.task.src) == src_before

    # remaining plan: verified one skipped ALREADY_VERIFIED, two COPY into a new non-existing root
    rem = remaining_plan(env.store, env.cfg, eid)
    rplan = rem["plan"]
    assert rplan["validation_status"] == "DRAFT" and rplan["digest"] != env.plan["digest"]
    assert rem["preview"]["copy_count"] == 2 and rem["preview"]["skip_count"] == 1
    assert rem["preview"]["skip_by_reason"] == {"ALREADY_VERIFIED": 1}
    assert rplan["target_root"] != str(target) and not os.path.lexists(rplan["target_root"])
    # remaining plan must be confirmed again; old execution cannot be resumed
    with pytest.raises(ExecutionError) as ei:
        run_execution(env.store, env.cfg, eid)
    assert ei.value.code == "INVALID_EXECUTION_STATE"
    claimed2 = confirm_and_start(
        env.store, env.cfg, plan_id=rplan["plan_id"], revision=rplan["revision"], digest=rplan["digest"],
        session_id=env.session.session_id, csrf_token=env.session.csrf_token, origin=env.origin,
        confirmation=True, session_store=env.sessions,
    )
    rep2 = run_execution(env.store, env.cfg, claimed2["execution_id"])
    assert rep2["state"] == "COMPLETED" and rep2["counts"]["verified"] == 2 and rep2["counts"]["closed"] is True
    all_targets = _target_files(target) + _target_files(Path(rplan["target_root"]))
    assert len(all_targets) == 3 and len(set(all_targets)) == 3
    assert snapshot_tree(env.task.src) == src_before


def test_cli_is_read_only_and_has_no_execute_shortcuts(tmp_path, capsys) -> None:
    parser = build_parser()
    sub_actions = next(a for a in parser._actions if a.dest == "command")
    choices = set(sub_actions.choices)
    assert {"executions", "execution-report"} <= choices
    for forbidden in ("organize", "execute", "confirm", "approve", "run", "cleanup"):
        assert forbidden not in choices
    with pytest.raises(SystemExit):
        parser.parse_args(["plan", "--task", "x", "--yes"])
    with pytest.raises(SystemExit):
        parser.parse_args(["analyze", "--source", "/tmp/x", "--force"])
    with pytest.raises(SystemExit):
        parser.parse_args(["execution-report", "--execution-id", "x", "--auto-approve"])

    env = build_env(tmp_path, DEFAULT_FILES)
    claimed = env.confirm()
    rep = run_execution(env.store, env.cfg, claimed["execution_id"])
    conf = tmp_path / "cli_config.toml"
    conf.write_text(
        f'[app]\ndata_dir = "{env.cfg.data_dir}"\ncredentials_path = "{env.cfg.credentials_path}"\n', encoding="utf-8"
    )
    src_before = snapshot_tree(env.task.src)
    target_before = snapshot_tree(Path(env.plan["target_root"]))
    siblings_before = sorted(p.name for p in tmp_path.iterdir())

    rc = cli_main(["--config", str(conf), "executions", "--task", env.task_id, "--json"])
    assert rc == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["count"] == 1 and listed["executions"][0]["id"] == claimed["execution_id"]

    rc = cli_main(["--config", str(conf), "execution-report", "--execution-id", claimed["execution_id"], "--json"])
    assert rc == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["state"] == "COMPLETED" and shown["counts"]["verified"] == 3 and shown["counts"]["closed"] is True

    rc = cli_main(["--config", str(conf), "plan-show", "--plan-id", env.plan["plan_id"], "--json"])
    assert rc == 0
    capsys.readouterr()

    rc = cli_main(["--config", str(conf), "execution-report", "--execution-id", "nope", "--json"])
    assert rc == 2
    err = json.loads(capsys.readouterr().out)
    assert err["code"] == "EXECUTION_NOT_FOUND"

    # read-only commands changed nothing on disk
    assert snapshot_tree(env.task.src) == src_before
    assert snapshot_tree(Path(env.plan["target_root"])) == target_before
    assert sorted(p.name for p in tmp_path.iterdir()) == siblings_before
