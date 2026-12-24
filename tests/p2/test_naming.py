"""T-12: deterministic naming engine: templates, sanitization, suffixes, collisions."""
from __future__ import annotations

import unicodedata

import pytest

from backend.classification.errors import ClassificationError
from backend.naming.naming import (
    category_paths,
    collision_key,
    field_values,
    fit_filename,
    format_date,
    resolve_names,
    sanitize_component,
    split_name,
    suggest_base_name,
)
from backend.naming.policy import (
    default_policy_dict,
    ensure_naming_policy,
    set_naming_policy,
    validate_policy_payload,
)
from tests.p2.util import make_profile, seed_task


def _policy(**over):
    p = default_policy_dict()
    p.update(over)
    return p


def test_split_name_preserves_compound_suffixes() -> None:
    assert split_name("归档.tar.gz") == ("归档", ".tar.gz")
    assert split_name("备份.TAR.GZ") == ("备份", ".TAR.GZ")
    assert split_name("report.v2.final.pdf") == ("report.v2.final", ".pdf")
    assert split_name("README") == ("README", "")
    assert split_name(".env") == (".env", "")
    assert split_name("预算.tar.bz2") == ("预算", ".tar.bz2")


def test_format_date_strict() -> None:
    assert format_date("2026-12-01") == "2026-12-01"
    assert format_date("2026年12月1日") == "2026-12-01"
    assert format_date("2026/1/5") == "2026-01-05"
    assert format_date("2026.11.30") == "2026-11-30"
    assert format_date("2026-13-40") is None
    assert format_date("2026-02-30") is None
    assert format_date("not a date") is None
    assert format_date(None) is None


def test_sanitize_component_illegal_reserved_and_length() -> None:
    assert sanitize_component('合同:2026/采购?*"<>|') == "合同_2026_采购"
    assert sanitize_component("全角：／＼？＊") == "全角"
    assert "\x00" not in sanitize_component("a\x00b")
    assert sanitize_component("name. . ") == "name"
    assert sanitize_component("") == "file"
    assert sanitize_component("CON") == "_CON"
    assert sanitize_component("nul.txt") == "_nul.txt"
    assert sanitize_component("COM1") == "_COM1"
    assert sanitize_component("normal") == "normal"
    long = sanitize_component("长" * 200, max_len=20)
    assert len(long) == 20
    assert len(fit_filename("长" * 200, ".tar.gz", 30)) <= 30
    assert fit_filename("长" * 200, ".tar.gz", 30).endswith(".tar.gz")


def test_field_values_missing_not_fabricated_and_mtime_ignored() -> None:
    prof = make_profile(
        "x",
        dates={"issue_date": None, "signed_date": None, "expiry_date": "2027-01-01"},
        identifiers={"document_number": "DOC-9", "contract_number": None},
        entities={"organizations": [], "persons": [], "projects": [], "products": ["监护仪"], "models": []},
    )
    v = field_values(prof, "采购合同.docx")
    assert v["date"] is None  # expiry is not used and file mtime is never consulted
    assert v["document_number"] == "DOC-9"
    assert v["product_model"] == "监护仪"
    assert v["organization"] is None
    assert v["original_name"] == "采购合同"


def test_template_selection_and_rendering() -> None:
    policy = _policy()
    contract = make_profile(
        "x",
        document_type="医疗设备采购合同",
        title="医疗设备采购合同",
        dates={"issue_date": "2026-11-20", "signed_date": "2026-12-01", "expiry_date": None},
        entities={"organizations": ["上海明远医疗设备有限公司"], "persons": [], "projects": [], "products": [], "models": []},
        identifiers={"document_number": None, "contract_number": "HT-2026-001"},
    )
    r = suggest_base_name(original_name="设备采购合同.docx", profile=contract, policy=policy)
    assert r["template"] == "contract"
    assert r["fields_used"] == ["document_type", "organization", "contract_number", "date"]
    assert r["name"] == "医疗设备采购合同_上海明远医疗设备有限公司_HT-2026-001_2026-12-01.docx"

    # missing date is omitted, no placeholder and no fabricated value
    contract_no_date = make_profile(**dict(contract, dates={"issue_date": None, "signed_date": None, "expiry_date": None}))
    r2 = suggest_base_name(original_name="设备采购合同.docx", profile=contract_no_date, policy=policy)
    assert "date" not in r2["fields_used"]
    assert r2["name"] == "医疗设备采购合同_上海明远医疗设备有限公司_HT-2026-001.docx"

    report = make_profile(
        "x",
        document_type="产品检测报告",
        dates={"issue_date": "2026-11-05", "signed_date": None, "expiry_date": None},
        entities={"organizations": [], "persons": [], "projects": [], "products": [], "models": ["XH-9000"]},
    )
    r3 = suggest_base_name(original_name="scan.pdf", profile=report, policy=policy)
    assert r3["template"] == "test_report"
    assert r3["name"] == "产品检测报告_XH-9000_2026-11-05.pdf"

    qual = make_profile(
        "x",
        document_type="企业资质证书",
        entities={"organizations": ["上海明远医疗设备有限公司"], "persons": [], "projects": [], "products": [], "models": []},
    )
    r4 = suggest_base_name(original_name="IMG_0001.png", profile=qual, policy=policy)
    assert r4["template"] == "qualification"
    assert r4["name"] == "上海明远医疗设备有限公司_企业资质证书.png"

    minutes = make_profile(
        "x",
        document_type="会议纪要",
        title="项目启动会会议纪要",
        dates={"issue_date": "2026-12-01", "signed_date": None, "expiry_date": None},
    )
    r5 = suggest_base_name(original_name="notes.txt", profile=minutes, policy=policy)
    assert r5["template"] == "meeting_minutes"
    # title already contains the document type and date stays at the end (V1.1 template)
    assert r5["name"] == "会议纪要_项目启动会_2026-12-01.txt"

    # ordinary document: date omitted when missing
    doc = make_profile("x", document_type="普通文档", title="", dates={"issue_date": None, "signed_date": None, "expiry_date": None})
    r6 = suggest_base_name(original_name="a.pdf", profile=doc, policy=policy)
    assert r6["template"] == "document"
    assert r6["name"] == "普通文档.pdf"

    # code / metadata-only / unknown -> original name preserved
    code = make_profile("x", document_type="医疗设备采购合同", title="x")
    r7 = suggest_base_name(original_name="code_sample.py", profile=code, policy=policy, file_rec={"original_name": "code_sample.py", "detected_type": "python"})
    assert r7["template"] == "original" and r7["name"] == "code_sample.py"
    meta = make_profile("x", basis="METADATA", document_type="医疗设备采购合同")
    r8 = suggest_base_name(original_name="legacy.doc", profile=meta, policy=policy, file_rec={"original_name": "legacy.doc", "detected_type": "doc"})
    assert r8["template"] == "original" and r8["name"] == "legacy.doc"

    # all fields missing -> original stem fallback, extension preserved
    empty = make_profile("x", document_type=None, title=None, dates={"issue_date": None, "signed_date": None, "expiry_date": None})
    r9 = suggest_base_name(original_name="归档.tar.gz", profile=empty, policy=policy)
    assert r9["fallback"] is True
    assert r9["name"] == "归档.tar.gz"

    # no profile at all -> original name preserved (sanitized)
    r10 = suggest_base_name(original_name="CON.txt", profile=None, policy=policy)
    assert r10["name"] == "_CON.txt"


def test_illegal_chars_in_fields_are_sanitized_and_extension_kept() -> None:
    prof = make_profile("x", document_type="采购/合同", title='2026:年度?计划*', dates={"issue_date": "2026-01-02", "signed_date": None, "expiry_date": None})
    r = suggest_base_name(original_name="orig.pdf", profile=prof, policy=_policy())
    assert r["name"].endswith(".pdf")
    for ch in '/:*?"<>|':
        assert ch not in r["name"]
    assert r["name"] == "采购_合同_2026_年度_计划_2026-01-02.pdf"
    assert "采购_合同" in r["name"]


def test_resolve_names_collision_stable_suffix_and_unicode() -> None:
    policy = _policy()
    prof = make_profile(
        "x",
        document_type="医疗设备采购合同",
        dates={"issue_date": None, "signed_date": "2026-12-01", "expiry_date": None},
        entities={"organizations": ["星河公司"], "persons": [], "projects": [], "products": [], "models": []},
        identifiers={"document_number": None, "contract_number": "HT-1"},
    )
    entries = [
        {"file_id": "f2", "relative_path": "b/合同.pdf", "original_name": "合同.pdf", "profile": prof, "folder": "合同"},
        {"file_id": "f1", "relative_path": "a/合同.pdf", "original_name": "合同.pdf", "profile": prof, "folder": "合同"},
        {"file_id": "f3", "relative_path": "c/合同.pdf", "original_name": "合同.pdf", "profile": prof, "folder": "合同"},
    ]
    res = resolve_names(entries, policy=policy)
    by_id = {r["file_id"]: r for r in res}
    # sorted by relative_path: f1 keeps base, f2 -> _02, f3 -> _03
    assert by_id["f1"]["name"] == "医疗设备采购合同_星河公司_HT-1_2026-12-01.pdf"
    assert by_id["f2"]["name"] == "医疗设备采购合同_星河公司_HT-1_2026-12-01_02.pdf"
    assert by_id["f3"]["name"] == "医疗设备采购合同_星河公司_HT-1_2026-12-01_03.pdf"
    assert by_id["f2"]["collision"] and by_id["f2"]["renamed"]
    assert by_id["f3"]["renamed"]
    # preview consistency: same inputs -> same output
    assert resolve_names(entries, policy=policy) == res

    # case-insensitive / Unicode NFC equivalence collisions
    e_ascii = {"file_id": "a", "relative_path": "a/Report.PDF", "original_name": "Report.PDF", "profile": None, "folder": "F"}
    e_lower = {"file_id": "b", "relative_path": "b/report.pdf", "original_name": "report.pdf", "profile": None, "folder": "F"}
    r2 = {r["file_id"]: r for r in resolve_names([e_ascii, e_lower], policy=policy)}
    assert r2["a"]["collision"] and r2["b"]["collision"]
    assert collision_key(r2["a"]["name"]) != collision_key(r2["b"]["name"])
    assert r2["b"]["name"] == "report_02.pdf"

    composed = unicodedata.normalize("NFC", "café.pdf")
    decomposed = unicodedata.normalize("NFD", "café.pdf")
    e_nfc = {"file_id": "a", "relative_path": "a/x.pdf", "original_name": composed, "profile": None, "folder": "F"}
    e_nfd = {"file_id": "b", "relative_path": "b/x.pdf", "original_name": decomposed, "profile": None, "folder": "F"}
    r3 = resolve_names([e_nfc, e_nfd], policy=policy)
    assert {x["collision"] for x in r3} == {True}
    assert collision_key(r3[0]["name"]) != collision_key(r3[1]["name"])


def test_user_override_name_and_conflict() -> None:
    policy = _policy()
    # override without extension inherits original extension; sanitized
    r = resolve_names(
        [{"file_id": "a", "relative_path": "a/x.docx", "original_name": "x.docx", "profile": None, "folder": "F", "override_name": "合同:定稿"}],
        policy=policy,
    )[0]
    assert r["override"] is True and r["name"] == "合同_定稿.docx" and r["template"] == "user_override"

    # two identical overrides are NOT auto-renamed: explicit conflict
    entries = [
        {"file_id": "a", "relative_path": "a/x.pdf", "original_name": "x.pdf", "profile": None, "folder": "F", "override_name": "同名.pdf"},
        {"file_id": "b", "relative_path": "b/y.pdf", "original_name": "y.pdf", "profile": None, "folder": "F", "override_name": "同名.pdf"},
    ]
    res = resolve_names(entries, policy=policy)
    assert all(x["conflict"] and x["conflict_reason"] == "NAME_CONFLICT_USER_OVERRIDE" for x in res)
    assert all(x["name"] == "同名.pdf" and not x["renamed"] for x in res)


def test_path_length_limit_shortens_name_but_not_extension() -> None:
    policy = _policy(limits={"max_component_length": 120, "max_path_length": 60})
    prof = make_profile("x", document_type="医疗设备采购合同", title="很长的标题" * 10)
    folder = "很长的分类目录名称" * 3
    res = resolve_names(
        [{"file_id": "a", "relative_path": "a/x.pdf", "original_name": "x.pdf", "profile": prof, "folder": folder}],
        policy=policy,
    )[0]
    full = f"{folder}/{res['name']}"
    assert len(full) <= 60
    assert res["name"].endswith(".pdf")


def test_policy_validation_and_set_naming_policy(tmp_path) -> None:
    assert validate_policy_payload(default_policy_dict()) == []
    # expressions / unknown fields not allowed; templates must be field lists
    assert validate_policy_payload({"templates": {"document": ["date", "os.system"]}})
    assert validate_policy_payload({"templates": {"document": "date_{title}"}})
    assert validate_policy_payload({"templates": {"document": []}})
    assert validate_policy_payload({"templates": {"document": ["date"]}, "separator": "::"})
    assert validate_policy_payload({"templates": {"document": ["date"]}, "limits": {"max_component_length": 5}})
    assert validate_policy_payload({"templates": {"document": ["date"]}, "fallback_rules": {"when_no_fields": "guess"}})

    task = seed_task(tmp_path)
    pol1 = ensure_naming_policy(task.store, task.cfg, task.task_id)
    assert pol1["version"] == 1 and task.store.get_task(task.task_id)["revision"] == 1
    # ensure is idempotent and does not bump revision
    assert ensure_naming_policy(task.store, task.cfg, task.task_id)["version"] == 1
    rev = task.store.get_task(task.task_id)["revision"]
    new = set_naming_policy(
        task.store, task.cfg, task.task_id, expected_revision=rev,
        payload={"templates": {"document": ["date", "title"], "original": ["original_name"]}, "separator": "-"},
    )
    assert new["policy"]["version"] == 2 and new["revision"] == rev + 1
    assert new["policy"]["templates"]["document"] == ["date", "title"]
    with pytest.raises(ClassificationError) as ei:
        set_naming_policy(task.store, task.cfg, task.task_id, expected_revision=rev, payload={"templates": {"document": ["date"]}})
    assert ei.value.code == "REVISION_CONFLICT"
    with pytest.raises(ClassificationError) as ei:
        set_naming_policy(task.store, task.cfg, task.task_id, expected_revision=rev + 1, payload={"templates": {"document": ["hack"]}})
    assert ei.value.code == "INVALID_NAMING_POLICY"
    assert task.store.list_reviews(task.task_id)[-1]["action"] == "NAMING_POLICY_SET"


def test_category_paths_nested_and_sanitized() -> None:
    tx = {
        "categories": [
            {"category_id": "p", "name": "项目:甲", "parent_id": None},
            {"category_id": "c", "name": "合同/协议", "parent_id": "p"},
        ]
    }
    paths = category_paths(tx)
    assert paths["p"] == "项目_甲"
    assert paths["c"] == "项目_甲/合同_协议"
