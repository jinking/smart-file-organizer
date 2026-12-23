"""T-11: rule baseline, model review, server flags, conflicts, review ops and audit."""
from __future__ import annotations

import pytest

from backend.classification.classify import classify_task, decisions_with_files, rule_baseline, build_category_profiles
from backend.classification.errors import ClassificationError
from backend.classification.review import batch_confirm, review_file, review_queue
from backend.classification.taxonomy import generate_taxonomy, edit_taxonomy, confirm_taxonomy
from tests.p2.util import FakeP2Provider, make_profile, seed_task, setup_confirmed_taxonomy


def contract_profile(**kw):
    base = dict(
        document_type="医疗设备采购合同",
        title="医疗设备采购合同",
        summary="甲方北京星河科技有限公司与乙方上海明远医疗设备有限公司签订医疗设备采购合同，合同编号 HT-2026-001，采购超声诊断仪。",
        domain="医疗",
        business_purpose="采购归档",
        topics=["采购", "医疗设备"],
        keywords=["合同", "超声诊断仪"],
        entities={
            "organizations": ["上海明远医疗设备有限公司"],
            "persons": [],
            "projects": [],
            "products": ["彩色多普勒超声诊断仪"],
            "models": ["XH-9000"],
        },
        dates={"issue_date": "2026-12-01", "signed_date": "2026-12-01", "expiry_date": None},
        identifiers={"document_number": None, "contract_number": "HT-2026-001"},
    )
    base.update(kw)
    return make_profile("x", **base)


def meeting_profile(**kw):
    base = dict(
        document_type="会议纪要",
        title="医疗设备采购项目启动会会议纪要",
        summary="会议纪要：2026年12月1日召开医疗设备采购项目启动会，讨论项目分工与进度安排。",
        domain="医疗",
        topics=["会议", "项目管理"],
        keywords=["会议纪要", "启动会"],
        dates={"issue_date": "2026-12-01", "signed_date": None, "expiry_date": None},
    )
    base.update(kw)
    return make_profile("x", **base)


def generic_profile(**kw):
    base = dict(
        document_type="项目资料汇编",
        title="杂项汇编",
        summary="若干项目的杂项材料汇编。",
        domain="综合",
        topics=["综合"],
        keywords=["汇编"],
    )
    base.update(kw)
    return make_profile("x", **base)


def metadata_profile(**kw):
    base = dict(
        document_type="未知对象",
        title="blob.xyz",
        summary=None,
        domain=None,
        topics=[],
        keywords=[],
        basis="METADATA",
        evidence=[
            {
                "field": "title",
                "source": "METADATA",
                "source_ref": "original_name",
                "quote": "blob.xyz",
                "locator": "original_name",
            }
        ],
        needs_review=True,
        review_reasons=["METADATA_ONLY_NO_TEXT"],
    )
    base.update(kw)
    return make_profile("x", **base)


def _setup(tmp_path, profiles: dict[str, dict], *, goal: str = "", provider: FakeP2Provider | None = None):
    task = seed_task(tmp_path, goal=goal)
    for rel, prof in profiles.items():
        task.add(rel, prof)
    setup = setup_confirmed_taxonomy(task, provider=provider)
    return task, setup["provider"], setup["taxonomy"]


def test_rule_baseline_proposes_clear_item_without_model_call(tmp_path) -> None:
    task, provider, taxonomy = _setup(tmp_path, {"合同/设备采购合同.docx": contract_profile()})
    res = classify_task(task.store, task.cfg, task.task_id, provider=provider)
    assert provider.count("classify_file") == 0
    assert res["run"]["rule"] == 1 and res["run"]["model"] == 0
    rows = decisions_with_files(task.store, task.task_id)
    assert len(rows) == 1
    d = rows[0]
    assert d["category_id"] == "cat-contract"
    assert d["review_state"] == "PROPOSED" and d["needs_review"] is False
    assert d["source"] == "RULE"
    assert d["evidence_refs"]  # traceable to profile evidence
    assert "结构化规则基线" in d["rationale"]
    assert res["counts"]["proposed"] == 1


def test_rule_baseline_direct_scores_and_ambiguity_detection(tmp_path) -> None:
    from tests.p1.util import make_cfg

    cfg = make_cfg(tmp_path)
    tx = {
        "categories": [
            {"category_id": "a", "name": "合同", "definition": "采购合同 协议", "include_rules": ["合同"], "exclude_rules": []},
            {"category_id": "b", "name": "合同副本", "definition": "采购合同 协议", "include_rules": ["合同"], "exclude_rules": []},
        ]
    }
    cps = build_category_profiles(tx)
    rule = rule_baseline(contract_profile(), cps, cfg)
    assert rule["top1"]["score"] > 0
    assert rule["rule_eligible"] is False  # identical categories -> margin 0
    assert len(rule["candidates"]) == 2


def test_classify_requires_confirmed_taxonomy_and_consent(tmp_path) -> None:
    task = seed_task(tmp_path)
    task.add("合同/采购合同.docx", contract_profile())
    prov = FakeP2Provider()
    generate_taxonomy(task.store, task.cfg, task.task_id, provider=prov)
    with pytest.raises(ClassificationError) as ei:
        classify_task(task.store, task.cfg, task.task_id, provider=prov)
    assert ei.value.code == "TAXONOMY_NOT_CONFIRMED"

    task2, prov2, _ = _setup(tmp_path / "t2", {"合同/采购合同.docx": contract_profile()})
    task2.store.revoke_consents(task2.task_id)
    with pytest.raises(ClassificationError) as ei:
        classify_task(task2.store, task2.cfg, task2.task_id, provider=prov2)
    assert ei.value.code == "REMOTE_CONSENT_REQUIRED"


def test_metadata_only_goes_to_model_and_requires_review(tmp_path) -> None:
    task, provider, _ = _setup(tmp_path, {"未知/blob.xyz": metadata_profile()})
    res = classify_task(task.store, task.cfg, task.task_id, provider=provider)
    assert provider.count("classify_file") == 1
    d = decisions_with_files(task.store, task.task_id)[0]
    assert d["source"] == "MODEL"
    assert d["review_state"] == "NEEDS_REVIEW"
    assert "METADATA_ONLY_INFERENCE" in d["review_reasons"]
    assert res["counts"]["needs_review"] == 1


def test_model_null_category_is_needs_review(tmp_path) -> None:
    task, provider, _ = _setup(tmp_path, {"杂项/汇编.txt": generic_profile()})
    provider.classify_mode = "null_category"
    classify_task(task.store, task.cfg, task.task_id, provider=provider)
    d = decisions_with_files(task.store, task.task_id)[0]
    assert d["category_id"] is None
    assert d["review_state"] == "NEEDS_REVIEW"
    assert "NO_RELIABLE_CATEGORY" in d["review_reasons"]
    assert "AMBIGUOUS" in d["review_reasons"]


def test_model_hallucinated_category_repaired_or_isolated(tmp_path) -> None:
    # fail twice -> server refuses category and forces NEEDS_REVIEW
    task, provider, _ = _setup(tmp_path, {"杂项/汇编.txt": generic_profile()})
    provider.classify_mode = "hallucinate_category"
    res = classify_task(task.store, task.cfg, task.task_id, provider=provider)
    assert provider.count("classify_file") == 2  # original + one repair
    d = decisions_with_files(task.store, task.task_id)[0]
    assert d["review_state"] == "NEEDS_REVIEW"
    assert any(r.startswith("MODEL_FAILED:") for r in d["review_reasons"])
    assert d["category_id"] in (None, "cat-other")
    assert res["run"]["model_failed"] == 1

    # fail once, repair succeeds
    task2, provider2, _ = _setup(tmp_path / "t2", {"杂项/汇编.txt": generic_profile()})
    provider2.classify_mode = "hallucinate_once"
    classify_task(task2.store, task2.cfg, task2.task_id, provider=provider2)
    assert provider2.count("classify_file") == 2
    d2 = decisions_with_files(task2.store, task2.task_id)[0]
    assert d2["source"] == "MODEL"
    assert d2["category_id"] == "cat-other"
    assert d2["review_state"] == "PROPOSED"


def test_invalid_evidence_refs_are_dropped_and_flagged(tmp_path) -> None:
    task, provider, _ = _setup(tmp_path, {"杂项/汇编.txt": generic_profile()})
    provider.classify_mode = "bad_evidence"
    classify_task(task.store, task.cfg, task.task_id, provider=provider)
    d = decisions_with_files(task.store, task.task_id)[0]
    assert d["evidence_refs"] == []
    assert "INVALID_EVIDENCE_REF" in d["review_reasons"]
    assert "MISSING_EVIDENCE_REF" in d["review_reasons"]
    assert d["review_state"] == "NEEDS_REVIEW"
    assert d["server_fields"]["dropped_evidence_refs"] == ["seg-999"]

    task2, provider2, _ = _setup(tmp_path / "t2", {"杂项/汇编.txt": generic_profile()})
    provider2.classify_mode = "partial_bad_evidence"
    classify_task(task2.store, task2.cfg, task2.task_id, provider=provider2)
    d2 = decisions_with_files(task2.store, task2.task_id)[0]
    assert d2["evidence_refs"] == ["document_type"]
    assert "INVALID_EVIDENCE_REF" in d2["review_reasons"]
    assert d2["review_state"] == "NEEDS_REVIEW"
    assert d2["server_fields"]["dropped_evidence_refs"] == ["seg-999"]


def test_model_review_flag_and_exclude_conflict(tmp_path) -> None:
    task, provider, _ = _setup(tmp_path, {"杂项/汇编.txt": generic_profile()})
    provider.classify_needs_review = True
    classify_task(task.store, task.cfg, task.task_id, provider=provider)
    d = decisions_with_files(task.store, task.task_id)[0]
    assert d["review_state"] == "NEEDS_REVIEW" and "FAKE_UNCERTAIN" in d["review_reasons"]

    # declared type contains 采购合同 (BOTH categories' exclude rules contradict the type,
    # so the rule baseline abstains); the model forces 会议纪要, server flags the conflict.
    conflict_prof = meeting_profile(
        document_type="合同会议纪要",
        title="采购合同评审会议纪要",
        summary="会议纪要：讨论采购合同条款与医疗设备验收方案。",
        keywords=["会议纪要", "合同"],
    )
    task2, provider2, _ = _setup(tmp_path / "t2", {"会议/纪要.txt": conflict_prof})
    provider2.classify_mode = "exclude_conflict"
    classify_task(task2.store, task2.cfg, task2.task_id, provider=provider2)
    d2 = decisions_with_files(task2.store, task2.task_id)[0]
    assert d2["category_id"] == "cat-meeting"
    assert "CATEGORY_CONFLICT" in d2["review_reasons"]
    assert d2["review_state"] == "NEEDS_REVIEW"


def test_error_and_skipped_files_keep_explicit_states(tmp_path) -> None:
    task = seed_task(tmp_path)
    task.add("合同/采购合同.docx", contract_profile())
    task.add("坏件/broken.docx", None, status="ERROR", error="EXTRACT_FAILED:BROKEN", detected_type="docx")
    task.add("Demo.app", None, kind="package_dir", status="SKIPPED", skip_reason="PACKAGE_DIRECTORY", detected_type="package_directory")
    task.add("链接.txt", None, kind="symlink", status="EXCLUDED", skip_reason="SYMLINK")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    res = classify_task(task.store, task.cfg, task.task_id, provider=prov)
    rows = {r["relative_path"]: r for r in decisions_with_files(task.store, task.task_id)}
    assert set(rows) == {"合同/采购合同.docx", "坏件/broken.docx", "Demo.app", "链接.txt"}
    assert rows["合同/采购合同.docx"]["review_state"] == "PROPOSED"
    broken = rows["坏件/broken.docx"]
    assert broken["review_state"] == "NEEDS_REVIEW" and "PARSE_FAILED" in broken["review_reasons"]
    assert broken["category_id"] is None and broken["source"] == "SYSTEM"
    assert rows["Demo.app"]["review_state"] == "SKIPPED" and rows["Demo.app"]["needs_review"] is False
    assert rows["链接.txt"]["review_state"] == "SKIPPED"
    assert any(r.startswith("NOT_CLASSIFIED:PACKAGE_DIRECTORY") for r in rows["Demo.app"]["review_reasons"])
    assert res["counts"]["by_review_state"] == {"PROPOSED": 1, "NEEDS_REVIEW": 1, "SKIPPED": 2}
    # batch confirm must reject skipped/error items (atomic, nothing changed)
    with pytest.raises(ClassificationError) as ei:
        batch_confirm(task.store, task.cfg, task.task_id, [task.fid("合同/采购合同.docx"), task.fid("坏件/broken.docx")],
                      expected_revision=task.store.get_task(task.task_id)["revision"])
    assert ei.value.code == "UNRESOLVED_REVIEW"
    rows_after = {r["relative_path"]: r for r in decisions_with_files(task.store, task.task_id)}
    assert rows_after["合同/采购合同.docx"]["review_state"] == "PROPOSED"


def test_batch_confirm_and_review_actions_audit(tmp_path) -> None:
    task, provider, taxonomy = _setup(
        tmp_path,
        {
            "合同/采购合同.docx": contract_profile(),
            "会议/纪要.docx": meeting_profile(),
            "未知/blob.xyz": metadata_profile(),
        },
    )
    classify_task(task.store, task.cfg, task.task_id, provider=provider)
    rows = {r["relative_path"]: r for r in decisions_with_files(task.store, task.task_id)}
    assert rows["合同/采购合同.docx"]["review_state"] == "PROPOSED"
    assert rows["会议/纪要.docx"]["review_state"] == "PROPOSED"
    meta = rows["未知/blob.xyz"]
    assert meta["review_state"] == "NEEDS_REVIEW"
    queue = review_queue(task.store, task.task_id)
    assert [q["file_id"] for q in queue] == [meta["file_id"]]

    rev = task.store.get_task(task.task_id)["revision"]
    # batch containing NEEDS_REVIEW item is rejected atomically
    with pytest.raises(ClassificationError) as ei:
        batch_confirm(task.store, task.cfg, task.task_id,
                      [rows["合同/采购合同.docx"]["file_id"], meta["file_id"]], expected_revision=rev)
    assert ei.value.code == "UNRESOLVED_REVIEW"
    assert task.store.get_task(task.task_id)["revision"] == rev
    assert task.store.get_decision(taxonomy["id"], meta["file_id"])["review_state"] == "NEEDS_REVIEW"

    # stale revision conflict
    with pytest.raises(ClassificationError) as ei:
        batch_confirm(task.store, task.cfg, task.task_id, [rows["合同/采购合同.docx"]["file_id"]], expected_revision=rev - 1)
    assert ei.value.code == "REVISION_CONFLICT"

    ok = batch_confirm(task.store, task.cfg, task.task_id,
                       [rows["合同/采购合同.docx"]["file_id"], rows["会议/纪要.docx"]["file_id"]], expected_revision=rev)
    assert ok["confirmed"] == 2 and ok["revision"] == rev + 1
    # idempotent batch again -> no revision bump
    again = batch_confirm(task.store, task.cfg, task.task_id,
                          [rows["合同/采购合同.docx"]["file_id"]], expected_revision=rev + 1)
    assert again["confirmed"] == 0 and again["noop_already_confirmed"] == 1 and again["revision"] == rev + 1

    # cannot confirm a NEEDS_REVIEW item without explicit resolution
    with pytest.raises(ClassificationError) as ei:
        review_file(task.store, task.cfg, task.task_id, meta["file_id"], expected_revision=rev + 1, action="confirm")
    assert ei.value.code == "UNRESOLVED_REVIEW"
    # invalid category rejected
    with pytest.raises(ClassificationError) as ei:
        review_file(task.store, task.cfg, task.task_id, meta["file_id"], expected_revision=rev + 1,
                    action="set_category", category_id="cat-nope")
    assert ei.value.code == "CATEGORY_NOT_FOUND"
    # invalid names rejected
    for bad in ("", "a/b.txt", "x" * 201):
        with pytest.raises(ClassificationError) as ei:
            review_file(task.store, task.cfg, task.task_id, meta["file_id"], expected_revision=rev + 1,
                        action="set_category", category_id="cat-other", name=bad)
        assert ei.value.code == "INVALID_NAME"

    # explicit resolution records USER override, clears review flags, bumps revision
    resolved = review_file(task.store, task.cfg, task.task_id, meta["file_id"], expected_revision=rev + 1,
                           action="set_category", category_id="cat-other", name="未知文件归档")
    assert resolved["revision"] == rev + 2
    d = resolved["decision"]
    assert d["review_state"] == "USER_CONFIRMED" and d["needs_review"] is False and d["review_reasons"] == []
    assert d["server_fields"]["user_override"]["category_id"] == "cat-other"
    assert d["server_fields"]["name_override"] == "未知文件归档"
    # original profile-derived evidence refs are kept; user resolution adds no fake text citation
    assert d["evidence_refs"] == ["title", "original_name"]

    reviews = task.store.list_reviews(task.task_id)
    actions = [r["action"] for r in reviews]
    assert actions.count("CONFIRM") == 2 and "SET_CATEGORY" in actions
    assert all(r["actor"] == "local-user" for r in reviews)
    assert all("revision" in r and r["before"] is not None and r["after"] is not None for r in reviews)

    # skip action on another item
    t2 = seed_task(tmp_path / "t2")
    t2.add("未知/blob.xyz", metadata_profile())
    prov2 = FakeP2Provider()
    setup_confirmed_taxonomy(t2, provider=prov2)
    classify_task(t2.store, t2.cfg, t2.task_id, provider=prov2)
    fid = t2.fid("未知/blob.xyz")
    rv = t2.store.get_task(t2.task_id)["revision"]
    skipped = review_file(t2.store, t2.cfg, t2.task_id, fid, expected_revision=rv, action="skip")
    assert skipped["decision"]["review_state"] == "SKIPPED"
    assert skipped["decision"]["needs_review"] is False
    assert t2.store.list_reviews(t2.task_id)[-1]["action"] == "SKIP"
    # confirming a skipped item is rejected
    with pytest.raises(ClassificationError) as ei:
        review_file(t2.store, t2.cfg, t2.task_id, fid, expected_revision=skipped["revision"], action="confirm")
    assert ei.value.code == "INVALID_REVIEW_STATE"


def test_name_collision_flags_and_resolution(tmp_path) -> None:
    # two different paths with identical profile -> identical suggested filename -> collision
    task = seed_task(tmp_path)
    task.add("a/扫描合同.pdf", contract_profile(), detected_type="pdf")
    task.add("b/扫描合同.pdf", contract_profile(), detected_type="pdf")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    res = classify_task(task.store, task.cfg, task.task_id, provider=prov)
    rows = {r["relative_path"]: r for r in decisions_with_files(task.store, task.task_id)}
    assert rows["a/扫描合同.pdf"]["review_state"] == "NEEDS_REVIEW"
    assert rows["b/扫描合同.pdf"]["review_state"] == "NEEDS_REVIEW"
    assert "NAME_COLLISION" in rows["a/扫描合同.pdf"]["review_reasons"]
    assert "NAME_COLLISION" in rows["b/扫描合同.pdf"]["review_reasons"]
    names = res["names"]
    a_name = names[task.fid("a/扫描合同.pdf")]["name"]
    b_name = names[task.fid("b/扫描合同.pdf")]["name"]
    assert a_name != b_name and a_name.endswith(".pdf") and b_name.endswith(".pdf")
    assert b_name.split(".")[0].endswith("_02")  # sorted by relative_path: a keeps base, b gets _02
    assert names[task.fid("b/扫描合同.pdf")]["renamed"] is True

    # explicit override on one file removes the collision for the other -> back to PROPOSED
    rev = task.store.get_task(task.task_id)["revision"]
    resolved = review_file(task.store, task.cfg, task.task_id, task.fid("a/扫描合同.pdf"), expected_revision=rev,
                           action="set_category", category_id="cat-contract", name="采购合同扫描件")
    assert resolved["decision"]["review_state"] == "USER_CONFIRMED"
    rows2 = {r["relative_path"]: r for r in decisions_with_files(task.store, task.task_id)}
    assert rows2["b/扫描合同.pdf"]["review_state"] == "PROPOSED"
    assert "NAME_COLLISION" not in rows2["b/扫描合同.pdf"]["review_reasons"]
    # batch confirm the remaining ordinary item now works
    ok = batch_confirm(task.store, task.cfg, task.task_id, [task.fid("b/扫描合同.pdf")],
                       expected_revision=task.store.get_task(task.task_id)["revision"])
    assert ok["confirmed"] == 1


def test_descriptive_model_evidence_refs_resolve_against_profile_evidence() -> None:
    """Real models write descriptive citations; only ones traceable to profile evidence pass."""
    from backend.classification.classify import validate_evidence_refs

    prof = make_profile(
        "x",
        evidence=[
            {"field": "document_type", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "会议纪要", "locator": "lines 1-6"},
            {
                "field": "title",
                "source": "TEXT_SEGMENT",
                "source_ref": "s1",
                "quote": "医疗设备采购项目周例会会议纪要",
                "locator": "lines 1-6",
            },
        ],
    )
    refs = [
        "profile.evidence[title] (TEXT_SEGMENT:s1, lines 1-6): 医疗设备采购项目周例会会议纪要",
        "TEXT_SEGMENT:s1 lines 1-6: 会议纪要",
        "s1: 医疗设备采购项目周例会会议纪要",  # duplicate of already-resolved title
        "evidence[0]",
        "profile.evidence[ghost]: 不存在的证据",
        "file.original_name: x.txt",
    ]
    valid, dropped = validate_evidence_refs(refs, prof)
    assert valid == ["title", "document_type", "evidence[0]"]
    assert dropped == ["profile.evidence[ghost]: 不存在的证据", "file.original_name: x.txt"]


def test_exclude_rules_restating_category_vocabulary_do_not_conflict(tmp_path) -> None:
    from tests.p1.util import make_cfg

    cfg = make_cfg(tmp_path)
    tx = {
        "categories": [
            {
                "category_id": "contracts",
                "name": "采购合同",
                "definition": "采购医疗设备合同",
                "include_rules": ["采购合同 设备 数量 金额"],
                "exclude_rules": ["排除不属于采购合同的维保服务合同、会议纪要、检测报告"],
                "parent_id": None,
            },
            {
                "category_id": "meeting",
                "name": "会议纪要",
                "definition": "会议记录",
                "include_rules": ["会议 纪要 参会 主题"],
                "exclude_rules": ["排除维保服务合同、采购合同、检测报告"],
                "parent_id": None,
            },
        ]
    }
    cps = build_category_profiles(tx)
    r = rule_baseline(contract_profile(), cps, cfg)
    assert next(s for s in r["scored"] if s["category_id"] == "contracts")["excluded"] is False
    assert r["rule_eligible"] is True and r["top1"]["category_id"] == "contracts"

    # incidental title words ("采购" inside a meeting title) are not semantic labels
    r2 = rule_baseline(meeting_profile(), cps, cfg)
    mt = next(s for s in r2["scored"] if s["category_id"] == "meeting")
    assert mt["excluded"] is False

    # a maintenance-service profile really contradicts the procurement-contract exclude rule
    maintenance = make_profile(
        "x", document_type="维保服务合同", title="维保服务合同", topics=["维保", "服务"], keywords=["维保", "服务"]
    )
    cps2 = build_category_profiles(
        {
            "categories": [
                {
                    "category_id": "contracts",
                    "name": "采购合同",
                    "definition": "采购医疗设备合同",
                    "include_rules": ["采购合同 设备 金额"],
                    "exclude_rules": ["排除维保服务合同、会议纪要"],
                    "parent_id": None,
                }
            ]
        }
    )
    r3 = rule_baseline(maintenance, cps2, cfg)
    top = next(s for s in r3["scored"] if s["category_id"] == "contracts")
    assert top["excluded"] is True and "维保" in top["exclude_overlap"]
    assert r3["rule_eligible"] is False


def test_rule_baseline_never_auto_assigns_container_categories(tmp_path) -> None:
    from tests.p1.util import make_cfg

    cfg = make_cfg(tmp_path)
    tx = {
        "categories": [
            {
                "category_id": "root",
                "name": "医疗设备采购项目资料",
                "definition": "医疗设备采购项目全部资料",
                "include_rules": ["医疗设备 采购 项目 资料"],
                "exclude_rules": [],
                "parent_id": None,
            },
            {
                "category_id": "leaf",
                "name": "采购合同",
                "definition": "采购合同",
                "include_rules": ["采购合同", "设备", "金额"],
                "exclude_rules": [],
                "parent_id": "root",
            },
        ]
    }
    cps = build_category_profiles(tx)
    assert {c.category_id: c.is_leaf for c in cps} == {"root": False, "leaf": True}
    r = rule_baseline(contract_profile(), cps, cfg)
    assert r["top1"]["category_id"] == "leaf"
    assert r["rule_eligible"] is True


def test_deterministic_format_rule_assigns_category_without_model(tmp_path) -> None:
    spec = [
        {"category_id": "cat-image", "name": "图片素材", "definition": "独立图片素材", "include_rules": ["图片"], "exclude_rules": []},
        {"category_id": "cat-zip", "name": "压缩包", "definition": "压缩归档文件", "include_rules": ["压缩包"], "exclude_rules": []},
        {"category_id": "cat-other", "name": "其他资料", "definition": "其他", "include_rules": ["其他"], "exclude_rules": [], "catch_all": True},
    ]
    task = seed_task(tmp_path, goal="按资料用途和文档类型整理")
    task.add(
        "下载/示意图.png",
        make_profile(
            "x", document_type="讲义", title="示意图", summary="数学知识速查",
            domain="数学", topics=["数学"], keywords=["数学"],
        ),
        detected_type="png",
    )
    task.add(
        "下载/归档.zip",
        make_profile(
            "x", document_type="未知对象", title="归档.zip", summary=None, domain=None,
            topics=[], keywords=[], basis="METADATA", needs_review=True, review_reasons=["METADATA_ONLY_NO_TEXT"],
        ),
        detected_type="zip",
    )
    prov = FakeP2Provider(taxonomy_spec=spec)
    setup_confirmed_taxonomy(task, provider=prov)
    res = classify_task(task.store, task.cfg, task.task_id, provider=prov)
    assert prov.count("classify_file") == 0
    rows = {r["relative_path"]: r for r in decisions_with_files(task.store, task.task_id)}
    img = rows["下载/示意图.png"]
    assert img["category_id"] == "cat-image" and img["source"] == "RULE"
    assert img["review_state"] == "PROPOSED" and img["needs_review"] is False
    assert img["server_fields"]["deterministic"]["rule"] == "format:.png"
    z = rows["下载/归档.zip"]
    assert z["category_id"] == "cat-zip" and z["review_state"] == "PROPOSED"
    assert res["run"]["rule"] == 2 and res["run"]["model_sent"] == 0
