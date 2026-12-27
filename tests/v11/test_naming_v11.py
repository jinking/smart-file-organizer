"""V1.1 naming engine: semantic dedup, original-name preference, key fields, quality."""
from __future__ import annotations

from backend.naming.naming import (
    assess_original_name,
    evaluate_name_quality,
    extract_key_tokens,
    resolve_names,
    suggest_base_name,
)
from backend.naming.policy import default_policy_dict, select_template_key
from tests.p2.util import make_profile


def _policy(**over):
    p = default_policy_dict()
    p.update(over)
    return p


def _contract(**kw):
    base = dict(
        document_type="医疗设备采购合同",
        title="医疗设备采购合同",
        dates={"issue_date": "2026-11-20", "signed_date": "2026-12-01", "expiry_date": None},
        entities={"organizations": ["上海明远医疗设备有限公司"], "persons": [], "projects": [], "products": [], "models": ["XH-9000"]},
        identifiers={"document_number": None, "contract_number": "HT-2026-001"},
    )
    base.update(kw)
    return make_profile("x", **base)


def test_templates_cover_new_document_kinds() -> None:
    policy = _policy()
    assert select_template_key(policy, make_profile("x", document_type="医疗设备采购合同"), {}) == "contract"
    assert select_template_key(policy, make_profile("x", document_type="产品检测报告"), {}) == "test_report"
    assert select_template_key(policy, make_profile("x", document_type="企业资质证书"), {}) == "qualification"
    assert select_template_key(policy, make_profile("x", document_type="会议纪要"), {}) == "meeting_minutes"
    assert select_template_key(policy, make_profile("x", document_type="期中试卷"), {}) == "teaching"
    assert select_template_key(policy, make_profile("x", document_type="课程讲义"), {}) == "teaching"
    assert select_template_key(policy, make_profile("x", document_type="普通文档"), {}) == "document"
    assert select_template_key(policy, make_profile("x", basis="METADATA", document_type="合同"), {}) == "original"


def test_semantic_dedup_folder_and_cross_field() -> None:
    # document_type repeats the folder name; title repeats the document type
    prof = make_profile(
        "x",
        document_type="合同",
        title="医疗设备采购合同",
        dates={"issue_date": None, "signed_date": "2026-12-01", "expiry_date": None},
        entities={"organizations": ["星河公司"], "persons": [], "projects": [], "products": [], "models": []},
        identifiers={"document_number": None, "contract_number": "HT-1"},
    )
    r = suggest_base_name(original_name="合同.pdf", profile=prof, policy=_policy(), folder="合同")
    assert r["name"] == "星河公司_医疗设备采购_HT-1_2026-12-01.pdf"
    assert r["quality"]["semantic_duplicate_count"] == 0
    assert r["quality"]["folder_duplicate"] == 0
    reasons = {d["reason"] for d in r["dedup_removed"]}
    assert "folder_duplicate" in reasons
    # subject derived from title that already contains document type and date
    prof2 = make_profile(
        "x",
        document_type="会议纪要",
        title="2026-12-01 项目启动会会议纪要",
        dates={"issue_date": "2026-12-01", "signed_date": None, "expiry_date": None},
    )
    r2 = suggest_base_name(original_name="notes.txt", profile=prof2, policy=_policy(), folder="会议纪要")
    assert r2["name"] == "项目启动会_2026-12-01.txt"
    assert "会议纪要" not in r2["name"]
    assert r2["quality"]["semantic_duplicate_count"] == 0


def test_key_fields_preserved_under_length_pressure() -> None:
    policy = _policy(limits={"max_component_length": 48, "max_path_length": 240})
    prof = _contract(title="医疗设备采购合同" + "很长的标题内容" * 8)
    r = suggest_base_name(original_name="scan.pdf", profile=prof, policy=policy)
    assert r["name"].endswith(".pdf")
    for key in ("HT-2026-001", "XH-9000"):
        assert key in r["name"]
    assert len(r["name"]) <= 48
    # long subject is trimmed, key fields are not dropped
    assert r["quality"]["key_tokens_preserved"] is True


def test_original_name_preferred_when_already_standard() -> None:
    prof = make_profile(
        "x",
        document_type="产品检测报告",
        dates={"issue_date": "2026-11-05", "signed_date": None, "expiry_date": None},
        entities={"organizations": [], "persons": [], "projects": [], "products": [], "models": ["XH-9000"]},
    )
    r = suggest_base_name(original_name="XH-9000检测报告_2026-11-05.pdf", profile=prof, policy=_policy())
    assert r["kept_original"] is True
    assert r["strategy"] == "keep_original"
    assert r["name"] == "XH-9000检测报告_2026-11-05.pdf"
    assert "KEEP_ORIGINAL_ALREADY_STANDARD" in r["reason_codes"]
    assert r["reason_text"]
    # assessment exposes document type/date detection
    a = assess_original_name("XH-9000检测报告_2026-11-05.pdf", prof)
    assert a["standard"] is True and a["has_document_type"] and a["has_date"]


def test_meaningless_original_is_renamed() -> None:
    prof = _contract()
    for original in ("d0002.docx", "scan.pdf", "IMG_0001.png", "新建文档.docx"):
        r = suggest_base_name(original_name=original, profile=prof, policy=_policy())
        assert r["kept_original"] is False, original
        assert r["name"].endswith("." + original.rsplit(".", 1)[1])
        assert "HT-2026-001" in r["name"]
        assert "GENERIC_ORIGINAL_REPLACED" in r["reason_codes"] or "ORIGINAL_IMPROVED" in r["reason_codes"]


def test_metadata_evidence_insufficient_keeps_original() -> None:
    prof = _contract(basis="METADATA")
    r = suggest_base_name(original_name="legacy.doc", profile=prof, policy=_policy(), file_rec={"original_name": "legacy.doc", "detected_type": "doc"})
    assert r["kept_original"] is True
    assert r["name"] == "legacy.doc"
    assert "KEEP_ORIGINAL" in " ".join(r["reason_codes"])
    assert r["evidence_sufficient"] is False


def test_user_override_priority_and_conflict() -> None:
    prof = _contract()
    res = resolve_names(
        [
            {"file_id": "a", "relative_path": "a/x.docx", "original_name": "x.docx", "profile": prof, "folder": "合同", "override_name": "手工命名"},
            {"file_id": "b", "relative_path": "b/y.docx", "original_name": "y.docx", "profile": prof, "folder": "合同", "override_name": "同名.pdf"},
            {"file_id": "c", "relative_path": "c/z.docx", "original_name": "z.docx", "profile": prof, "folder": "合同", "override_name": "同名.pdf"},
        ],
        policy=_policy(),
    )
    by = {r["file_id"]: r for r in res}
    assert by["a"]["name"] == "手工命名.docx"
    assert by["a"]["override"] is True and by["a"]["template"] == "user_override"
    assert by["a"]["strategy"] == "user_override"
    assert by["b"]["conflict"] and by["c"]["conflict"]
    assert by["b"]["name"] == by["c"]["name"] == "同名.pdf"
    assert by["b"]["conflict_reason"] == "NAME_CONFLICT_USER_OVERRIDE"


def test_quality_evaluator_reports_gates() -> None:
    prof = _contract()
    good = evaluate_name_quality("医疗设备采购合同_星河公司_HT-2026-001_2026-12-01.pdf", original_name="x.pdf", profile=prof, folder="合同", key_tokens=["HT-2026-001"])
    assert good["legal"] and good["extension_preserved"]
    assert good["semantic_duplicate_count"] == 0 and good["folder_duplicate"] == 0
    assert good["key_tokens_preserved"] is True and good["readable"] is True
    bad = evaluate_name_quality("合同/合同:合同_合同_副本.pdf", original_name="x.pdf", profile=prof, folder="合同", key_tokens=["HT-2026-001"])
    assert bad["legal"] is False
    assert bad["extension_preserved"] is True  # same extension
    assert evaluate_name_quality("x.txt", original_name="x.pdf")["extension_preserved"] is False
    assert bad["semantic_duplicate_count"] >= 1
    assert bad["folder_duplicate"] >= 1
    assert bad["key_tokens_preserved"] is False
    assert bad["score"] == 0


def test_version_token_regex_has_no_capture_group_regression() -> None:
    """Regression for 99-file dev set: _VERSION_TOKEN_RE has no capture group."""
    prof = make_profile("x", document_type="技术报告", title="系统升级说明 v1.2", version=None)
    tokens = extract_key_tokens(prof, "system_upgrade_v1.2", "系统升级说明 v1.2")
    assert "v1.2" in tokens


def test_quality_does_not_flag_distinct_code_tokens_or_symbols_as_duplicates() -> None:
    """Regression for 99-file dev set: '+', GPT/GPT-4o and short Chinese substrings."""
    prof = make_profile("x", document_type="普通文档")
    for name in (
        "为什么 ∠AFE=60°_全等 + 内角和 + 邻补角.png",
        "GPT Image 2 创作实战指南_GPT-4o_CLIP_DALL-E 3_2026年5月.md",
        "习题集_2025 年 315 省考整理题目（不含 12.8 省考）.pdf",
    ):
        q = evaluate_name_quality(name, original_name="d0001.bin", profile=prof)
        assert q["semantic_duplicate_count"] == 0, (name, q["duplicates"])
    q_dup = evaluate_name_quality("合同_合同.pdf", original_name="x.pdf", profile=prof)
    assert q_dup["semantic_duplicate_count"] == 1


def test_version_embedded_in_title_is_preserved() -> None:
    """Regression for 99-file dev set: version embedded in a long title must survive dedup/length trimming."""
    prof = make_profile("x", document_type="学习笔记", title="个人系统｜跨学科候选工具目录 v0.1", version="v0.1")
    r = suggest_base_name(original_name="notes.docx", profile=prof, policy=_policy(), folder="")
    assert "v0.1" in r["name"]
    assert r["quality"]["key_tokens_preserved"] is True


def test_critical_version_survives_title_only_template_and_length_pressure() -> None:
    prof = make_profile("x", document_type="学习笔记", title="个人系统｜跨学科候选工具目录 v0.1", version="v0.1")
    policy = _policy(templates={"document": ["date", "document_type", "title"]})
    r = suggest_base_name(original_name="notes.docx", profile=prof, policy=policy, folder="学习笔记与教程")
    assert "v0.1" in r["name"]
    assert r["quality"]["key_tokens_preserved"] is True


def test_six_segment_contract_name_is_readable() -> None:
    prof = _contract()
    name = "PRJ-XS-2027_设备采购合同_星枢软件工作室_星枢平台采购合同_HT-XS-2701_2027-08-08.txt"
    q = evaluate_name_quality(name, original_name="采购协议.txt", profile=prof)
    assert q["readable"] is True and q["semantic_duplicate_count"] == 0


def test_products_listing_does_not_explode_name() -> None:
    """Regression: a bid response listing many products must not concatenate every
    product name into the filename (observed 120-char name pushed subject/date out)."""
    prof = make_profile(
        "x",
        document_type="投标文件",
        title="2026年医院后勤管理系统运维服务磋商响应文件",
        dates={"issue_date": "2026-11-23", "signed_date": None, "expiry_date": None},
        entities={
            "organizations": ["北京中科医信科技有限公司"],
            "persons": [],
            "projects": ["2026年医院后勤管理系统运维服务"],
            "products": [
                "综合能耗智能监管系统V2.0",
                "医疗废物全周期智能管理系统V1.0",
                "智能水控管理系统V1.0",
                "医用气体智能监测预警系统V1.0",
                "公区照明监控管理系统V1.0",
                "供配电监测管理系统V1.0",
                "UPS智能监测管理系统V1.0",
            ],
            "models": [],
        },
        identifiers={"document_number": "SJT20261116-005", "contract_number": None},
    )
    tokens = extract_key_tokens(prof, "2026磋商响应文件-中科医信", prof["title"])
    product_tokens = [t for t in tokens if t not in ("SJT20261116-005",)]
    # only one representative product token may be kept (not the whole listing)
    assert len(product_tokens) <= 1, product_tokens
    assert "SJT20261116-005" in tokens
    r = suggest_base_name(original_name="2026磋商响应文件-中科医信.docx", profile=prof, policy=_policy(), folder="合同授权与投标文件")
    assert len(r["name"]) <= 80, (len(r["name"]), r["name"])
    # subject stays in the name (not displaced by concatenated products)
    assert "磋商响应文件" in r["name"]
    assert "2026-11-23" in r["name"]
    assert "SJT20261116-005" in r["name"]
    # at most two appended key tokens after the template fields
    assert len(r["key_tokens_added"]) <= 2


def test_models_take_priority_over_product_listing() -> None:
    """When an explicit model identifier exists, product listings are not key tokens."""
    prof = make_profile(
        "x",
        document_type="产品检测报告",
        title="XH-9000 产品检测报告",
        entities={"organizations": [], "persons": [], "projects": [], "products": ["配套探头V1.0", "软件套件V2.0"], "models": ["XH-9000"]},
    )
    tokens = extract_key_tokens(prof, "scan", prof["title"])
    assert "XH-9000" in tokens
    assert not any("V1.0" in t or "V2.0" in t for t in tokens if t != "XH-9000")


def test_models_listing_does_not_explode_name() -> None:
    """Regression: a contract listing 18 device models must not concatenate all
    model ids into the name (observed: 130-char target path, subject displaced)."""
    models = [
        "S5735S-L32ST4X-A", "S5720S-52P-LI-AC", "SM-WM-US", "SM-FM-VX", "SM-DT-LB500",
        "SM-EEM-SF", "SM-SW-CEAM", "SM-SW-PSDM", "SM-GSR-CO2", "SM-PE-WAC",
        "SM-SW-MWS", "SM-PM-DS", "SM-HS-MGS-1000", "SM-SW-GASM", "SM-HS-UPS-2000",
        "SM-PE-COC-1027", "MW-D46-S1", "VC-A30-2U",
    ]
    prof = make_profile(
        "x",
        document_type="合同",
        title="医院后勤管理系统运维服务合同",
        dates={"issue_date": "2025-11-25", "signed_date": None, "expiry_date": None},
        entities={"organizations": ["北京世纪坛医院"], "persons": [], "projects": [], "products": [], "models": models},
        identifiers={"document_number": None, "contract_number": None},
    )
    r = suggest_base_name(
        original_name="医院后勤管理系统运维服务合同20251125.docx", profile=prof, policy=_policy(), folder="合同授权与投标文件"
    )
    assert len(r["name"]) <= 90, (len(r["name"]), r["name"])
    # the JSON code-token scan may still recover a couple of model ids, but only
    # a bounded number is appended (MAX_APPENDED_KEY_TOKENS = 2), never the whole listing
    present = [m for m in models if m in r["name"]]
    assert len(present) <= 2, present
    assert len(r["key_tokens_added"]) <= 2


def test_quality_evaluator_flags_oversized_segment() -> None:
    """Defence 1: a single over-long segment (concatenated products/models) must be
    flagged SEGMENT_TOO_LONG and make the name unreadable."""
    from backend.naming.naming import MAX_SEGMENT_LEN

    one_part = (
        "SJT20261116-005_综合能耗智能监管系统V2.0医疗废物全周期智能管理系统V1.0智能水控管理系统V1.0"
        "医用气体智能监测预警系统V1.0公区照明监控管理系统V1.0供配电监测管理系统V1.0UPS智能监测管理系统V1.0.docx"
    )
    q = evaluate_name_quality(one_part, original_name="2026磋商响应文件-中科医信.docx")
    assert "SEGMENT_TOO_LONG" in q["issues"]
    assert q["readable"] is False
    assert q["longest_segment"] > MAX_SEGMENT_LEN
    # a legitimately long original title (not a concatenation) stays readable
    legit = "把一本书做成 AI skill，挂闲鱼 ¥19.9、小红书 ¥99~199——保姆级教程，全部开源直接抄！_Claude Opus 4.8.md"
    ql = evaluate_name_quality(legit, original_name="x.md")
    assert "SEGMENT_TOO_LONG" not in ql["issues"]
    assert ql["readable"] is True


def test_listing_profiles_evaluated_readable_and_bounded() -> None:
    """Defence 2: listing-type profiles must not be reported as 'not readable' by
    accident, and the generated name must stay bounded."""
    prof = make_profile(
        "x",
        document_type="投标文件",
        title="2026年医院后勤管理系统运维服务磋商响应文件",
        dates={"issue_date": "2026-11-23", "signed_date": None, "expiry_date": None},
        entities={
            "organizations": ["北京中科医信科技有限公司"],
            "persons": [],
            "projects": ["2026年医院后勤管理系统运维服务"],
            "products": [
                "综合能耗智能监管系统V2.0", "医疗废物全周期智能管理系统V1.0", "智能水控管理系统V1.0",
                "医用气体智能监测预警系统V1.0", "公区照明监控管理系统V1.0", "供配电监测管理系统V1.0",
                "UPS智能监测管理系统V1.0",
            ],
            "models": [],
        },
        identifiers={"document_number": "SJT20261116-005", "contract_number": None},
    )
    r = suggest_base_name(original_name="2026磋商响应文件-中科医信.docx", profile=prof, policy=_policy(), folder="合同授权与投标文件")
    assert r["quality"]["readable"] is True
    assert r["quality"]["longest_segment"] <= 60
    assert len(r["name"]) <= 90


# --------------------------------------------------------------------------
# A: title that carries a file extension must not produce a doubled extension
# --------------------------------------------------------------------------
def test_title_with_extension_does_not_double_extension() -> None:
    from backend.naming.naming import derive_subject

    assert derive_subject("LWScreenShot 2026-12-14 at 10.41.47.png", "图片", None, []) == "LWScreenShot at 10.41.47"
    assert derive_subject("截屏2026-12-14 17.57.53.png", "图片", None, []) == "截屏 17.57.53"
    # a dotted version is NOT an extension
    assert derive_subject("Medical Report v1.2", "报告", None, []) == "Medical Report v1.2"

    prof = make_profile(
        "x",
        document_type="图片",
        title="LWScreenShot 2026-12-14 at 10.41.47.png",
        basis="CONTENT",
    )
    # force a non-generic type so the template renders the subject
    prof["document_type"] = "截图说明"
    r = suggest_base_name(original_name="LWScreenShot 2026-12-14 at 10.41.47.png", profile=prof, policy=_policy())
    assert not r["name"].lower().endswith(".png.png"), r["name"]
    assert r["name"].count(".png") == 1


# --------------------------------------------------------------------------
# B: balanced brackets survive; only dangling edge brackets are stripped
# --------------------------------------------------------------------------
def test_subject_keeps_balanced_brackets() -> None:
    from backend.naming.naming import derive_subject

    assert derive_subject("电子发票（普通发票）", None, None, []) == "电子发票(普通发票)"
    assert derive_subject("标题(含括号说明)", None, None, []) == "标题(含括号说明)"
    assert derive_subject("(括号在首部)标题", None, None, []) == "(括号在首部)标题"
    # dangling edge brackets are still removed
    assert derive_subject("(未闭合", None, None, []) == "未闭合"
    assert derive_subject("未闭合)", None, None, []) == "未闭合"


# --------------------------------------------------------------------------
# C: a generic document_type (图片/其他) is not used as a forced prefix
# --------------------------------------------------------------------------
def test_generic_document_type_not_prefixed() -> None:
    prof = make_profile(
        "x",
        document_type="图片",
        title="阴影面积挑战",
        dates={"issue_date": "2026-12-05", "signed_date": None, "expiry_date": None},
        basis="CONTENT",
    )
    r = suggest_base_name(original_name="d0001.png", profile=prof, policy=_policy(), folder="数学教学与题库")
    assert not r["name"].startswith("图片_"), r["name"]
    assert "阴影面积挑战" in r["name"]

    # a real business type is still used as prefix
    contract = make_profile(
        "x",
        document_type="合同",
        title="设备采购合同",
        dates={"issue_date": "2026-12-01", "signed_date": "2026-12-01", "expiry_date": None},
        entities={"organizations": ["星河公司"], "persons": [], "projects": [], "products": [], "models": []},
        identifiers={"document_number": None, "contract_number": "HT-1"},
    )
    rc = suggest_base_name(original_name="d0002.pdf", profile=contract, policy=_policy(), folder="商务资料")
    assert "合同" in rc["name"], rc["name"]


def test_head_noun_document_type_not_stripped_to_bare_modifier() -> None:
    """A document_type that is the title's trailing head noun must not be removed when
    the remainder would end in a bare modifier (电子普通 / 电子普通发票)."""
    from backend.naming.naming import derive_subject

    # stripping 发票 would leave "北京增值税电子普通" (ends in modifier 普通) -> keep title
    assert derive_subject("北京增值税电子普通发票", "发票", None, []) == "北京增值税电子普通发票"
    # ordinary cases: stripping still leaves a noun phrase -> stripped as before
    assert derive_subject("医院后勤管理系统运维服务合同", "合同", None, []) == "医院后勤管理系统运维服务"
    assert derive_subject("2026-12-01 项目启动会会议纪要", "会议纪要", None, []) == "项目启动会"
    # a type word appearing twice whose removal empties/leaves a bare modifier in
    # brackets is also left intact ("电子发票(普通发票)—…" -> "电子 (普通 )—…")
    assert (
        derive_subject("电子发票（普通发票）—北京大学人民医院 伤口敷贴", "发票", None, [])
        == "电子发票(普通发票)—北京大学人民医院 伤口敷贴"
    )

    prof = make_profile(
        "x",
        document_type="发票",
        title="北京增值税电子普通发票",
        dates={"issue_date": "2026-04-27", "signed_date": None, "expiry_date": None},
        identifiers={"document_number": "64731364", "contract_number": None},
    )
    r = suggest_base_name(original_name="发票.pdf", profile=prof, policy=_policy(), folder="发票税务与交易凭证")
    assert "北京增值税电子普通发票" in r["name"], r["name"]
    assert r["name"].endswith(".pdf")
    assert r["quality"]["readable"] is True
