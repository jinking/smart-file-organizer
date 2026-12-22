"""T-10: taxonomy generation, validation, editing (merge/split) and confirmation."""
from __future__ import annotations

import copy

import pytest

from backend.classification.errors import ClassificationError
from backend.classification.taxonomy import (
    confirm_taxonomy,
    edit_taxonomy,
    generate_taxonomy,
    validate_taxonomy_business,
    validate_taxonomy_schema,
)
from tests.p2.util import FakeP2Provider, seed_task


def _cat(cid: str, name: str, parent=None, reps=None, **kw):
    return {
        "category_id": cid,
        "name": name,
        "parent_id": parent,
        "definition": kw.get("definition", f"{name}类别定义"),
        "include_rules": kw.get("include_rules", [name]),
        "exclude_rules": kw.get("exclude_rules", []),
        "representative_file_ids": list(reps or []),
    }


def _tx(cats, unresolved=None):
    return {
        "taxonomy_id": "t1",
        "version": 1,
        "primary_dimension": "文档类型",
        "rationale": "测试体系",
        "categories": cats,
        "unresolved_file_ids": list(unresolved or []),
    }


def test_taxonomy_schema_and_business_validation() -> None:
    good = _tx([_cat("c1", "合同", reps=["f1"]), _cat("c2", "会议纪要", reps=["f2"])], ["f3"])
    assert validate_taxonomy_schema(good) == []
    assert validate_taxonomy_business(good, file_ids={"f1", "f2", "f3"}) == []

    # schema rejects unknown top-level field / missing required
    bad = dict(good, extra="x")
    assert validate_taxonomy_schema(bad)

    # duplicate category id
    errs = validate_taxonomy_business(_tx([_cat("c1", "A"), _cat("c1", "B")]), file_ids=set())
    assert any("duplicate category_id" in e for e in errs)

    # unknown parent
    errs = validate_taxonomy_business(_tx([_cat("c1", "A", parent="nope")]), file_ids=set())
    assert any("parent_id does not exist" in e for e in errs)

    # cycle (c1 -> c2 -> c1)
    errs = validate_taxonomy_business(
        _tx([_cat("c1", "A", parent="c2"), _cat("c2", "B", parent="c1")]), file_ids=set()
    )
    assert any("cycle" in e for e in errs)

    # self parent
    errs = validate_taxonomy_business(_tx([_cat("c1", "A", parent="c1")]), file_ids=set())
    assert any("own parent" in e for e in errs)

    # duplicate sibling names (case + width insensitive)
    errs = validate_taxonomy_business(
        _tx([_cat("c1", "Contract"), _cat("c2", "ＣＯＮＴＲＡＣＴ")]), file_ids=set()
    )
    assert any("duplicate sibling name" in e for e in errs)

    # same name under different parents is allowed
    ok = _tx([_cat("p1", "项目A"), _cat("p2", "项目B"), _cat("a1", "合同", parent="p1"), _cat("a2", "合同", parent="p2")])
    assert validate_taxonomy_business(ok, file_ids=set()) == []

    # representative file id must exist
    errs = validate_taxonomy_business(_tx([_cat("c1", "A", reps=["ghost"])]), file_ids={"f1"})
    assert any("representative file_id does not exist" in e for e in errs)

    # unresolved ids must exist
    errs = validate_taxonomy_business(_tx([_cat("c1", "A")], ["ghost"]), file_ids={"f1"})
    assert any("unknown ids" in e for e in errs)

    # depth limit
    deep = _tx([_cat("c1", "1"), _cat("c2", "2", parent="c1"), _cat("c3", "3", parent="c2"), _cat("c4", "4", parent="c3")])
    errs = validate_taxonomy_business(deep, file_ids=set(), max_depth=3)
    assert any("depth" in e for e in errs)

    # category count + long name limits
    many = _tx([_cat(f"c{i}", f"类别{i}") for i in range(4)])
    errs = validate_taxonomy_business(many, file_ids=set(), max_categories=3)
    assert any("too many categories" in e for e in errs)
    errs = validate_taxonomy_business(_tx([_cat("c1", "长" * 61)]), file_ids=set())
    assert any("exceeds 60" in e for e in errs)


def _seed_mixed_task(tmp_path):
    task = seed_task(tmp_path, goal="整理医疗设备采购资料")
    task.add("合同/采购合同.docx", make("医疗设备采购合同"))
    task.add("合同/采购合同2.pdf", make("医疗设备采购合同"))
    task.add("报告/检测报告.txt", make("产品检测报告"))
    task.add("会议/会议纪要.txt", make("会议纪要"))
    task.add("资质/营业执照.txt", make("企业营业执照"))
    task.add("坏件/broken.docx", None, status="ERROR", error="EXTRACT_FAILED:BROKEN", detected_type="docx")
    return task


def make(document_type: str, **kw):
    from tests.p2.util import make_profile

    return make_profile("placeholder", document_type=document_type, title=kw.get("title", document_type), **{k: v for k, v in kw.items() if k != "title"})


def test_generate_taxonomy_with_fake_provider_and_server_ids(tmp_path) -> None:
    task = _seed_mixed_task(tmp_path)
    # give profiles accurate original names (make_profile resets file_id but keeps overrides)
    provider = FakeP2Provider()
    provider.taxonomy_changes = {"taxonomy_id": "model-made-id", "version": 42}
    res = generate_taxonomy(task.store, task.cfg, task.task_id, provider=provider)
    rec = res["taxonomy"]
    tx = rec["taxonomy"]
    assert rec["status"] == "DRAFT" and rec["version"] == 1
    assert tx["taxonomy_id"] == rec["id"] != "model-made-id"
    assert tx["version"] == 1
    assert "TAXONOMY_ID_OVERRIDDEN" in res["corrections"]
    assert "TAXONOMY_VERSION_OVERRIDDEN" in res["corrections"]
    names = [c["name"] for c in tx["categories"]]
    assert "合同" in names and "检测报告" in names and "会议纪要" in names and "企业资质" in names
    all_file_ids = {f["id"] for f in task.store.list_files(task.task_id)}
    assert validate_taxonomy_schema(tx) == []
    assert validate_taxonomy_business(tx, file_ids=all_file_ids) == []
    # error file must be listed as unresolved, not silently dropped
    assert task.fid("坏件/broken.docx") in tx["unresolved_file_ids"]
    assert provider.count("taxonomy") == 1
    # task revision bumped and phase moved to REVIEW
    t = task.store.get_task(task.task_id)
    assert t["phase"] == "REVIEW" and t["revision"] == 2
    # clusters hint stored in validation for audit
    assert rec["validation"]["clustering"]["coverage"]["total"] == 5


def test_generate_taxonomy_requires_remote_consent(tmp_path) -> None:
    task = seed_task(tmp_path, consent=False)
    task.add("合同/采购合同.txt", make("医疗设备采购合同"))
    with pytest.raises(ClassificationError) as ei:
        generate_taxonomy(task.store, task.cfg, task.task_id, provider=FakeP2Provider())
    assert ei.value.code == "REMOTE_CONSENT_REQUIRED"


def test_generate_taxonomy_model_failure_is_reported(tmp_path) -> None:
    task = seed_task(tmp_path)
    task.add("合同/采购合同.txt", make("医疗设备采购合同"))
    provider = FakeP2Provider()
    provider.available = False
    with pytest.raises(ClassificationError) as ei:
        generate_taxonomy(task.store, task.cfg, task.task_id, provider=provider)
    assert ei.value.code == "LLM_API_KEY_MISSING"


def test_generate_taxonomy_business_repair_and_failure(tmp_path) -> None:
    task = seed_task(tmp_path)
    task.add("合同/采购合同.txt", make("医疗设备采购合同"))
    provider = FakeP2Provider()
    provider.taxonomy_mode = "bad_twice"  # first call bad parent, second normal
    res = generate_taxonomy(task.store, task.cfg, task.task_id, provider=provider)
    assert provider.count("taxonomy") == 2
    assert res["taxonomy"]["status"] == "DRAFT"

    task2 = seed_task(tmp_path / "t2")
    task2.add("合同/采购合同.txt", make("医疗设备采购合同"))
    provider2 = FakeP2Provider()
    provider2.taxonomy_mode = "bad_cycle"
    provider2.taxonomy_spec = [dict(s) for s in provider2.taxonomy_spec if not s.get("catch_all")]
    with pytest.raises(ClassificationError) as ei:
        generate_taxonomy(task2.store, task2.cfg, task2.task_id, provider=provider2)
    assert ei.value.code == "TAXONOMY_INVALID"
    assert provider2.count("taxonomy") == 2  # original + one repair
    assert task2.store.latest_taxonomy(task2.task_id) is None


def test_generate_empty_or_no_profiles_is_deterministic(tmp_path) -> None:
    task = seed_task(tmp_path)
    task.add("坏件/broken.docx", None, status="ERROR", error="EXTRACT_FAILED:BROKEN")
    provider = FakeP2Provider()
    res = generate_taxonomy(task.store, task.cfg, task.task_id, provider=provider)
    tx = res["taxonomy"]["taxonomy"]
    assert res["taxonomy"]["model"] == "deterministic"
    assert tx["categories"] == [] and tx["unresolved_file_ids"] == [task.fid("坏件/broken.docx")]
    assert provider.count("taxonomy") == 0

    empty = seed_task(tmp_path / "empty")
    res2 = generate_taxonomy(empty.store, empty.cfg, empty.task_id, provider=provider)
    assert res2["taxonomy"]["taxonomy"]["categories"] == []
    assert res2["taxonomy"]["taxonomy"]["unresolved_file_ids"] == []
    assert provider.count("taxonomy") == 0


def test_edit_merge_split_confirm_and_stale_rules(tmp_path) -> None:
    task = _seed_mixed_task(tmp_path)
    gen = generate_taxonomy(task.store, task.cfg, task.task_id, provider=FakeP2Provider())
    v1 = gen["taxonomy"]
    cat_by_id = {c["category_id"]: c for c in v1["taxonomy"]["categories"]}

    # edit with invalid taxonomy (cycle) rejected, no new version
    rev = task.store.get_task(task.task_id)["revision"]
    bad_cats = [dict(cat_by_id["cat-contract"]), dict(cat_by_id["cat-report"])]
    bad_cats[0]["parent_id"] = "cat-report"
    bad_cats[1]["parent_id"] = "cat-contract"
    with pytest.raises(ClassificationError) as ei:
        edit_taxonomy(task.store, task.cfg, task.task_id, expected_revision=rev, categories=bad_cats)
    assert ei.value.code == "TAXONOMY_INVALID"
    assert task.store.get_task(task.task_id)["revision"] == rev

    # merge: report + qualification into one category "检测与资质", keep contract & meeting
    merged_reps = list(dict.fromkeys(
        cat_by_id["cat-report"]["representative_file_ids"] + cat_by_id["cat-qualification"]["representative_file_ids"]
    ))
    merged_cats = [
        dict(cat_by_id["cat-contract"]),
        dict(cat_by_id["cat-meeting"]),
        {
            **cat_by_id["cat-report"],
            "category_id": "cat-tech",
            "name": "检测与资质",
            "definition": "检测报告与资质证照合并类别",
            "representative_file_ids": merged_reps,
        },
    ]
    edit = edit_taxonomy(task.store, task.cfg, task.task_id, expected_revision=rev, categories=merged_cats)
    v2 = edit["taxonomy"]
    assert v2["version"] == 2 and v2["status"] == "DRAFT"
    assert task.store.get_taxonomy(v1["id"])["status"] == "SUPERSEDED"
    assert sorted(c["category_id"] for c in v2["taxonomy"]["categories"]) == ["cat-contract", "cat-meeting", "cat-tech"]
    assert edit["revision"] == rev + 1

    # stale revision conflict
    with pytest.raises(ClassificationError) as ei:
        confirm_taxonomy(task.store, task.cfg, task.task_id, expected_revision=rev, version=2)
    assert ei.value.code == "REVISION_CONFLICT"

    # confirm v2
    conf = confirm_taxonomy(task.store, task.cfg, task.task_id, expected_revision=edit["revision"], version=2)
    assert conf["taxonomy"]["status"] == "CONFIRMED" and conf["already_confirmed"] is False
    # idempotent confirm (same revision, no bump)
    rev_after = task.store.get_task(task.task_id)["revision"]
    again = confirm_taxonomy(task.store, task.cfg, task.task_id, expected_revision=rev_after, version=2)
    assert again["already_confirmed"] is True and again["revision"] == rev_after
    # confirming superseded v1 rejected
    with pytest.raises(ClassificationError) as ei:
        confirm_taxonomy(task.store, task.cfg, task.task_id, expected_revision=rev_after, version=1)
    assert ei.value.code in ("TAXONOMY_STALE",)

    # split/edit after confirm creates v3 DRAFT, supersedes v2; confirming v2 now stale
    split_cats = copy.deepcopy(v2["taxonomy"]["categories"])
    split_cats[0]["name"] = "采购合同"
    split_cats.append(
        {
            "category_id": "cat-sales-contract",
            "name": "销售合同",
            "parent_id": "cat-contract",
            "definition": "销售类合同",
            "include_rules": ["销售合同"],
            "exclude_rules": [],
            "representative_file_ids": [],
        }
    )
    rev2 = task.store.get_task(task.task_id)["revision"]
    edit2 = edit_taxonomy(
        task.store, task.cfg, task.task_id, expected_revision=rev2, categories=split_cats, primary_dimension="业务类型"
    )
    v3 = edit2["taxonomy"]
    assert v3["version"] == 3 and v3["taxonomy"]["primary_dimension"] == "业务类型"
    assert task.store.get_taxonomy(v2["id"])["status"] == "SUPERSEDED"
    with pytest.raises(ClassificationError) as ei:
        confirm_taxonomy(task.store, task.cfg, task.task_id, expected_revision=edit2["revision"] - 1, version=2)
    assert ei.value.code == "REVISION_CONFLICT"
    with pytest.raises(ClassificationError) as ei:
        confirm_taxonomy(task.store, task.cfg, task.task_id, expected_revision=edit2["revision"], version=2)
    assert ei.value.code == "TAXONOMY_STALE"
    # reviews recorded for edit/confirm
    actions = [r["action"] for r in task.store.list_reviews(task.task_id)]
    assert "TAXONOMY_EDIT" in actions and "TAXONOMY_CONFIRM" in actions


def test_two_goals_produce_different_primary_dimension_and_new_versions(tmp_path) -> None:
    task = _seed_mixed_task(tmp_path)
    provider = FakeP2Provider()
    gen1 = generate_taxonomy(task.store, task.cfg, task.task_id, provider=provider, user_goal="按文档类型整理")
    assert gen1["taxonomy"]["taxonomy"]["primary_dimension"] == "文档类型"
    gen2 = generate_taxonomy(task.store, task.cfg, task.task_id, provider=provider, user_goal="按项目整理资料")
    assert gen2["taxonomy"]["taxonomy"]["primary_dimension"] == "项目主题"
    assert gen2["taxonomy"]["version"] == 2
    assert task.store.get_taxonomy(gen1["taxonomy"]["id"])["status"] == "SUPERSEDED"
    # both taxonomies keep all real files covered: representative ids + unresolved are real ids
    real_ids = {f["id"] for f in task.store.list_files(task.task_id)}
    for gen in (gen1, gen2):
        tx = gen["taxonomy"]["taxonomy"]
        for c in tx["categories"]:
            assert set(c["representative_file_ids"]) <= real_ids
        assert set(tx["unresolved_file_ids"]) <= real_ids
        assert tx["unresolved_file_ids"]
