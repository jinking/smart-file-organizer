"""V1.1 semantic profile: format/type/business separation, evidence sources, METADATA_ONLY."""
from __future__ import annotations

from pathlib import Path

from backend.profiling.semantics import (
    business_category_for,
    enrich_profile_semantics,
    file_format_for,
    infer_from_filename,
)
from tests.p2.util import make_profile, seed_task


def _file(fid="f1", name="合同.txt", detected="txt", rel="docs/合同.txt"):
    return {"id": fid, "task_id": "t1", "original_name": name, "relative_path": rel, "detected_type": detected, "size": 10, "sha256": "a" * 64}


def _extraction(status="SUCCESS", segments=None, warnings=None, detected="txt"):
    return {
        "extraction_status": status,
        "extraction_method": "text",
        "segments": segments or [],
        "metadata": {"original_name": "合同.txt", "detected_type": detected},
        "warnings": warnings or [],
    }


def _seg(sid="s1", text="医疗设备采购合同\n合同编号：HT-2026-001\n甲方：上海明远医疗设备有限公司", method="text"):
    return {"segment_id": sid, "text": text, "locator": "lines 1-3", "source_method": method}


def test_three_concepts_are_separate_and_evidence_traceable() -> None:
    prof = make_profile(
        "f1",
        document_type="医疗设备采购合同",
        title="医疗设备采购合同",
        domain="医疗",
        entities={"organizations": ["上海明远医疗设备有限公司"], "persons": [], "projects": [], "products": [], "models": []},
        dates={"issue_date": "2026-12-01", "signed_date": None, "expiry_date": None},
        identifiers={"document_number": None, "contract_number": "HT-2026-001"},
        evidence=[
            {"field": "document_type", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "医疗设备采购合同", "locator": "lines 1-3"},
            {"field": "title", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "医疗设备采购合同", "locator": "lines 1-3"},
            {"field": "identifiers.contract_number", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "HT-2026-001", "locator": "lines 1-3"},
            {"field": "dates.issue_date", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "医疗设备采购合同", "locator": "lines 1-3"},
            {"field": "entities.organizations", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "上海明远医疗设备有限公司", "locator": "lines 1-3"},
        ],
    )
    fr = _file()
    ex = _extraction(segments=[_seg()])
    summary = enrich_profile_semantics(prof, file_rec=fr, extraction=ex, segments=[_seg()], metadata=ex["metadata"])
    assert prof["file_format"] == "txt"
    assert prof["document_type"] == "医疗设备采购合同"
    assert prof["business_category"] == "合同管理"
    assert prof["content_parsed"] is True
    assert prof["source_file"]["file_id"] == "f1"
    assert prof["source_file"]["original_name"] == "合同.txt"
    # every evidence item carries the server file_id
    assert prof["evidence"] and all(e["file_id"] == "f1" for e in prof["evidence"])
    assert summary["policy_version"] == "semantic-v1"
    # key fields have field_sources with sources and file ids
    fs = prof["field_sources"]
    assert fs["document_type"][0]["source"] == "TEXT_SEGMENT"
    assert fs["business_category"][0]["source"] == "TEXT_SEGMENT"
    assert fs["file_format"][0]["source"] == "METADATA"
    assert fs["file_format"][0]["file_id"] == "f1"


def test_metadata_only_never_presents_model_guesses_as_content() -> None:
    prof = make_profile(
        "f1",
        document_type="医疗设备采购合同",
        title="医疗设备采购合同",
        summary="模型猜测的合同摘要",
        domain="医疗",
        business_purpose="采购归档",
        topics=["采购"],
        keywords=["合同"],
        entities={"organizations": ["上海明远医疗设备有限公司"], "persons": [], "projects": [], "products": [], "models": ["XH-9000"]},
        dates={"issue_date": "2026-12-01", "signed_date": None, "expiry_date": None},
        identifiers={"document_number": None, "contract_number": "HT-2026-001"},
        basis="CONTENT",
        needs_review=False,
        review_reasons=[],
        evidence=[{"field": "title", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "编造", "locator": "lines 1"}],
    )
    fr = _file(name="d0002.doc", detected="doc", rel="raw/d0002.doc")
    ex = _extraction(status="METADATA_ONLY", segments=[], warnings=["LEGACY_OFFICE_NO_CONVERTER"], detected="doc")
    summary = enrich_profile_semantics(prof, file_rec=fr, extraction=ex, segments=[], metadata={"original_name": "d0002.doc", "detected_type": "doc"})
    assert prof["basis"] == "METADATA"
    assert prof["content_parsed"] is False
    assert prof["extraction_status"] == "METADATA_ONLY"
    assert prof["title"] == "d0002.doc"
    assert prof["summary"] is None and prof["domain"] is None and prof["business_purpose"] is None
    assert prof["topics"] == [] and prof["keywords"] == []
    assert prof["entities"]["organizations"] == [] and prof["entities"]["models"] == []
    assert prof["dates"] == {"issue_date": None, "signed_date": None, "expiry_date": None}
    assert prof["identifiers"] == {"document_number": None, "contract_number": None}
    assert prof["document_type"] is None and prof["business_category"] is None
    assert prof["needs_review"] is True
    assert "METADATA_ONLY" in prof["review_reasons"]
    assert "LEGACY_OFFICE_NO_CONVERTER" in prof["review_reasons"]
    assert "DOCUMENT_TYPE_UNVERIFIED" in prof["review_reasons"]
    assert {e["source"] for e in prof["evidence"]} <= {"METADATA", "FILENAME_INFERENCE"}
    assert all(e["file_id"] == "f1" for e in prof["evidence"])
    assert summary["meta_only"] is True
    assert "summary" in summary["cleared_fields"]


def test_metadata_only_filename_inference_for_legacy_tender_doc() -> None:
    # original display name 13_招标文件正文.doc is metadata-only: inference is labelled FILENAME_INFERENCE
    prof = make_profile("f2", document_type="合同", title="x", summary="y", basis="CONTENT")
    fr = _file(fid="f2", name="13_招标文件正文.doc", detected="doc", rel="raw/13_招标文件正文.doc")
    ex = _extraction(status="METADATA_ONLY", segments=[], warnings=["LEGACY_OFFICE_NO_CONVERTER"], detected="doc")
    ex["metadata"]["original_name"] = "13_招标文件正文.doc"
    enrich_profile_semantics(prof, file_rec=fr, extraction=ex, segments=[], metadata=ex["metadata"])
    assert prof["title"] == "13_招标文件正文.doc"
    assert prof["document_type"] == "招标文件"
    assert prof["business_category"] == "招投标采购"
    assert prof["content_parsed"] is False
    assert prof["basis"] == "METADATA"
    by_field = {e["field"]: e for e in prof["evidence"]}
    assert by_field["document_type"]["source"] == "FILENAME_INFERENCE"
    assert by_field["document_type"]["quote"] == "13_招标文件正文.doc"
    assert by_field["document_type"]["file_id"] == "f2"
    assert by_field["business_category"]["source"] == "FILENAME_INFERENCE"
    assert prof["summary"] is None and prof["entities"]["organizations"] == []
    # direct helper: anonymous d0002.doc has no filename cue -> no guessed type
    assert infer_from_filename("d0002.doc") is None
    assert infer_from_filename("13_招标文件正文.doc")["document_type"] == "招标文件"


def test_file_format_business_category_helpers() -> None:
    assert file_format_for({"original_name": "a.DOC"}, None, "a.DOC") == "doc"
    assert file_format_for({"original_name": "a.jpeg"}, None, "a.jpeg") == "jpg"
    assert file_format_for({"original_name": "noext", "detected_type": "pdf"}, None, "noext") == "pdf"
    assert business_category_for("医疗设备采购合同") == "合同管理"
    assert business_category_for("招标文件") == "招投标采购"
    assert business_category_for("产品检测报告") == "质量检测"
    assert business_category_for("会议纪要") == "会议管理"
    assert business_category_for(None, "医疗") == "医疗"


def test_ocr_source_method_survives_payload_and_evidence_validation() -> None:
    """Regression: sampler dropped source_method, causing OCR evidence to be rejected."""
    from backend.profiling.evidence import validate_profile
    from backend.profiling.sampler import build_payload

    f = _file("f2", "scan.pdf", detected="pdf", rel="scan/scan.pdf")
    extraction = _extraction(
        segments=[{"segment_id": "s1", "locator": "page 1", "source_method": "paddleocr",
                   "text": "产品型号：YL-A803\n标题：设备检验扫描件"}],
        detected="pdf",
    )
    bundle = build_payload(f, extraction, goal="", apply_privacy=False)
    assert bundle.payload["segments"][0].get("source_method") == "paddleocr"
    prof = make_profile("f2", document_type="产品检测报告", basis="CONTENT")
    prof["entities"] = {"organizations": [], "persons": [], "projects": [], "products": [], "models": ["YL-A803"]}
    prof["evidence"] = [
        {"field": "entities.models", "source": "OCR", "source_ref": "s1",
         "quote": "产品型号：YL-A803", "locator": "page 1", "file_id": "f2"},
        {"field": "document_type", "source": "OCR", "source_ref": "s1",
         "quote": "设备检验扫描件", "locator": "page 1", "file_id": "f2"},
    ]
    validated, ev = validate_profile(
        prof, file_id="f2", segments=bundle.payload["segments"],
        metadata=bundle.payload["metadata"], extraction_status="SUCCESS",
    )
    assert ev.invalid == []
    assert validated["entities"]["models"] == ["YL-A803"]
    assert all(e["source"] == "OCR" for e in validated["evidence"])
