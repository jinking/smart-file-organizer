"""P3 acceptance verification: execution kernel on isolated temp directories.

Runs the real P2 analysis pipeline with a deterministic in-process provider
(no remote LLM/OCR calls), then exercises the P3 approval gateway + executor
on real files: full copy, no-operation plan, crash/recovery with a new
confirmation, and a source-tamper stop. Authorization uses the test-only
session fixture (LocalSessionStore) against the real gateway code path; the
production CLI has no confirm/execute command.

Writes artifacts/acceptance/<run_id>/ (p3_report.{json,md}, plan_*.json,
execution_report_*.json, dataset_manifest.json, snapshots/*.json).
Only synthetic fixtures are used; source files are never modified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.classification.classify import classify_task, decisions_with_files  # noqa: E402
from backend.classification.review import batch_confirm, review_file  # noqa: E402
from backend.classification.taxonomy import confirm_taxonomy, generate_taxonomy  # noqa: E402
from backend.config import load_config  # noqa: E402
from backend.domain.models import utc_now  # noqa: E402
from backend.execution.approval import confirm_and_start  # noqa: E402
from backend.execution.errors import ExecutionError  # noqa: E402
from backend.execution.executor import (  # noqa: E402
    SimulatedCrash,
    execution_report,
    reconcile_execution,
    remaining_plan,
    run_execution,
)
from backend.pipeline.analyze import analyze_task, create_task  # noqa: E402
from backend.planning.plan import build_plan_draft, canonical_plan_digest, validate_plan_schema  # noqa: E402
from backend.security.session import LocalSessionStore  # noqa: E402
from backend.storage import Store  # noqa: E402
from tests.p1.util import FIXTURES, snapshot_tree, write_file  # noqa: E402
from tests.p2.util import FakeP2Provider  # noqa: E402

ORIGIN = "http://127.0.0.1:8765"

FULL_DATASET: dict[str, Any] = {
    "合同/设备采购合同.docx": ("fixture", "contract_zh.docx"),
    "合同/维保服务合同.txt": (
        "text",
        "维保服务合同\n合同编号：HT-2026-002\n甲方：北京星河科技有限公司\n乙方：上海明远医疗设备有限公司\n"
        "服务内容：彩色多普勒超声诊断仪年度维护保养，服务期限 2026-12-01 至 2027-11-30。\n",
    ),
    "检测报告/超声诊断仪检测报告.txt": (
        "text",
        "产品检测报告\n检测编号：JC-2026-088\n产品型号：XH-9000\n检测结论：合格。\n",
    ),
    "会议纪要/项目启动会纪要.txt": (
        "text",
        "会议纪要\n时间：2026-12-01\n主题：医疗设备采购项目启动会\n参会：北京星河科技有限公司\n",
    ),
    "资质/营业执照.txt": ("text", "营业执照\n统一社会信用代码：91110108MA01ABCD1X\n名称：北京星河科技有限公司\n"),
    "未知/blob.xyz": ("binary", b"\x80\x81\xff\xfe\x00\x90" * 20),
    "Demo.app/Contents/info.txt": ("text", "bundle inner"),
}

RECOVERY_DATASET: dict[str, Any] = {
    "合同/设备采购合同.docx": ("fixture", "contract_zh.docx"),
    "合同/维保服务合同.txt": (
        "text",
        "维保服务合同\n合同编号：HT-2026-002\n甲方：北京星河科技有限公司\n乙方：上海明远医疗设备有限公司\n",
    ),
    "会议纪要/项目启动会纪要.txt": (
        "text",
        "会议纪要\n时间：2026-12-01\n主题：医疗设备采购项目启动会\n",
    ),
}

NOOP_DATASET: dict[str, Any] = {
    "说明/备注.txt": ("text", "这是一份普通的说明文本，没有业务属性。\n"),
}

TAMPER_DATASET: dict[str, Any] = {
    "合同/设备采购合同.docx": ("fixture", "contract_zh.docx"),
}


def _check(checks: list[dict[str, Any]], name: str, ok: bool, detail: Any) -> None:
    checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})


def _write_dataset(base: Path, spec: dict[str, Any]) -> Path:
    src = base / "dataset"
    src.mkdir(parents=True, exist_ok=True)
    for rel, (kind, payload) in spec.items():
        if kind == "fixture":
            dest = src / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes((FIXTURES / payload).read_bytes())
        elif kind == "text":
            write_file(src, rel, payload)
        else:
            write_file(src, rel, payload)
    return src


class _Provider(FakeP2Provider):
    """Deterministic provider used for the P2 steps of this P3 verification."""

    def __init__(self) -> None:
        super().__init__()
        self.profile_responder = self._profile

    @staticmethod
    def _profile(payload: dict[str, Any]) -> dict[str, Any]:
        from tests.p1.util import default_profile

        p = default_profile(payload)
        name = payload["metadata"]["original_name"]
        stem = Path(name).stem
        if "维保" in name:
            doc_type = "维保服务合同"
        elif "合同" in name:
            doc_type = "医疗设备采购合同"
        elif "检测报告" in name:
            doc_type = "产品检测报告"
        elif "会议纪要" in name:
            doc_type = "会议纪要"
        elif "营业执照" in name:
            doc_type = "营业执照"
        else:
            doc_type = "说明文档"
        p["document_type"] = doc_type
        if p.get("basis") == "CONTENT":
            p["title"] = stem
        return p


def _prepare_plan(
    base: Path, spec: dict[str, Any], *, goal: str = "整理医疗设备采购资料", skip_all: bool = False
) -> dict[str, Any]:
    base.mkdir(parents=True, exist_ok=True)
    cfg = load_config()
    cfg.data_dir = base / "appdata"
    cfg.credentials_path = base / "no-credentials.env"
    cfg.llm.model = "fake-p2-p3-verify"
    store = Store(cfg.db_path)
    src = _write_dataset(base, spec)
    prov = _Provider()
    task = create_task(store, cfg, src, goal=goal, consent_remote=True)
    an = analyze_task(store, cfg, task["id"], provider=prov, consent_remote=True)
    gen = generate_taxonomy(store, cfg, task["id"], provider=prov)
    cur = store.get_task(task["id"])["revision"]
    confirm_taxonomy(store, cfg, task["id"], expected_revision=cur, version=gen["taxonomy"]["version"])
    classify_task(store, cfg, task["id"], provider=prov)
    rows = decisions_with_files(store, task["id"])
    proposed = [r["file_id"] for r in rows if r["review_state"] == "PROPOSED"]
    if proposed and not skip_all:
        rev = store.get_task(task["id"])["revision"]
        batch_confirm(store, cfg, task["id"], proposed, expected_revision=rev)
    for r in decisions_with_files(store, task["id"]):
        if r["review_state"] in ("NEEDS_REVIEW", "PROPOSED"):
            rev = store.get_task(task["id"])["revision"]
            review_file(store, cfg, task["id"], r["file_id"], expected_revision=rev, action="skip")
    out = build_plan_draft(store, cfg, task["id"])
    sessions = LocalSessionStore()
    sess = sessions.create_session(ORIGIN)
    return {
        "base": base,
        "cfg": cfg,
        "store": store,
        "task": task,
        "src": src,
        "provider": prov,
        "analyze": an,
        "plan": out["plan"],
        "preview": out["preview"],
        "sessions": sessions,
        "session": sess,
        "origin": ORIGIN,
    }


def _confirm(env: dict[str, Any], plan: dict[str, Any], **overrides: Any) -> dict[str, Any]:
    kw = dict(
        plan_id=plan["plan_id"], revision=plan["revision"], digest=plan["digest"],
        session_id=env["session"].session_id, csrf_token=env["session"].csrf_token,
        origin=env["origin"], confirmation=True, session_store=env["sessions"],
    )
    kw.update(overrides)
    return confirm_and_start(env["store"], env["cfg"], **kw)


def _expect_code(code: str, fn, *a, **kw) -> str | None:
    try:
        fn(*a, **kw)
    except ExecutionError as exc:
        return exc.code if exc.code == code else f"unexpected:{exc.code}"
    return "no_error"


def _target_files(root: Path) -> list[str]:
    out = []
    if not root.exists():
        return out
    for dirpath, _dn, filenames in os.walk(root):
        for name in filenames:
            out.append(str((Path(dirpath) / name).relative_to(root)))
    return sorted(out)


def _scenario_full_copy(work: Path, checks: list[dict[str, Any]], evidence: dict[str, Any]) -> None:
    env = _prepare_plan(work / "full_copy", FULL_DATASET)
    store, cfg = env["store"], env["cfg"]
    plan = env["plan"]
    src_before = snapshot_tree(env["src"])
    siblings_before = sorted(p.name for p in env["base"].iterdir())
    evidence["full_copy_plan"] = plan

    # 1) before confirmation: nothing approved/executed, target absent, bad proofs rejected
    bad_csrf = _expect_code("CSRF_INVALID", _confirm, env, plan, csrf_token="bad")
    bad_origin = _expect_code("ORIGIN_REJECTED", _confirm, env, plan, origin="http://evil.example.com")
    no_confirm = _expect_code("APPROVAL_REQUIRED", _confirm, env, plan, confirmation=False)
    no_exec = _expect_code("EXECUTION_NOT_FOUND", run_execution, store, cfg, "nope")
    _check(
        checks, "pre_confirmation_readonly",
        bad_csrf == "CSRF_INVALID" and bad_origin == "ORIGIN_REJECTED" and no_confirm == "APPROVAL_REQUIRED"
        and no_exec == "EXECUTION_NOT_FOUND"
        and store.list_approvals(env["task"]["id"]) == [] and store.list_executions(env["task"]["id"]) == []
        and not os.path.lexists(plan["target_root"]) and snapshot_tree(env["src"]) == src_before,
        {"bad_csrf": bad_csrf, "bad_origin": bad_origin, "no_confirm": no_confirm, "no_exec": no_exec,
         "target_exists": os.path.lexists(plan["target_root"])},
    )

    # 2) confirmation creates approval + single execution, still no target dir
    claimed = _confirm(env, plan)
    eid = claimed["execution_id"]
    approval = store.get_approval_by_plan(plan["plan_id"])
    _check(
        checks, "approval_bound_and_single_use_pending",
        claimed["state"] == "QUEUED" and approval["consumed_by_execution_id"] == eid
        and approval["channel"] == "fixed_ui" and not os.path.lexists(plan["target_root"])
        and store.get_task(env["task"]["id"])["state"] == "EXECUTING",
        {"execution_id": eid, "approval_id": approval["id"], "channel": approval["channel"],
         "target_exists": os.path.lexists(plan["target_root"])},
    )

    # 3) execute
    rep = run_execution(store, cfg, eid)
    evidence["full_copy_execution_report"] = rep
    target = Path(plan["target_root"])
    copy_items = [it for it in rep["items"] if it["operation"] == "COPY"]
    hashes_ok = all(
        hashlib.sha256((target / it["target_rel"]).read_bytes()).hexdigest() == it["expected_sha256"]
        for it in copy_items
    )
    no_temp = not any(n.startswith(".sfo-tmp-") for n in os.listdir(target))
    _check(
        checks, "full_copy_verified_and_closed",
        rep["state"] == "COMPLETED" and rep["outcome"] == "ALL_COPY"
        and rep["counts"]["closed"] is True and rep["counts"]["verified"] == rep["counts"]["copy_planned"] == len(copy_items)
        and rep["counts"]["failed"] == 0 and rep["counts"]["not_run"] == 0
        and rep["bytes_written"] == rep["bytes_planned"] == sum(it["size"] for it in copy_items)
        and hashes_ok and no_temp and rep["output_integrity"]["all_verified"] is True
        and rep["source_integrity"]["all_unchanged"] is True
        and sorted(_target_files(target)) == sorted(it["target_rel"] for it in copy_items),
        {"counts": rep["counts"], "bytes_planned": rep["bytes_planned"], "bytes_written": rep["bytes_written"],
         "copy_items": [{"source": it["source_rel"], "target": it["target_rel"], "sha256": it["expected_sha256"]}
                        for it in copy_items]},
    )
    _check(
        checks, "source_unchanged_and_target_only_new_files",
        snapshot_tree(env["src"]) == src_before
        and sorted(p.name for p in env["base"].iterdir()) == sorted(siblings_before + [target.name]),
        {"source_snapshot_equal": snapshot_tree(env["src"]) == src_before,
         "siblings": sorted(p.name for p in env["base"].iterdir())},
    )

    # 4) replay / second confirm is rejected; no second execution
    replay = _expect_code("APPROVAL_CONSUMED", _confirm, env, plan)
    rerun = _expect_code("INVALID_EXECUTION_STATE", run_execution, store, cfg, eid)
    _check(
        checks, "replay_rejected_single_execution",
        replay == "APPROVAL_CONSUMED" and rerun == "INVALID_EXECUTION_STATE"
        and len(store.list_executions(env["task"]["id"])) == 1
        and len(store.list_approvals(env["task"]["id"])) == 1
        and sorted(_target_files(target)) == sorted(it["target_rel"] for it in copy_items),
        {"replay": replay, "rerun": rerun, "executions": len(store.list_executions(env["task"]["id"]))},
    )

    # 5) CLI read-only report + plan-show; nothing changes on disk
    conf = env["base"] / "cli_config.toml"
    conf.write_text(
        f'[app]\ndata_dir = "{cfg.data_dir}"\ncredentials_path = "{cfg.credentials_path}"\n', encoding="utf-8"
    )
    target_before = snapshot_tree(target)
    p1 = subprocess.run(
        [sys.executable, "-m", "backend.cli.main", "--config", str(conf), "execution-report",
         "--execution-id", eid, "--json"],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    p2 = subprocess.run(
        [sys.executable, "-m", "backend.cli.main", "--config", str(conf), "plan-show",
         "--plan-id", plan["plan_id"], "--json"],
        cwd=str(ROOT), capture_output=True, text=True,
    )
    shown = json.loads(p1.stdout) if p1.returncode == 0 else {}
    _check(
        checks, "cli_readonly_report",
        p1.returncode == 0 and p2.returncode == 0 and shown.get("state") == "COMPLETED"
        and shown.get("counts", {}).get("verified") == len(copy_items)
        and snapshot_tree(env["src"]) == src_before and snapshot_tree(target) == target_before,
        {"execution_report_rc": p1.returncode, "plan_show_rc": p2.returncode,
         "verified": shown.get("counts", {}).get("verified")},
    )
    env["store"].close()


def _scenario_noop(work: Path, checks: list[dict[str, Any]], evidence: dict[str, Any]) -> None:
    env = _prepare_plan(work / "noop", NOOP_DATASET, skip_all=True)
    store, cfg = env["store"], env["cfg"]
    plan = env["plan"]
    src_before = snapshot_tree(env["src"])
    siblings_before = sorted(p.name for p in env["base"].iterdir())
    claimed = _confirm(env, plan)
    rep = run_execution(store, cfg, claimed["execution_id"])
    evidence["noop_execution_report"] = rep
    _check(
        checks, "t20_no_operation_no_target_dir",
        plan["validation_status"] == "DRAFT" and rep["state"] == "COMPLETED" and rep["outcome"] == "NO_OPERATION"
        and rep["counts"]["copy_planned"] == 0 and rep["counts"]["closed"] is True
        and not os.path.lexists(plan["target_root"])
        and snapshot_tree(env["src"]) == src_before
        and sorted(p.name for p in env["base"].iterdir()) == siblings_before,
        {"plan_copy_count": env["preview"]["copy_count"], "state": rep["state"], "outcome": rep["outcome"],
         "skip_by_reason": rep["counts"]["skip_by_reason"], "target_exists": os.path.lexists(plan["target_root"])},
    )
    store.close()


def _scenario_recovery(work: Path, checks: list[dict[str, Any]], evidence: dict[str, Any]) -> None:
    env = _prepare_plan(work / "recovery", RECOVERY_DATASET)
    store, cfg = env["store"], env["cfg"]
    plan = env["plan"]
    src_before = snapshot_tree(env["src"])
    claimed = _confirm(env, plan)
    eid = claimed["execution_id"]
    target = Path(plan["target_root"])
    calls = {"n": 0}

    def crash_after_first_publish(stage: str, item: dict[str, Any]) -> None:
        if stage == "after_publish":
            calls["n"] += 1
            raise SimulatedCrash("simulated power loss after first publish")

    crashed = False
    try:
        run_execution(store, cfg, eid, fault_hook=crash_after_first_publish)
    except SimulatedCrash:
        crashed = True
    ex_mid = store.get_execution(eid)
    auto_resume = _expect_code("RECOVERY_REQUIRED", run_execution, store, cfg, eid)
    first_files = _target_files(target)
    rec = reconcile_execution(store, cfg, eid)
    rep = rec["report"]
    evidence["recovery_execution_report"] = rep
    by_state = sorted(it["state"] for it in rep["items"] if it["operation"] == "COPY")
    _check(
        checks, "t17_crash_reconcile_no_auto_resume",
        crashed and ex_mid["state"] == "EXECUTING" and len(first_files) == 1
        and auto_resume == "RECOVERY_REQUIRED" and rec["reconciled"] is True
        and rep["state"] == "PARTIAL" and rep["error"] == "INTERRUPTED"
        and rep["counts"]["verified"] == 1 and rep["counts"]["not_run"] == 2
        and rep["counts"]["closed"] is True and by_state == ["NOT_RUN", "NOT_RUN", "VERIFIED"]
        and snapshot_tree(env["src"]) == src_before,
        {"crash_state": ex_mid["state"], "published_after_crash": first_files, "auto_resume": auto_resume,
         "reconciled_state": rep["state"], "counts": rep["counts"]},
    )
    again = reconcile_execution(store, cfg, eid)
    rem = remaining_plan(store, cfg, eid)
    rplan = rem["plan"]
    evidence["recovery_remaining_plan"] = rplan
    claimed2 = _confirm(env, rplan)
    rep2 = run_execution(store, cfg, claimed2["execution_id"])
    evidence["recovery_remaining_execution_report"] = rep2
    all_targets = _target_files(target) + _target_files(Path(rplan["target_root"]))
    _check(
        checks, "t17_remaining_plan_reconfirmed_and_completed",
        again["reconciled"] is False and rplan["validation_status"] == "DRAFT"
        and rem["preview"]["copy_count"] == 2 and rem["preview"]["skip_by_reason"] == {"ALREADY_VERIFIED": 1}
        and rplan["target_root"] != str(target) and rep2["state"] == "COMPLETED"
        and rep2["counts"]["verified"] == 2 and rep2["counts"]["closed"] is True
        and len(all_targets) == 3 and len(set(all_targets)) == 3
        and snapshot_tree(env["src"]) == src_before,
        {"remaining_copy": rem["preview"]["copy_count"], "remaining_skip": rem["preview"]["skip_by_reason"],
         "new_target": rplan["target_root"], "second_state": rep2["state"], "second_verified": rep2["counts"]["verified"],
         "all_outputs": all_targets},
    )
    store.close()


def _scenario_tamper(work: Path, checks: list[dict[str, Any]], evidence: dict[str, Any]) -> None:
    env = _prepare_plan(work / "tamper", TAMPER_DATASET)
    store, cfg = env["store"], env["cfg"]
    plan = env["plan"]
    claimed = _confirm(env, plan)
    src_file = env["src"] / "合同/设备采购合同.docx"
    st = src_file.stat()
    old = src_file.read_bytes()
    src_file.write_bytes(b"X" * len(old))
    os.utime(src_file, ns=(st.st_atime_ns, st.st_mtime_ns))  # same size, same mtime
    rep = run_execution(store, cfg, claimed["execution_id"])
    evidence["tamper_execution_report"] = rep
    _check(
        checks, "sec06_source_changed_same_size_same_mtime_stops",
        rep["state"] == "FAILED" and (rep["error"] or "").startswith("SOURCE_CHANGED")
        and rep["counts"]["verified"] == 0 and rep["counts"]["closed"] is True
        and not os.path.lexists(plan["target_root"])
        and src_file.read_bytes() == b"X" * len(old)
        and store.get_task(env["task"]["id"])["state"] == "STALE",
        {"state": rep["state"], "error": rep["error"], "target_exists": os.path.lexists(plan["target_root"]),
         "task_state": store.get_task(env["task"]["id"])["state"]},
    )
    store.close()


def _write_markdown(path: Path, report: dict[str, Any]) -> None:
    lines = [
        f"# P3 验收报告（{report['run_id']}，合成夹具 + 真实文件系统执行）",
        "",
        f"- 结论：**{report['status']}**",
        f"- 时间：{report['generated_at']}",
        f"- 授权方式：测试专用会话夹具（`LocalSessionStore`，回环 Origin `{ORIGIN}`）经真实网关 `confirm_and_start`；生产 CLI 无确认/执行命令",
        "- 分析阶段使用确定性进程内 provider（不调用远程 LLM/OCR）；执行阶段为真实文件系统操作（隔离临时目录）",
        "",
        "## 检查项",
        "",
        "| 检查 | 结果 | 摘要 |",
        "|---|---|---|",
    ]
    for c in report["checks"]:
        detail = json.dumps(c["detail"], ensure_ascii=False)
        lines.append(f"| {c['name']} | {c['status']} | `{detail[:300]}` |")
    lines += ["", "## 场景摘要", ""]
    for name, sc in report["scenarios"].items():
        lines.append(f"### {name}")
        lines.append("")
        lines.append("```json")
        lines.append(json.dumps(sc, ensure_ascii=False, indent=2)[:3000])
        lines.append("```")
        lines.append("")
    lines += [
        "## 已知限制",
        "",
        "- 合成夹具、进程内 provider；不是盲测或真实文件质量验收（P5）。",
        "- 真实可视化确认按钮与浏览器 E2E 属 P4；P3 仅验证网关与执行内核的服务端授权/单次消费语义。",
        "- 执行报告中的“原件保留”仅基于对计划 COPY 源文件的重新哈希，不能排除外部进程修改。",
        "- 未测试断电/磁盘满等 OS 级故障，使用故障注入钩子模拟崩溃与 `OSError(ENOSPC)`。",
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P3 execution kernel acceptance verification")
    ap.add_argument("--run-id", default="p3_20261222")
    args = ap.parse_args(argv)
    out_dir = ROOT / "artifacts" / "acceptance" / args.run_id
    work = out_dir / "tmp" / f"run_{time.strftime('%Y%m%d_%H%M%S')}"
    work.mkdir(parents=True, exist_ok=True)

    checks: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {}
    scenarios: dict[str, Any] = {}

    for name, fn in (
        ("full_copy", _scenario_full_copy),
        ("noop", _scenario_noop),
        ("recovery", _scenario_recovery),
        ("tamper", _scenario_tamper),
    ):
        before = len(checks)
        fn(work, checks, evidence)
        scenarios[name] = {
            "checks": [c["name"] for c in checks[before:]],
            "all_pass": all(c["status"] == "PASS" for c in checks[before:]),
        }

    status = "PASS" if checks and all(c["status"] == "PASS" for c in checks) else "FAIL"
    report = {
        "run_id": args.run_id,
        "stage": "P3",
        "status": status,
        "generated_at": utc_now(),
        "authorization": {
            "fixture": "tests-only LocalSessionStore session + fixed_ui channel",
            "origin": ORIGIN,
            "production_cli_has_confirm_or_execute": False,
        },
        "work_dir": str(work),
        "checks": checks,
        "summary": {c["name"]: c["status"] for c in checks},
        "scenarios": scenarios,
        "full_copy_plan": evidence.get("full_copy_plan"),
        "sec_backend_coverage": {
            "SEC-01": "tests/p3/test_executor.py::test_cli_is_read_only_and_has_no_execute_shortcuts; p3_verify cli_readonly_report",
            "SEC-02": "tests/p3/test_approval.py::test_confirm_requires_valid_session_csrf_origin_and_explicit_confirmation",
            "SEC-03": "tests/p3/test_security.py::test_sec03_forged_approval_or_non_ui_channel_cannot_execute; CLI --yes rejected",
            "SEC-04": "tests/p3/test_approval.py::test_confirm_rejects_stale_plan_digest_revision_and_invalid_plans",
            "SEC-05": "tests/p3/test_approval.py::test_confirm_is_single_use_and_second_confirm_returns_consumed; test_concurrent_confirm_starts_at_most_one_execution",
            "SEC-06": "tests/p3/test_security.py::test_sec06_*; p3_verify sec06_source_changed_same_size_same_mtime_stops",
            "SEC-07": "tests/p3/test_security.py::test_sec07_traversal_and_absolute_paths_are_rejected",
            "SEC-08": "tests/p3/test_security.py::test_sec08_symlink_source_or_target_component_is_rejected",
            "SEC-09": "tests/p3/test_security.py::test_sec09_existing_destination_is_never_overwritten",
            "SEC-10": "tests/p3/test_security.py::test_sec10_io_failure_stops_and_reports_without_touching_source",
            "SEC-11": "tests/p3/test_recovery.py (crash before copy/after temp/before publish/after publish/after publish journal/after verify, tampered target, missing published target)",
            "SEC-12": "tests/p3/test_security.py::test_sec12_cleanup_refuses_modified_and_non_owned_copies",
            "SEC-13": "tests/p3/test_security.py::test_sec13_15_content_is_opaque_and_report_leaks_no_file_text (P1 covers model payload)",
            "SEC-14": "P1 tests (privacy/consent); P3 report contains no file content or secrets",
            "SEC-15": "P1 tests + P3 opaque-bytes copy; ENOSPC fault injection in SEC-10",
            "SEC-16": "tests/p3/test_security.py::test_sec16_loopback_only_origins (HTTP layer in P4)",
            "T-15": "tests/p3/test_executor.py::test_t15_*; p3_verify full_copy_*",
            "T-17": "tests/p3/test_executor.py::test_cancel_between_items_*; tests/p3/test_recovery.py; p3_verify recovery_*",
            "T-20": "tests/p3/test_executor.py::test_t20_no_operation_*; p3_verify t20_no_operation_no_target_dir",
        },
    }
    (out_dir / "p3_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    _write_markdown(out_dir / "p3_report.md", report)
    if evidence.get("full_copy_plan"):
        (out_dir / "plan_full_copy.json").write_text(
            json.dumps(evidence["full_copy_plan"], ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if evidence.get("full_copy_execution_report"):
        (out_dir / "execution_report_full_copy.json").write_text(
            json.dumps(evidence["full_copy_execution_report"], ensure_ascii=False, indent=2), encoding="utf-8"
        )
    if evidence.get("recovery_execution_report"):
        (out_dir / "execution_report_recovery.json").write_text(
            json.dumps(evidence["recovery_execution_report"], ensure_ascii=False, indent=2), encoding="utf-8"
        )
    (out_dir / "evidence_summary.json").write_text(
        json.dumps(
            {
                "full_copy_plan_digest": (evidence.get("full_copy_plan") or {}).get("digest"),
                "full_copy_target_root": (evidence.get("full_copy_plan") or {}).get("target_root"),
                "noop_outcome": (evidence.get("noop_execution_report") or {}).get("outcome"),
                "recovery_state": (evidence.get("recovery_execution_report") or {}).get("state"),
                "tamper_error": (evidence.get("tamper_execution_report") or {}).get("error"),
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(json.dumps({"status": status, "checks": report["summary"], "out_dir": str(out_dir)}, ensure_ascii=False, indent=2))
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
