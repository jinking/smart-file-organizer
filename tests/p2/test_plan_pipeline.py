"""T-20, T-11/T-12 plan preview, frozen plans, digest and end-to-end P2 pipeline."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from backend.classification.classify import classify_task, decisions_with_files
from backend.classification.errors import ClassificationError
from backend.classification.review import batch_confirm, review_file
from backend.classification.taxonomy import confirm_taxonomy, generate_taxonomy
from backend.cli.main import build_parser, main as cli_main
from backend.config import load_config
from backend.planning.plan import (
    build_plan_draft,
    canonical_plan_digest,
    default_target_root,
    plan_preview,
    validate_plan_schema,
    validate_target_root,
)
from backend.pipeline.analyze import analyze_task, create_task
from backend.naming.policy import ensure_naming_policy
from backend.storage import Store
from tests.p1.util import snapshot_tree, write_file
from tests.p2.test_classify_review import contract_profile, generic_profile, meeting_profile, metadata_profile
from tests.p2.util import FakeP2Provider, make_profile, seed_task, setup_confirmed_taxonomy


def _all_confirmed_plan(tmp_path, files: dict[str, dict], *, goal: str = "", target_root=None):
    task = seed_task(tmp_path, goal=goal)
    for rel, prof in files.items():
        task.add(rel, prof)
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    rows = decisions_with_files(task.store, task.task_id)
    rev = task.store.get_task(task.task_id)["revision"]
    proposed = [r["file_id"] for r in rows if r["review_state"] == "PROPOSED"]
    if proposed:
        batch_confirm(task.store, task.cfg, task.task_id, proposed, expected_revision=rev)
    # explicitly resolve remaining NEEDS_REVIEW items to cat-other
    for r in decisions_with_files(task.store, task.task_id):
        if r["review_state"] == "NEEDS_REVIEW":
            cur = task.store.get_task(task.task_id)["revision"]
            review_file(task.store, task.cfg, task.task_id, r["file_id"], expected_revision=cur,
                        action="set_category", category_id="cat-other")
    out = build_plan_draft(task.store, task.cfg, task.task_id, target_root=target_root)
    return task, prov, out


def test_plan_draft_schema_mapping_digest_and_no_writes(tmp_path) -> None:
    files = {
        "合同/设备采购合同.docx": contract_profile(),
        "会议/项目启动会.docx": meeting_profile(),
        "未知/blob.xyz": metadata_profile(),
    }
    task = seed_task(tmp_path, goal="整理医疗设备采购资料")
    for rel, prof in files.items():
        task.add(rel, prof)
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    before_src = snapshot_tree(task.src)
    siblings_before = sorted(p.name for p in tmp_path.iterdir())
    rev = task.store.get_task(task.task_id)["revision"]

    # draft before review: nothing is copyable; plan is INVALID and blocked
    draft = build_plan_draft(task.store, task.cfg, task.task_id)
    plan = draft["plan"]
    pv = draft["preview"]
    assert validate_plan_schema(plan) == []
    assert plan["validation_status"] == "INVALID"
    assert plan["revision"] == rev
    assert pv["outcome"] == "BLOCKED" and pv["copy_count"] == 0
    assert pv["skip_by_reason"].get("PENDING_REVIEW", 0) >= 1
    assert pv["skip_by_reason"].get("UNRESOLVED_REVIEW", 0) == 1
    assert len(plan["entries"]) == 3
    assert sorted(e["source_rel"] for e in plan["entries"]) == sorted(files)
    assert pv["target_exists"] is False and not os.path.lexists(plan["target_root"])
    assert plan["target_root"] == str(tmp_path / "src_organized")
    # every SKIP entry: target null, reason non-empty; schema allows null sha
    for e in plan["entries"]:
        assert e["operation"] == "SKIP"
        assert e["target_rel"] is None and e["skip_reason"]
    # source untouched, no sibling directories created
    assert snapshot_tree(task.src) == before_src
    assert sorted(p.name for p in tmp_path.iterdir()) == siblings_before

    # batch confirm ordinary items; resolve metadata exception explicitly
    rows = {r["relative_path"]: r for r in decisions_with_files(task.store, task.task_id)}
    proposed = [r["file_id"] for r in rows.values() if r["review_state"] == "PROPOSED"]
    batch_confirm(task.store, task.cfg, task.task_id, proposed, expected_revision=rev)
    cur = task.store.get_task(task.task_id)["revision"]
    meta_row = rows["未知/blob.xyz"]
    review_file(task.store, task.cfg, task.task_id, meta_row["file_id"], expected_revision=cur,
                action="set_category", category_id="cat-other", name="未知文件归档")

    ready = build_plan_draft(task.store, task.cfg, task.task_id)
    plan2, pv2 = ready["plan"], ready["preview"]
    assert validate_plan_schema(plan2) == []
    assert plan2["validation_status"] == "DRAFT"
    assert plan2["revision"] == task.store.get_task(task.task_id)["revision"] > rev
    assert plan2["digest"] != plan["digest"] and plan2["plan_id"] != plan["plan_id"]
    assert pv2["copy_count"] == 3 and pv2["skip_count"] == 0
    assert pv2["outcome"] == "ALL_COPY"
    assert pv2["target_exists"] is False and not os.path.lexists(plan2["target_root"])
    assert pv2["bytes_to_copy"] == sum(e["size"] for e in plan2["entries"])
    copy_entries = {e["source_rel"]: e for e in plan2["entries"]}
    for e in copy_entries.values():
        assert e["operation"] == "COPY" and e["skip_reason"] is None
        assert e["target_rel"] and e["target_rel"].endswith((".docx", ".xyz"))
        assert len(e["expected_sha256"]) == 64 and all(c in "0123456789abcdef" for c in e["expected_sha256"])
    # naming preview matches the plan target names (preview consistency)
    names = pv2["names"]
    for rel, e in copy_entries.items():
        nm = names[e["file_id"]]
        assert e["target_rel"] == f"{nm['folder']}/{nm['name']}"
    # V1.1: document type leads, key fields (number/date/model) are kept, folder duplicate removed
    assert copy_entries["合同/设备采购合同.docx"]["target_rel"] == (
        "合同/医疗设备采购合同_上海明远医疗设备有限公司_HT-2026-001_2026-12-01_XH-9000.docx"
    )
    assert copy_entries["会议/项目启动会.docx"]["target_rel"] == "会议纪要/医疗设备采购项目启动会_2026-12-01.docx"
    assert copy_entries["未知/blob.xyz"]["target_rel"] == "其他资料/未知文件归档.xyz"
    # still no target created and source unchanged
    assert not os.path.lexists(plan2["target_root"])
    assert snapshot_tree(task.src) == before_src

    # frozen snapshot: stored plan JSON identical; older plan becomes stale after revision changes
    stored = task.store.get_plan(plan2["plan_id"])
    frozen_json = stored["plan_json"]
    prev = plan_preview(task.store, plan["plan_id"])
    assert prev["stale"] is True and prev["is_latest_plan"] is False
    cur_preview = plan_preview(task.store, plan2["plan_id"])
    assert cur_preview["stale"] is False and cur_preview["is_latest_plan"] is True

    # further review changes -> old plan becomes stale, frozen JSON untouched, new digest
    cur_rev = task.store.get_task(task.task_id)["revision"]
    review_file(task.store, task.cfg, task.task_id, meta_row["file_id"], expected_revision=cur_rev, action="skip")
    assert task.store.get_plan(plan2["plan_id"])["plan_json"] == frozen_json
    assert plan_preview(task.store, plan2["plan_id"])["stale"] is True
    after_skip = build_plan_draft(task.store, task.cfg, task.task_id)
    assert after_skip["plan"]["digest"] != plan2["digest"]
    assert after_skip["preview"]["skip_by_reason"] == {"USER_SKIPPED": 1}
    assert after_skip["preview"]["copy_count"] == 2 and after_skip["preview"]["validation_status"] == "DRAFT"


def test_canonical_digest_stability_and_sensitivity(tmp_path) -> None:
    task, _prov, out = _all_confirmed_plan(tmp_path, {"合同/采购合同.docx": contract_profile()})
    plan = out["plan"]
    assert canonical_plan_digest(plan) == plan["digest"]
    # digest ignores validation_status and entry ordering
    changed = dict(plan, validation_status="INVALID")
    assert canonical_plan_digest(changed) == plan["digest"]
    rev_entries = list(reversed(plan["entries"]))
    assert canonical_plan_digest(dict(plan, entries=rev_entries)) == plan["digest"]
    # digest changes when semantic content changes
    assert canonical_plan_digest(dict(plan, target_root=plan["target_root"] + "_x")) != plan["digest"]
    assert canonical_plan_digest(dict(plan, revision=plan["revision"] + 1)) != plan["digest"]
    e = dict(plan["entries"][0])
    e["target_rel"] = "别的目录/新名字.docx"
    assert canonical_plan_digest(dict(plan, entries=[e])) != plan["digest"]


def test_target_root_validation_read_only(tmp_path) -> None:
    task, _prov, _out = _all_confirmed_plan(tmp_path, {"合同/采购合同.docx": contract_profile()})
    src = task.src
    assert default_target_root(str(src)) == str(tmp_path / "src_organized")
    # existing target refused
    existing = tmp_path / "已存在目录"
    existing.mkdir()
    with pytest.raises(ClassificationError) as ei:
        build_plan_draft(task.store, task.cfg, task.task_id, target_root=str(existing))
    assert ei.value.code == "TARGET_EXISTS"
    # nested inside source refused
    with pytest.raises(ClassificationError) as ei:
        validate_target_root(str(src), str(src / "out"), task.cfg.data_dir)
    assert ei.value.code == "TARGET_INSIDE_SOURCE"
    # inside app data refused
    with pytest.raises(ClassificationError) as ei:
        validate_target_root(str(src), str(task.cfg.data_dir / "out"), task.cfg.data_dir)
    assert ei.value.code == "TARGET_IN_APP_DATA"
    # relative path refused
    with pytest.raises(ClassificationError) as ei:
        validate_target_root(str(src), "relative_out", task.cfg.data_dir)
    assert ei.value.code == "INVALID_TARGET_PATH"
    # missing parent refused
    with pytest.raises(ClassificationError) as ei:
        validate_target_root(str(src), str(tmp_path / "missing_parent" / "out"), task.cfg.data_dir)
    assert ei.value.code == "TARGET_PARENT_MISSING"
    # valid sibling is accepted and not created
    custom = tmp_path / "自定义输出"
    plan = build_plan_draft(task.store, task.cfg, task.task_id, target_root=str(custom))
    assert plan["plan"]["target_root"] == str(custom.resolve())
    assert not custom.exists()
    # repeated default suggestion when _organized exists is still a non-existent sibling
    (tmp_path / "src_organized").mkdir()
    assert default_target_root(str(src)) == str(tmp_path / "src_organized_2")


def test_plan_with_name_conflict_override_is_invalid_and_skipped(tmp_path) -> None:
    task = seed_task(tmp_path)
    task.add("a/扫描.pdf", contract_profile(), detected_type="pdf")
    task.add("b/扫描.pdf", contract_profile(), detected_type="pdf")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    # user forces the same custom name on both -> unresolved NAME_CONFLICT
    for rel in ("a/扫描.pdf", "b/扫描.pdf"):
        cur = task.store.get_task(task.task_id)["revision"]
        review_file(task.store, task.cfg, task.task_id, task.fid(rel), expected_revision=cur,
                    action="set_category", category_id="cat-contract", name="同名合同.pdf")
    out = build_plan_draft(task.store, task.cfg, task.task_id)
    assert out["plan"]["validation_status"] == "INVALID"
    reasons = [e["skip_reason"] for e in out["plan"]["entries"]]
    assert reasons == ["NAME_CONFLICT", "NAME_CONFLICT"]
    assert any(c["type"] == "NAME_CONFLICT" for c in out["preview"]["conflicts"])
    assert out["preview"]["copy_count"] == 0


# --------------------------------------------------------------------- T-20
def test_t20_empty_source_is_no_operation_without_side_effects(tmp_path) -> None:
    cfg = load_config()
    cfg.data_dir = tmp_path / "appdata"
    cfg.credentials_path = tmp_path / "none.env"
    cfg.llm.model = "fake-model"
    store = Store(cfg.db_path)
    src = tmp_path / "empty_src"
    src.mkdir()
    before_siblings = sorted(p.name for p in tmp_path.iterdir())
    task = create_task(store, cfg, src, goal="空目录", consent_remote=True)
    res = analyze_task(store, cfg, task["id"], provider=FakeP2Provider(), consent_remote=True)
    assert res.state == "REVIEW_READY" and res.counts["files_total"] == 0
    prov = FakeP2Provider()
    gen = generate_taxonomy(store, cfg, task["id"], provider=prov)
    assert gen["taxonomy"]["taxonomy"]["categories"] == []
    assert prov.count("taxonomy") == 0
    cur = store.get_task(task["id"])["revision"]
    confirm_taxonomy(store, cfg, task["id"], expected_revision=cur, version=gen["taxonomy"]["version"])
    cl = classify_task(store, cfg, task["id"], use_model=False)
    assert cl["counts"]["decisions"] == 0
    out = build_plan_draft(store, cfg, task["id"])
    plan = out["plan"]
    assert plan["entries"] == []
    assert plan["validation_status"] == "DRAFT"
    assert out["preview"]["outcome"] == "NO_OPERATION" and out["preview"]["no_operation"] is True
    assert out["preview"]["copy_count"] == 0 and out["preview"]["skip_count"] == 0
    assert not os.path.lexists(plan["target_root"])
    assert sorted(p.name for p in tmp_path.iterdir()) == before_siblings


def test_t20_all_skipped_is_no_operation(tmp_path) -> None:
    cfg = load_config()
    cfg.data_dir = tmp_path / "appdata"
    cfg.credentials_path = tmp_path / "none.env"
    cfg.llm.model = "fake-model"
    store = Store(cfg.db_path)
    src = tmp_path / "src_all_skipped"
    src.mkdir()
    write_file(src, "Demo.app/Contents/info.txt", "bundle inner")
    os.symlink(src / "missing.txt", src / "链接.txt")
    before = snapshot_tree(src)
    task = create_task(store, cfg, src, consent_remote=True)
    res = analyze_task(store, cfg, task["id"], provider=FakeP2Provider(), consent_remote=True)
    assert res.state == "REVIEW_READY"
    assert res.counts["by_status"] == {"SKIPPED": 1, "EXCLUDED": 1}
    prov = FakeP2Provider()
    gen = generate_taxonomy(store, cfg, task["id"], provider=prov)
    assert gen["taxonomy"]["taxonomy"]["categories"] == []
    assert len(gen["taxonomy"]["taxonomy"]["unresolved_file_ids"]) == 2
    cur = store.get_task(task["id"])["revision"]
    confirm_taxonomy(store, cfg, task["id"], expected_revision=cur, version=1)
    cl = classify_task(store, cfg, task["id"], use_model=False)
    assert cl["counts"]["by_review_state"] == {"SKIPPED": 2}
    out = build_plan_draft(store, cfg, task["id"])
    plan = out["plan"]
    assert validate_plan_schema(plan) == []
    assert plan["validation_status"] == "DRAFT"
    assert sorted(e["skip_reason"] for e in plan["entries"]) == ["PACKAGE_DIRECTORY", "SYMLINK"]
    assert out["preview"]["outcome"] == "NO_OPERATION" and out["preview"]["copy_count"] == 0
    assert not os.path.lexists(plan["target_root"])
    assert snapshot_tree(src) == before


def test_t20_partial_failure_and_explicit_resolution(tmp_path) -> None:
    task = seed_task(tmp_path)
    task.add("会议/纪要.docx", meeting_profile())
    task.add("坏件/broken.docx", None, status="ERROR", error="EXTRACT_FAILED:BROKEN", detected_type="docx")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    out = build_plan_draft(task.store, task.cfg, task.task_id)
    assert out["preview"]["outcome"] == "BLOCKED" and out["preview"]["copy_count"] == 0
    assert out["preview"]["skip_by_reason"] == {"PENDING_REVIEW": 1, "UNRESOLVED_REVIEW": 1}

    rev = task.store.get_task(task.task_id)["revision"]
    batch_confirm(task.store, task.cfg, task.task_id, [task.fid("会议/纪要.docx")], expected_revision=rev)
    out2 = build_plan_draft(task.store, task.cfg, task.task_id)
    assert out2["preview"]["copy_count"] == 1 and out2["preview"]["skip_count"] == 1
    assert out2["preview"]["skip_by_reason"] == {"UNRESOLVED_REVIEW": 1}
    assert out2["preview"]["outcome"] == "PARTIAL" and out2["preview"]["has_failed_sources"] is True
    assert out2["plan"]["validation_status"] == "INVALID"

    # Option A: explicit skip of the failed source -> DRAFT, still reported as partial (parse failure)
    rev = task.store.get_task(task.task_id)["revision"]
    review_file(task.store, task.cfg, task.task_id, task.fid("坏件/broken.docx"), expected_revision=rev, action="skip")
    out3 = build_plan_draft(task.store, task.cfg, task.task_id)
    assert out3["plan"]["validation_status"] == "DRAFT"
    assert out3["preview"]["skip_by_reason"] == {"USER_SKIPPED": 1}
    assert out3["preview"]["copy_count"] == 1 and out3["preview"]["outcome"] == "PARTIAL"
    assert out3["preview"]["has_failed_sources"] is True

    # Option B: user explicitly assigns a category to the failed-but-hashable file -> copyable with original name
    task2 = seed_task(tmp_path / "t2")
    task2.add("会议/纪要.docx", meeting_profile())
    task2.add("坏件/broken.docx", None, status="ERROR", error="EXTRACT_FAILED:BROKEN", detected_type="docx")
    prov2 = FakeP2Provider()
    setup_confirmed_taxonomy(task2, provider=prov2)
    classify_task(task2.store, task2.cfg, task2.task_id, provider=prov2)
    rev = task2.store.get_task(task2.task_id)["revision"]
    batch_confirm(task2.store, task2.cfg, task2.task_id,
                  [r["file_id"] for r in decisions_with_files(task2.store, task2.task_id) if r["review_state"] == "PROPOSED"],
                  expected_revision=rev)
    rev = task2.store.get_task(task2.task_id)["revision"]
    resolved = review_file(task2.store, task2.cfg, task2.task_id, task2.fid("坏件/broken.docx"),
                           expected_revision=rev, action="set_category", category_id="cat-other")
    assert resolved["decision"]["review_state"] == "USER_CONFIRMED"
    out4 = build_plan_draft(task2.store, task2.cfg, task2.task_id)
    entries = {e["source_rel"]: e for e in out4["plan"]["entries"]}
    assert entries["坏件/broken.docx"]["operation"] == "COPY"
    assert entries["坏件/broken.docx"]["target_rel"] == "其他资料/broken.docx"
    assert entries["坏件/broken.docx"]["expected_sha256"] == task2.store.get_file(task2.fid("坏件/broken.docx"))["sha256"]
    assert out4["plan"]["validation_status"] == "DRAFT"
    assert out4["preview"]["copy_count"] == 2
    assert out4["preview"]["outcome"] == "PARTIAL"  # source parse failure remains visible


def test_end_to_end_pipeline_with_real_scan_and_fake_provider(tmp_path) -> None:
    cfg = load_config()
    cfg.data_dir = tmp_path / "appdata"
    cfg.credentials_path = tmp_path / "none.env"
    cfg.llm.model = "fake-model"
    store = Store(cfg.db_path)
    src = tmp_path / "dataset"
    write_file(
        src,
        "合同/采购合同.txt",
        "医疗设备采购合同\n合同编号：HT-2026-001\n甲方：北京星河科技有限公司\n乙方：上海明远医疗设备有限公司\n采购彩色多普勒超声诊断仪，型号 XH-9000。\n",
    )
    write_file(
        src,
        "报告/检测报告.txt",
        "产品检测报告\n检测编号：JC-2026-088\n产品型号：XH-9000\n检测结论：合格。\n",
    )
    write_file(
        src,
        "会议/启动会.txt",
        "会议纪要\n时间：2026-12-01\n主题：医疗设备采购项目启动会\n参会：北京星河科技有限公司\n",
    )
    write_file(src, "未知/blob.xyz", b"\x80\x81\xff\xfe\x00\x90" * 20)
    real_docx = (Path(__file__).resolve().parents[2] / "benchmarks" / "synthetic" / "p0" / "contract_zh.docx").read_bytes()
    write_file(src, "坏件/broken.docx", real_docx[: len(real_docx) // 2])
    write_file(src, "Demo.app/Contents/info.txt", "bundle inner")

    class SmartFake(FakeP2Provider):
        def __init__(self) -> None:
            super().__init__()
            self.profile_responder = self._profile

        @staticmethod
        def _profile(payload: dict) -> dict:
            from tests.p1.util import default_profile

            p = default_profile(payload)
            name = payload["metadata"]["original_name"]
            if "合同" in name:
                p.update(
                    {
                        "document_type": "医疗设备采购合同",
                        "title": "医疗设备采购合同",
                        "summary": "甲方北京星河科技有限公司与乙方上海明远医疗设备有限公司签订医疗设备采购合同，合同编号 HT-2026-001。",
                        "domain": "医疗",
                        "topics": ["采购", "医疗设备"],
                        "keywords": ["合同", "采购"],
                        "entities": {"organizations": ["上海明远医疗设备有限公司"], "persons": [], "projects": [], "products": ["彩色多普勒超声诊断仪"], "models": ["XH-9000"]},
                        "dates": {"issue_date": "2026-12-01", "signed_date": "2026-12-01", "expiry_date": None},
                        "identifiers": {"document_number": None, "contract_number": "HT-2026-001"},
                    }
                )
            elif "检测报告" in name:
                p.update(
                    {
                        "document_type": "产品检测报告",
                        "title": "产品检测报告",
                        "summary": "产品检测报告，检测编号 JC-2026-088，产品型号 XH-9000，检测结论合格。",
                        "domain": "医疗",
                        "topics": ["检测"],
                        "keywords": ["检测报告", "型号"],
                        "entities": {"organizations": [], "persons": [], "projects": [], "products": [], "models": ["XH-9000"]},
                        "dates": {"issue_date": "2026-11-05", "signed_date": None, "expiry_date": None},
                    }
                )
            elif "启动会" in name:
                p.update(
                    {
                        "document_type": "会议纪要",
                        "title": "医疗设备采购项目启动会会议纪要",
                        "summary": "会议纪要：2026年12月1日召开医疗设备采购项目启动会。",
                        "domain": "医疗",
                        "topics": ["会议"],
                        "keywords": ["会议纪要"],
                        "dates": {"issue_date": "2026-12-01", "signed_date": None, "expiry_date": None},
                    }
                )
            return p

    prov = SmartFake()
    before = snapshot_tree(src)
    task = create_task(store, cfg, src, goal="整理医疗设备采购资料", consent_remote=True)
    an = analyze_task(store, cfg, task["id"], provider=prov, consent_remote=True)
    assert an.state == "REVIEW_READY"
    assert an.counts["by_status"] == {"PROFILED": 4, "ERROR": 1, "SKIPPED": 1}

    gen = generate_taxonomy(store, cfg, task["id"], provider=prov)
    assert prov.count("taxonomy") == 1
    tx = gen["taxonomy"]["taxonomy"]
    assert {c["name"] for c in tx["categories"]} >= {"合同", "检测报告", "会议纪要"}
    cur = store.get_task(task["id"])["revision"]
    confirm_taxonomy(store, cfg, task["id"], expected_revision=cur, version=gen["taxonomy"]["version"])
    cl = classify_task(store, cfg, task["id"], provider=prov)
    rows = {r["relative_path"]: r for r in decisions_with_files(store, task["id"])}
    assert rows["合同/采购合同.txt"]["category_id"] == "cat-contract"
    assert rows["报告/检测报告.txt"]["category_id"] == "cat-report"
    assert rows["会议/启动会.txt"]["category_id"] == "cat-meeting"
    assert rows["合同/采购合同.txt"]["review_state"] == "PROPOSED"
    assert cl["counts"]["by_review_state"].get("PROPOSED", 0) >= 2
    # error file & unknown metadata handled explicitly
    assert rows["未知/blob.xyz"]["review_state"] == "NEEDS_REVIEW"

    proposed = [r["file_id"] for r in rows.values() if r["review_state"] == "PROPOSED"]
    rev = store.get_task(task["id"])["revision"]
    batch_confirm(store, cfg, task["id"], proposed, expected_revision=rev)
    for r in decisions_with_files(store, task["id"]):
        if r["review_state"] == "NEEDS_REVIEW":
            rev = store.get_task(task["id"])["revision"]
            review_file(store, cfg, task["id"], r["file_id"], expected_revision=rev, action="skip")

    out = build_plan_draft(store, cfg, task["id"])
    plan = out["plan"]
    assert validate_plan_schema(plan) == []
    assert plan["validation_status"] == "DRAFT"
    copy_entries = {e["source_rel"]: e for e in plan["entries"] if e["operation"] == "COPY"}
    # The real profiler's evidence validation prunes fields the fake model did not back with a
    # verifiable quote (here dates / product model), so only evidence-supported fields reach the name.
    assert copy_entries["合同/采购合同.txt"]["target_rel"] == "合同/医疗设备采购合同_上海明远医疗设备有限公司_HT-2026-001.txt"
    assert copy_entries["报告/检测报告.txt"]["target_rel"] == "检测报告/产品检测报告.txt"
    assert copy_entries["会议/启动会.txt"]["target_rel"] == "会议纪要/医疗设备采购项目启动会.txt"
    assert sorted(copy_entries) == ["会议/启动会.txt", "合同/采购合同.txt", "报告/检测报告.txt"]
    assert out["preview"]["skip_by_reason"] == {"PACKAGE_DIRECTORY": 1, "USER_SKIPPED": 2}
    assert out["preview"]["outcome"] == "PARTIAL" and out["preview"]["has_failed_sources"] is True
    # no target created, source untouched
    assert not os.path.lexists(plan["target_root"])
    assert snapshot_tree(src) == before


def test_cli_p2_commands_are_analysis_only(tmp_path, capsys) -> None:
    parser = build_parser()
    sub_actions = next(a for a in parser._actions if a.dest == "command")
    assert "organize" not in sub_actions.choices
    assert {"taxonomy", "classify", "review", "naming", "plan", "plan-show"} <= set(sub_actions.choices)

    task = seed_task(tmp_path / "t")
    task.add("合同/采购合同.docx", contract_profile())
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)

    conf = tmp_path / "config.toml"
    conf.write_text(f'[app]\ndata_dir = "{task.cfg.data_dir}"\ncredentials_path = "{task.cfg.credentials_path}"\n', encoding="utf-8")

    rc = cli_main(["--config", str(conf), "taxonomy", "--task", task.task_id, "--json"])
    assert rc == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["record"]["status"] == "CONFIRMED" and shown["record"]["version"] == 1

    rc = cli_main(["--config", str(conf), "review", "--task", task.task_id, "--confirm-all", "--json"])
    assert rc == 0
    confirmed = json.loads(capsys.readouterr().out)
    assert confirmed["confirmed"] == 1

    rc = cli_main(["--config", str(conf), "plan", "--task", task.task_id, "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["plan"]["validation_status"] == "DRAFT"
    assert out["preview"]["copy_count"] == 1 and out["preview"]["target_exists"] is False
    assert not os.path.lexists(out["plan"]["target_root"])

    rc = cli_main(["--config", str(conf), "plan-show", "--plan-id", out["plan"]["plan_id"], "--json"])
    assert rc == 0
    pv = json.loads(capsys.readouterr().out)
    assert pv["stale"] is False and pv["is_latest_plan"] is True

    # error path returns non-zero with code on stdout JSON
    rc = cli_main(["--config", str(conf), "review", "--task", task.task_id, "--file-id", "nope", "--action", "skip", "--json"])
    assert rc == 2
    err = json.loads(capsys.readouterr().out)
    assert err["code"] == "FILE_NOT_FOUND"


def test_plan_preserves_system_file_skip_reason(tmp_path) -> None:
    """A file skipped by a system rule keeps its own skip_reason (SYSTEM_FILE),
    not the generic USER_SKIPPED."""
    task = seed_task(tmp_path, goal="整理")
    task.add("合同/采购合同.docx", contract_profile())
    # simulate the scanner marking a system file SKIPPED/SYSTEM_FILE
    task.add(".DS_Store", None, status="SKIPPED", skip_reason="SYSTEM_FILE", detected_type="dsstore")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    rows = decisions_with_files(task.store, task.task_id)
    proposed = [r["file_id"] for r in rows if r["review_state"] == "PROPOSED"]
    if proposed:
        rev = task.store.get_task(task.task_id)["revision"]
        batch_confirm(task.store, task.cfg, task.task_id, proposed, expected_revision=rev)
    out = build_plan_draft(task.store, task.cfg, task.task_id)
    skip = {e["source_rel"]: e.get("skip_reason") for e in out["plan"]["entries"] if e["operation"] == "SKIP"}
    assert skip.get(".DS_Store") == "SYSTEM_FILE", skip


def test_plan_preserves_system_file_skip_reason(tmp_path) -> None:
    """A file skipped by a system rule keeps its own skip_reason (SYSTEM_FILE),
    not the generic USER_SKIPPED."""
    task = seed_task(tmp_path, goal="整理")
    task.add("合同/采购合同.docx", contract_profile())
    # simulate the scanner marking a system file SKIPPED/SYSTEM_FILE
    task.add(".DS_Store", None, status="SKIPPED", skip_reason="SYSTEM_FILE", detected_type="dsstore")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    rows = decisions_with_files(task.store, task.task_id)
    proposed = [r["file_id"] for r in rows if r["review_state"] == "PROPOSED"]
    if proposed:
        rev = task.store.get_task(task.task_id)["revision"]
        batch_confirm(task.store, task.cfg, task.task_id, proposed, expected_revision=rev)
    out = build_plan_draft(task.store, task.cfg, task.task_id)
    skip = {e["source_rel"]: e.get("skip_reason") for e in out["plan"]["entries"] if e["operation"] == "SKIP"}
    assert skip.get(".DS_Store") == "SYSTEM_FILE", skip
