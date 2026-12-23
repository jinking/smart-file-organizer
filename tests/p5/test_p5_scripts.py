"""P5 evaluation-harness unit tests (offline, no model calls, no real data)."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts.p5_common import CATEGORY_EQUIV, EXCLUDE_NAME_RE, LABELS, P5_GOAL, TYPE_EQUIV, lock_digest
from scripts.p5_evaluate import canon_category, canon_type, evidence_metrics, pct
from scripts.p5_report import fmt, gate_table
from scripts.p5_review_execute import validate_name_rule

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"


# ---------------------------------------------------------------------------
# labels / goal / digest
# ---------------------------------------------------------------------------

def test_goal_lists_every_label_and_label_order_is_unique():
    assert len(LABELS) == len(set(LABELS)) == 10
    for label in LABELS:
        assert label in P5_GOAL
    assert {lbl for lbl, _ in CATEGORY_EQUIV} == set(LABELS)
    assert {lbl for lbl, _ in TYPE_EQUIV} == set(LABELS)


def test_lock_digest_is_stable_and_order_independent():
    a = lock_digest({"files": [{"id": "x", "label": "研究报告"}], "n": 1})
    b = lock_digest({"n": 1, "files": [{"label": "研究报告", "id": "x"}]})
    assert a == b and len(a) == 64
    assert a != lock_digest({"files": [{"id": "x", "label": "教学与考试资料"}], "n": 1})


def test_exclusion_rules_match_sensitive_names_and_allow_normal_notes():
    sensitive = [
        "my_api_key.txt", "credentials.json", "支付宝账单2025.csv", "银行流水.pdf",
        "身份证正反面.jpg", "病历记录.docx", "起诉状.pdf", "微信聊天记录.txt",
        "营业执照扫描件.pdf", "康复.json", "个人简历.md", "z-library 某书.epub",
    ]
    for name in sensitive:
        assert EXCLUDE_NAME_RE.search(name), name
    normal = [
        "2025 北京四中初三期中数学试卷.pdf", "设备采购招标文件.docx", "研究报告_行业分析.pdf",
        "lesson_notes.md", "main.py", "README.md",
    ]
    for name in normal:
        assert not EXCLUDE_NAME_RE.search(name), name


# ---------------------------------------------------------------------------
# equivalence tables + metrics helpers
# ---------------------------------------------------------------------------

def test_canon_category_prefers_first_matching_label_by_table_order():
    assert canon_category("教学与考试资料") == "教学与考试资料"
    assert canon_category("招投标文件") == "招投标文件"
    assert canon_category("其他资料") == "其他"
    assert canon_category("完全不相关") is None
    assert canon_category(None) is None


def test_canon_type_maps_free_text_document_types():
    assert canon_type("试卷") == "教学与考试资料"
    assert canon_type("数学期中考试试卷（含参考答案）") == "教学与考试资料"
    assert canon_type("配置文件") == "代码与技术文档"
    assert canon_type("JSON 交接清单") == "代码与技术文档"
    assert canon_type("公开招标文件") == "招投标文件"
    assert canon_type("软件采购合同") == "合同协议"
    assert canon_type("图片") == "图片素材"
    assert canon_type("PNG 图像") == "图片素材"
    assert canon_type("") is None


def test_pct_handles_zero_denominator():
    assert pct(1, 2) == 50.0
    assert pct(None, 0) is None
    assert pct(0, 0) is None


def _split_data(profile: dict, segments: list[dict], metadata: dict) -> dict:
    import json

    return {
        "profiles": {"f1": {"profile_json": json.dumps(profile, ensure_ascii=False)}},
        "extractions": {
            "f1": {
                "segments_json": json.dumps(segments, ensure_ascii=False),
                "metadata_json": json.dumps(metadata, ensure_ascii=False),
            }
        },
    }


def test_evidence_metrics_counts_only_traceable_claims():
    segments = [{"segment_id": "seg-1", "text": "招标公告：项目名称 设备采购，预算金额 100 万元。"}]
    profile = {
        "title": "设备采购招标公告",
        "document_type": "招标文件",
        "domain": None,
        "dates": {"issue_date": "2025-01-02"},
        "evidence": [
            {"field": "title", "source": "TEXT_SEGMENT", "source_ref": "seg-1", "quote": "设备采购"},
            {"field": "document_type", "source": "TEXT_SEGMENT", "source_ref": "seg-1", "quote": "招标公告"},
            {"field": "dates.issue_date", "source": "METADATA", "source_ref": "original_name"},
        ],
    }
    res = evidence_metrics(_split_data(profile, segments, {"size": 10}))
    assert res["claims_total"] == 3
    assert res["claims_traceable"] == 3
    assert res["ratio_pct"] == 100.0

    bad = {
        "title": "设备采购招标公告",
        "document_type": "招标文件",
        "evidence": [
            {"field": "title", "source": "TEXT_SEGMENT", "source_ref": "seg-1", "quote": "不存在的原文"},
            {"field": "document_type", "source": "TEXT_SEGMENT", "source_ref": "seg-404", "quote": "招标公告"},
            {"field": "document_type", "source": "METADATA", "source_ref": "not_a_metadata_field"},
        ],
    }
    res_bad = evidence_metrics(_split_data(bad, segments, {"size": 10}))
    assert res_bad["claims_total"] == 2
    assert res_bad["claims_traceable"] == 0
    assert res_bad["files_with_untraceable_claim"] == 1


# ---------------------------------------------------------------------------
# naming rule validation (P5 execution gate Q-07)
# ---------------------------------------------------------------------------

def test_validate_name_rule_accepts_clean_copy_path():
    ok, reason = validate_name_rule({"target_rel": "教学与考试资料/2025期中数学试卷.pdf"}, ".pdf")
    assert ok and reason == "ok"


@pytest.mark.parametrize(
    "target_rel, ext, expected",
    [
        ("教学与考试资料/a:b.pdf", ".pdf", "illegal_char"),
        ("教学与考试资料/名称. ", ".pdf", "trailing_dot_space"),
        ("教学与考试资料/名称.", ".pdf", "trailing_dot_space"),
        ("../escape.pdf", ".pdf", "bad_segment"),
        ("/abs/path.pdf", ".pdf", "bad_path"),
        ("教学与考试资料/名称.txt", ".pdf", "extension_changed"),
        ("教学与考试资料/" + "长" * 120 + ".pdf", ".pdf", "too_long"),
    ],
)
def test_validate_name_rule_rejects_bad_paths(target_rel, ext, expected):
    ok, reason = validate_name_rule({"target_rel": target_rel}, ext)
    assert not ok and reason == expected


# ---------------------------------------------------------------------------
# report rendering
# ---------------------------------------------------------------------------

def _metrics_stub(**overrides) -> dict:
    m = {
        "q01": {"scanned": 101, "denominator": 101, "pct": 100.0, "pass": True},
        "q02": {"numerator": 94, "denominator": 94, "pct": 100.0, "pass": True},
        "q03": {"numerator": 94, "denominator": 94, "pct": 100.0, "pass": True},
        "q04": {
            "numerator_content": 90, "denominator_content": 94, "pct_content": 95.74, "pass": True,
            "metadata_numerator": 6, "metadata_denominator": 7, "metadata_pct": 85.71,
            "overall_numerator": 96, "overall_denominator": 101, "overall_pct": 95.05,
        },
        "q05": {"claims_traceable": 10, "claims_total": 10, "ratio_pct": 100.0, "pass": True},
        "q06": {"numerator": 5, "denominator": 94, "pct": 5.32, "pass": True},
        "q07": {"numerator": 94, "denominator": 94, "pct": 100.0, "pass": True},
        "q08": {"numerator": 101, "denominator": 101, "pct": 100.0, "pass": True},
        "q09": {"numerator": 94, "denominator": 94, "pct": 100.0, "pass": True},
        "q10": {"violations": 0, "pass": True},
    }
    for k, v in overrides.items():
        m[k] = v
    return m


def test_gate_table_marks_pass_and_fail_rows_and_not_run_execution():
    rows = gate_table(_metrics_stub(q02={"numerator": 80, "denominator": 94, "pct": 85.11, "pass": False}, q07=None))
    joined = "\n".join(rows)
    assert "| Q-02" in joined and "FAIL" in joined
    assert "| Q-06" in joined and "≤20%" in joined
    q07_row = next(r for r in rows if r.startswith("| Q-07"))
    assert "NOT_RUN" in q07_row
    q10_row = next(r for r in rows if r.startswith("| Q-10"))
    assert "PASS" in q10_row


def test_gate_table_q04_reports_metadata_and_overall_rows():
    rows = gate_table(_metrics_stub())
    assert any("Q-04 元数据类" in r and "6/7" in r for r in rows)
    assert any("Q-04 总体" in r and "96/101" in r for r in rows)
    assert fmt(None) == "N/A"


# ---------------------------------------------------------------------------
# CLI safety: P5 scripts must not expose bypass flags
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "script",
    ["p5_prepare.py", "p5_run.py", "p5_review_execute.py", "p5_evaluate.py", "p5_report.py", "p5_verify.py"],
)
def test_p5_cli_scripts_have_no_yes_force_or_auto_approve_flags(script: str):
    text = (SCRIPTS / script).read_text(encoding="utf-8")
    forbidden = re.findall(r"add_argument\([^)]*--(?:yes|force|auto-approve|skip-review|no-review)\b", text)
    assert forbidden == []
