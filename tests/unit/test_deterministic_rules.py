"""Deterministic format/content-cue rule layer (rule layer v2)."""
from __future__ import annotations

from backend.classification.deterministic import (
    RULE_VERSION,
    deterministic_classification,
    normalize_document_type,
    resolve_category_id,
    type_to_label,
)

TAXONOMY = {
    "categories": [
        {"category_id": "c-tender", "name": "招投标文件"},
        {"category_id": "c-contract", "name": "合同协议"},
        {"category_id": "c-teach", "name": "教学与考试资料"},
        {"category_id": "c-research", "name": "研究报告"},
        {"category_id": "c-notes", "name": "学习笔记与教程"},
        {"category_id": "c-code", "name": "代码与技术文档"},
        {"category_id": "c-image", "name": "图片素材"},
        {"category_id": "c-zip", "name": "压缩包"},
        {"category_id": "c-book", "name": "电子书"},
        {"category_id": "c-other", "name": "其他"},
    ]
}


def _det(name: str, text: str = "", detected_type: str | None = None):
    return deterministic_classification(original_name=name, detected_type=detected_type, text=text)


def test_format_rules_cover_container_media_and_code() -> None:
    cases = {
        "a.zip": ("压缩包", "压缩包", "format:.zip"),
        "a.epub": ("电子书", "电子书", "format:.epub"),
        "a.png": ("图片素材", "图片", "format:.png"),
        "a.py": ("代码与技术文档", "源代码", "format:.py"),
        "a.json": ("代码与技术文档", "数据文件", "format:.json"),
        "a.yaml": ("代码与技术文档", "配置文件", "format:.yaml"),
        "a.html": ("代码与技术文档", "网页文件", "format:.html"),
    }
    for name, (label, dt, rule) in cases.items():
        det = _det(name)
        assert det is not None, name
        assert (det.label, det.document_type, det.rule) == (label, dt, rule), name


def test_content_cues() -> None:
    tender = "招标公告\n项目编号：0701-2026\n投标人须知\n一、项目概况\n" + "采购需求说明。" * 20
    det = _det("匿名.docx", tender)
    assert det is not None and (det.label, det.document_type, det.rule) == ("招投标文件", "招标文件", "cue:tender")

    contract = "商品销售合同\n合同编号：HT-2026-001\n买方：甲公司\n卖方：乙公司\n" + "双方权利义务条款。" * 20
    det = _det("匿名.pdf", contract)
    assert det is not None and (det.label, det.document_type, det.rule) == ("合同协议", "合同", "cue:contract")

    exam = "2025 初一数学期中\n考生须知\n1.本试卷共8页\n一、选择题（每题2分）\n" + "1. 下列各数中最小的是（ ）\n" * 10
    det = _det("匿名.pdf", exam)
    assert det is not None and det.label == "教学与考试资料" and det.rule == "cue:exam"
    assert det.document_type == "试卷"

    calc = "日期：____ 用时：____\n一、口算\n2+3=  7+2=  6+4=\n" + "5+5=  9-3=  8-4=  12-2=  " * 10
    det = _det("匿名.pdf", calc)
    assert det is not None and det.document_type == "练习题"

    teach = "初中数学自主学习单\n使用说明：本学习单直通中考。概念篇、考情篇、提升篇。\n" + "代数与几何复习要点。" * 20
    det = _det("匿名.pdf", teach)
    assert det is not None and det.label == "教学与考试资料" and det.document_type == "学案"

    research = "# 执行摘要\n本报告给出行业研究方法与结论。关键词：智能体；参考文献\n" + "分析正文。" * 30
    det = _det("匿名.md", research)
    assert det is not None and det.label == "研究报告" and det.rule == "cue:research"

    tutorial = "# 如何使用某工具\n本文是一篇入门教程，介绍安装与使用步骤。\n" + "操作步骤说明。" * 20
    det = _det("匿名.md", tutorial)
    assert det is not None and det.label == "学习笔记与教程"

    note = "# 今日复盘\n记录了几条想法与待办事项。\n" + "零散记录内容。" * 20
    det = _det("匿名.md", note)
    assert det is not None and det.rule == "cue:text_default" and det.document_type == "学习笔记"


def test_cues_do_not_fire_on_short_or_incidental_text() -> None:
    assert _det("匿名.pdf", "合同") is None
    # a markdown note that merely mentions 招标文件 as an example is not a tender
    note = "# 重建技能问题清单\n来源：两次真实重建实战\n- 食堂承包招标文件（137 段）\n- 招标文件格式范文\n" + "问题与修复建议。" * 30
    det = _det("匿名.md", note)
    assert det is not None and det.label == "学习笔记与教程"


def test_type_normalization_and_label_mapping() -> None:
    assert normalize_document_type("学习资料") == "学案"
    assert normalize_document_type("学习单") == "学案"
    assert normalize_document_type("教学审核稿") == "教案"
    assert normalize_document_type("审核记录") == "学习笔记"
    assert normalize_document_type("解题报告") == "研究报告"
    assert normalize_document_type("医疗设备采购合同") == "合同"
    assert type_to_label("医疗设备采购合同") == "合同协议"
    assert type_to_label("试卷") == "教学与考试资料"
    assert type_to_label("投资方法审阅稿") is None  # non-standard synonym → must be normalised


def test_resolve_category_exact_token_and_abstain() -> None:
    assert resolve_category_id("压缩包", TAXONOMY) == "c-zip"
    assert resolve_category_id("招投标文件", TAXONOMY) == "c-tender"
    assert resolve_category_id("其他", TAXONOMY) == "c-other"
    assert resolve_category_id("不存在的类别", TAXONOMY) is None
    # ambiguous token overlap → abstain rather than guess
    amb = {"categories": [{"category_id": "a", "name": "合同资料"}, {"category_id": "b", "name": "合同档案"}]}
    assert resolve_category_id("合同协议", amb) is None


def test_rule_version_is_stable() -> None:
    assert RULE_VERSION == "det-v2"
