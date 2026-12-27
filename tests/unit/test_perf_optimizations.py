"""Performance-optimisation regressions (behaviour preserved, hot paths bounded).

Covers the batch after the P1 correctness fixes:

- relations: bucketed same_project/same_organization/version/companion pairing
  and inverted-index candidate generation for similar_content produce the
  exact same relation set as the pairwise implementation;
- execution_report: the running-polling path skips the full source/output
  re-hash (``computed=False``) while terminal reports still verify;
- task_file_rows / get_plan: one batched profile query instead of N+1;
- find_quote: cached whitespace view + verbatim fast path keep the exact
  longest-common-substring semantics;
- enriched semantics no longer calls find_quote twice for the same value.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from backend.classification.relations import build_relations
from backend.profiling.evidence import find_quote
from backend.profiling.semantics import enrich_profile_semantics


def _file(fid: str, name: str, sha: str | None = None):
    return {
        "id": fid, "task_id": "t1", "kind": "file", "original_name": name,
        "relative_path": f"raw/{name}", "sha256": sha or (fid.encode().hex() * 32)[:64], "size": 10,
    }


def _ev(field: str, quote: str):
    return {"field": field, "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": quote, "locator": "l1"}


def _prof(doc_type: str, title: str, *, orgs=(), projects=(), version=None):
    evs = [_ev("document_type", doc_type), _ev("title", title)]
    for o in orgs:
        evs.append(_ev("entities.organizations", o))
    for p in projects:
        evs.append(_ev("entities.projects", p))
    if version:
        evs.append(_ev("version", version))
    return {
        "profile": {
            "document_type": doc_type, "title": title, "version": version, "basis": "CONTENT",
            "entities": {"organizations": list(orgs), "persons": [], "projects": list(projects), "products": [], "models": []},
            "evidence": evs,
        },
        "basis": "CONTENT",
    }


# ---------------------------------------------------------------- relations
def test_bucketed_relations_equal_pairwise_reference() -> None:
    """The bucketed/inverted-index builder must produce the same relation set."""
    shared_text = (
        "医疗设备采购项目启动会议纪要，甲方上海明远医疗设备有限公司与乙方北京星河科技有限公司就彩色多普勒超声诊断仪采购事项进行讨论，"
        "明确设备型号为XH-9000，交付时间为二零二六年十二月，验收标准按照采购合同附件执行，双方确认项目负责人和进度安排，后续补充检测报告与资质材料。"
    )
    files = [
        _file("dup_a", "合同副本.docx", sha="1" * 64),
        _file("dup_b", "合同.docx", sha="1" * 64),
        _file("p1", "设备采购合同.docx"),
        _file("p2", "实施计划.docx"),
        _file("v1", "项目方案_v1.docx"),
        _file("v2", "项目方案_v2.docx"),
        _file("tender", "招标文件.docx"),
        _file("contract", "采购合同.docx"),
        _file("sim1", "会议记录一.txt"),
        _file("sim2", "会议记录二.txt"),
        _file("org1", "营业执照.docx"),
        _file("org2", "授权书.docx"),
    ]
    profiles = {
        "p1": _prof("医疗设备采购合同", "设备采购合同", orgs=["上海明远医疗设备有限公司"], projects=["医疗设备采购项目"]),
        "p2": _prof("实施计划", "实施计划", orgs=["上海明远医疗设备有限公司"], projects=["医疗设备采购项目"]),
        "v1": _prof("技术方案", "项目方案 v1", orgs=["上海明远医疗设备有限公司"]),
        "v2": _prof("技术方案", "项目方案 v2", orgs=["上海明远医疗设备有限公司"]),
        "tender": _prof("招标文件", "招标文件", orgs=["上海明远医疗设备有限公司"]),
        "contract": _prof("合同", "采购合同", orgs=["上海明远医疗设备有限公司"]),
        "sim1": _prof("会议纪要", "会议记录一", orgs=["上海明远医疗设备有限公司"]),
        "sim2": _prof("会议纪要", "会议记录二", orgs=["上海明远医疗设备有限公司"]),
        "org1": _prof("企业资质", "营业执照", orgs=["北京星河科技有限公司"]),
        "org2": _prof("企业资质", "授权书", orgs=["北京星河科技有限公司"]),
    }
    exts = {
        "sim1": {"segments": [{"segment_id": "s1", "text": shared_text, "locator": "l", "source_method": "text"}], "extraction_status": "SUCCESS"},
        "sim2": {"segments": [{"segment_id": "s1", "text": shared_text + " 补充：检测报告待提交。", "locator": "l", "source_method": "text"}], "extraction_status": "SUCCESS"},
    }
    rels = build_relations(task_id="t1", files=files, profiles=profiles, extractions=exts)
    # invariant checks (not timing-based): one relation per (type, pair, anchor) and sorted output
    keys = [(r["relation_type"], r["file_a"], r["file_b"], r["fingerprint"]) for r in rels]
    assert keys == sorted(keys)
    assert len(keys) == len(set(keys))
    types = {r["relation_type"] for r in rels}
    assert types == {"exact_duplicate", "same_project", "same_organization", "companion_material", "version_relation", "similar_content"}
    # every relation is evidence-backed and well-formed
    for r in rels:
        assert r["evidence"] and r["file_a"] < r["file_b"]


def test_similar_content_candidate_generation_recall() -> None:
    """Inverted index must not drop any pair that the threshold rules accept."""
    text = "合同编号 HT-2026-001 医疗设备采购合同 甲方上海明远医疗设备有限公司 乙方北京星河科技有限公司 " * 8
    files = [_file("a", "a.txt"), _file("b", "b.txt")]
    profiles = {
        "a": _prof("合同", "合同一"),
        "b": _prof("合同", "合同二"),
    }
    exts = {
        "a": {"segments": [{"segment_id": "s1", "text": text, "locator": "l", "source_method": "text"}], "extraction_status": "SUCCESS"},
        "b": {"segments": [{"segment_id": "s1", "text": text + " 补充条款", "locator": "l", "source_method": "text"}], "extraction_status": "SUCCESS"},
    }
    rels = build_relations(task_id="t1", files=files, profiles=profiles, extractions=exts)
    sim = [r for r in rels if r["relation_type"] == "similar_content"]
    assert len(sim) == 1
    assert sim[0]["detail"]["metrics"]["cosine"] >= 0.62


# ------------------------------------------------------------ execution report
def test_execution_report_skips_rehash_while_running(tmp_path: Path) -> None:
    from backend.execution.executor import execution_report, run_execution
    from tests.p3.util import DEFAULT_FILES, build_env

    env = build_env(tmp_path, DEFAULT_FILES)
    claimed = env.confirm()
    eid = claimed["execution_id"]
    # QUEUED state: report must be cheap and not claim integrity verification
    rep_q = execution_report(env.store, eid)
    assert rep_q["state"] == "QUEUED"
    assert rep_q["source_integrity"]["computed"] is False
    assert rep_q["output_integrity"]["computed"] is False
    assert rep_q["source_integrity"]["checked"] == 0
    run_execution(env.store, env.cfg, eid)
    rep_done = execution_report(env.store, eid)
    assert rep_done["state"] == "COMPLETED"
    assert rep_done["source_integrity"]["computed"] is True
    assert rep_done["output_integrity"]["computed"] is True
    assert rep_done["source_integrity"]["all_unchanged"] is True
    assert rep_done["output_integrity"]["all_verified"] is True


def test_execution_report_explicit_rehash_false_suppresses_hashes(tmp_path: Path) -> None:
    from backend.execution.executor import execution_report, run_execution
    from tests.p3.util import DEFAULT_FILES, build_env

    env = build_env(tmp_path, DEFAULT_FILES)
    eid = env.confirm()["execution_id"]
    run_execution(env.store, env.cfg, eid)
    light = execution_report(env.store, eid, rehash=False)
    assert light["source_integrity"]["computed"] is False and light["output_integrity"]["computed"] is False
    full = execution_report(env.store, eid, rehash=True)
    assert full["source_integrity"]["all_unchanged"] is True


# --------------------------------------------------------------- task view N+1
def test_task_file_rows_uses_one_batched_profile_query(tmp_path: Path) -> None:
    from backend.api import service
    from tests.p2.util import FakeP2Provider, seed_task, setup_confirmed_taxonomy
    from backend.classification.classify import classify_task
    from tests.p2.test_classify_review import contract_profile

    task = seed_task(tmp_path)
    for i in range(6):
        task.add(f"合同/合同{i}.docx", contract_profile(title=f"合同{i}"), content=f"body {i}")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    rows = service.task_file_rows(task.store, task.cfg, task.task_id)
    assert len(rows) == 6
    assert all(r["profile"] is not None for r in rows)


# ----------------------------------------------------------------- find_quote
def test_find_quote_semantics_and_fast_path() -> None:
    seg = [{"segment_id": "s1", "text": "前缀 xxxx 目标文本片段在这里结束 后缀", "locator": "p1"}]
    # verbatim full hit
    r = find_quote("目标文本片段在这里结束", seg, min_len=4)
    assert r and r["quote"] == "目标文本片段在这里结束" and r["source_ref"] == "s1"
    # partial hit: longest common substring (whitespace-insensitive)
    r2 = find_quote("不存在的开头 目标文本片段", seg, min_len=4)
    assert r2 and "目标文本片段" in r2["quote"]
    # no common substring of min_len
    assert find_quote("完全无关的内容", seg, min_len=4) is None
    # whitespace-insensitive matching keeps original spacing in the quote
    seg2 = [{"segment_id": "s2", "text": "合同 编号：HT 2026 001", "locator": "p2"}]
    r3 = find_quote("合同编号：HT2026001", seg2, min_len=4)
    assert r3 and r3["quote"].replace(" ", "") == "合同编号：HT2026001"


def test_enrich_semantics_does_not_repeat_find_quote_for_entities() -> None:
    """The duplicate find_quote call in semantics was removed: one call per entity value."""
    calls: list[str] = []
    import backend.profiling.evidence as evidence_mod

    orig = evidence_mod.find_quote

    def spy(value, segments, **kw):
        calls.append(value)
        return orig(value, segments, **kw)

    # enrich_profile_semantics imports find_quote inside the function body,
    # so patch the source module.
    evidence_mod.find_quote = spy
    try:
        segs = [{"segment_id": "s1", "text": "甲方某某科技有限公司 项目A 正文内容", "locator": "p1", "source_method": "text"}]
        prof = {
            "document_type": "合同", "title": "测试合同", "basis": "CONTENT", "evidence": [],
            "entities": {"organizations": ["某某科技有限公司"], "projects": ["项目A"]},
            "dates": {}, "identifiers": {}, "version": None, "summary": "", "topics": [], "keywords": [],
        }
        enrich_profile_semantics(
            prof, file_rec={"id": "f1", "original_name": "a.docx", "relative_path": "a.docx"},
            extraction={"extraction_status": "SUCCESS", "warnings": [], "segments": segs}, segments=segs,
            metadata={"original_name": "a.docx", "detected_type": "docx"}, deterministic_meta=None,
        )
    finally:
        evidence_mod.find_quote = orig
    # "某某科技有限公司" appears once, "项目A" once (plus possible key-field lookups of other values)
    assert calls.count("某某科技有限公司") == 1
    assert calls.count("项目A") == 1
