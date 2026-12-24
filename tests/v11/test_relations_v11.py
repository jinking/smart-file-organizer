"""V1.1 cross-file relations and global classification validation."""
from __future__ import annotations

from backend.classification.relations import (
    RELATION_TYPES,
    build_relations,
    refresh_task_relations,
    validate_global_classification,
)


def _file(fid, name, sha=None, size=10):
    return {
        "id": fid, "task_id": "t1", "kind": "file", "original_name": name,
        "relative_path": f"raw/{name}", "sha256": sha or (fid.encode().hex() * 32)[:64], "size": size,
    }


def _ev(field, quote, source="TEXT_SEGMENT", ref="s1", locator="lines 1"):
    return {"field": field, "source": source, "source_ref": ref, "quote": quote, "locator": locator}


def _prof(doc_type, title, *, orgs=(), projects=(), version=None, evidence=None, basis="CONTENT"):
    evs = list(evidence or [])
    if doc_type:
        evs.append(_ev("document_type", doc_type))
    if title:
        evs.append(_ev("title", title))
    for o in orgs:
        evs.append(_ev("entities.organizations", o))
    for p in projects:
        evs.append(_ev("entities.projects", p))
    if version:
        evs.append(_ev("version", version))
    return {
        "profile": {
            "document_type": doc_type, "title": title, "version": version, "basis": basis,
            "entities": {"organizations": list(orgs), "persons": [], "projects": list(projects), "products": [], "models": []},
            "evidence": evs,
        },
        "basis": basis,
    }


def _ext(text, *, source_method="text"):
    return {"segments": [{"segment_id": "s1", "text": text, "locator": "lines 1-20", "source_method": source_method}], "extraction_status": "SUCCESS"}


def _by_type(rels):
    out = {}
    for r in rels:
        out.setdefault(r["relation_type"], []).append(r)
    return out


def test_all_six_relation_types_have_traceable_evidence() -> None:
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
    extractions = {"sim1": _ext(shared_text), "sim2": _ext(shared_text + " 补充：检测报告待提交。")}
    rels = build_relations(task_id="t1", files=files, profiles=profiles, extractions=extractions)
    found = {r["relation_type"] for r in rels}
    assert set(RELATION_TYPES) <= found, found
    assert found == set(RELATION_TYPES)
    for r in rels:
        assert r["evidence"], r
        for ev in r["evidence"]:
            assert ev["file_id"] in {r["file_a"], r["file_b"]}
            assert ev["source"] and ev["quote"]
        assert r["file_a"] != r["file_b"]
        assert r["summary"]
    bt = _by_type(rels)
    assert bt["exact_duplicate"][0]["evidence"][0]["source"] == "SHA256"
    assert any("医疗设备采购项目" in r["summary"] for r in bt["same_project"])
    assert any("上海明远医疗设备有限公司" in r["summary"] for r in bt["same_organization"])
    assert any("招标文件" in r["summary"] and "合同" in r["summary"] for r in bt["companion_material"])
    assert any("项目方案" in r["summary"] for r in bt["version_relation"])
    sim = bt["similar_content"][0]
    assert sim["detail"]["metrics"]["cosine"] >= 0.62
    assert sim["detail"]["metrics"]["shared_token_count"] >= 10


def test_relations_require_evidence_and_ignore_metadata_only_similarity() -> None:
    # same organisation values without any evidence must not create a relation
    p_no_ev = {"profile": {"document_type": "合同", "title": "a", "entities": {"organizations": ["某公司"], "projects": []}, "evidence": []}, "basis": "CONTENT"}
    files = [_file("a", "a.docx"), _file("b", "b.docx")]
    rels = build_relations(task_id="t1", files=files, profiles={"a": p_no_ev, "b": p_no_ev}, extractions={})
    assert all(r["relation_type"] != "same_organization" for r in rels)
    # metadata-only files never participate in content similarity
    long_text = "合同正文" * 80
    profiles = {
        "a": _prof("合同", "a", basis="METADATA"),
        "b": _prof("合同", "b", basis="METADATA"),
    }
    for p in profiles.values():
        p["profile"]["content_parsed"] = False
    rels2 = build_relations(task_id="t1", files=files, profiles=profiles, extractions={"a": _ext(long_text), "b": _ext(long_text)})
    assert all(r["relation_type"] != "similar_content" for r in rels2)


def test_global_validation_reports_all_issue_types() -> None:
    taxonomy = {
        "categories": [
            {"category_id": "c1", "name": "合同", "parent_id": None},
            {"category_id": "c2", "name": "合同", "parent_id": None},  # duplicate name
            {"category_id": "c3", "name": "PDF", "parent_id": "p"},  # mixed sibling dimension
            {"category_id": "c4", "name": "检测报告", "parent_id": "p"},
            {"category_id": "c5", "name": "采购合同", "parent_id": "p"},  # overlap with 合同? different parent; use same parent as overlap
        ],
    }
    taxonomy["categories"].append({"category_id": "c6", "name": "采购", "parent_id": "p2"})
    taxonomy["categories"].append({"category_id": "c7", "name": "采购合同", "parent_id": "p2"})
    taxonomy["categories"].append({"category_id": "c8", "name": "合同", "parent_id": "p2"})
    files = [_file(str(i), f"{i}.txt") for i in range(1, 7)]
    profiles = {f["id"]: _prof("合同", f["original_name"], orgs=["同公司"], projects=["同项目"]) for f in files}
    # build a same_project relation between f1 and f2
    rels = build_relations(task_id="t1", files=files[:2], profiles={k: profiles[k] for k in ("1", "2")}, extractions={})
    assert any(r["relation_type"] == "same_project" for r in rels)
    decisions = [
        {"file_id": "1", "category_id": "c1", "review_state": "USER_CONFIRMED"},
        {"file_id": "2", "category_id": "c2", "review_state": "USER_CONFIRMED"},  # split related files
        {"file_id": "3", "category_id": None, "review_state": "NEEDS_REVIEW"},  # uncategorised
        {"file_id": "4", "category_id": "c4", "review_state": "PROPOSED"},
        {"file_id": "5", "category_id": "ghost", "review_state": "PROPOSED"},  # invalid category id
        # file "6" intentionally missing a decision
    ]
    unsupported = [{"id": "bad", "relation_type": "same_project", "file_a": "1", "file_b": "2", "evidence": []}]
    out = validate_global_classification(
        task_id="t1", taxonomy=taxonomy, taxonomy_version=1, files=files, decisions=decisions,
        profiles=profiles, relations=rels + unsupported,
    )
    codes = {i["code"] for i in out["issues"]}
    assert {"DUPLICATE_CATEGORY", "SIBLING_DIMENSION_INCONSISTENT", "SIBLING_OVERLAP", "RELATED_FILES_SPLIT", "UNCATEGORIZED_FILE", "MISSING_DECISION", "UNSUPPORTED_RELATION"} <= codes
    assert out["counts"]["split_related"] >= 1
    assert out["counts"]["duplicate_categories"] >= 1
    assert out["counts"]["missing_decision"] == 1
    assert out["counts"]["unsupported_relations"] == 1
    assert out["single_primary_location"] is True
    split = next(i for i in out["issues"] if i["code"] == "RELATED_FILES_SPLIT")
    assert split["evidence"] and split["relation_type"] == "same_project"


def test_refresh_persists_relations_and_validation(tmp_path) -> None:
    from backend.classification.classify import classify_task
    from backend.classification.taxonomy import confirm_taxonomy, generate_taxonomy
    from tests.p2.test_classify_review import contract_profile
    from tests.p2.util import FakeP2Provider, seed_task, setup_confirmed_taxonomy

    task = seed_task(tmp_path)
    p1 = contract_profile()
    p2 = contract_profile(title="补充协议", document_type="补充合同", identifiers={"document_number": None, "contract_number": "HT-2026-002"})
    org_ev = {"field": "entities.organizations", "source": "TEXT_SEGMENT", "source_ref": "seg-1", "quote": "示例引用", "locator": "paragraph:1"}
    p1["evidence"].append(org_ev)
    p2["evidence"].append(org_ev)
    task.add("合同/采购合同.docx", p1, content="contract body A")
    task.add("合同/补充协议.docx", p2, content="contract body B")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    out = classify_task(task.store, task.cfg, task.task_id, provider=prov)
    rels = task.store.list_file_relations(task.task_id)
    assert rels, "relations must be persisted after classification"
    types = {r["relation_type"] for r in rels}
    assert "same_organization" in types
    for r in rels:
        assert r["evidence"]
    validation = task.store.latest_global_validation(task.task_id)
    assert validation is not None
    assert validation["payload"]["single_primary_location"] is True
    assert "relations" in out and "global_validation" in out
    assert out["relations"]
    # classify_task returns the relation summary dict, not the relation list.
    assert out["global_validation"]["relations"]["total"] == out["relations"]["total"]
    assert out["global_validation"]["relations"]["by_type"] == out["relations"]["by_type"]
    assert out["relations"]["total"] == len(rels)
    # no source/target writes; relation refresh only touches the app DB
    assert all((task.src / rel).is_file() for rel in ("合同/采购合同.docx", "合同/补充协议.docx"))
