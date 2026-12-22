"""T-03..T-06 + SEC-15 (extraction side): four extractors and routing."""
from __future__ import annotations

import json

from backend.ocr_cloud import OCRCloudError
from tests.p1.util import FIXTURES, FakeOCR, extract_fixture, make_cfg


def test_t03_office_and_text_pdf_extract_chinese(tmp_path):
    cases = [
        ("normal_zh.pdf", "markitdown", "设备采购合同"),
        ("contract_zh.docx", "markitdown", "医疗设备采购合同"),
        ("budget_zh.xlsx", "markitdown", "报价明细"),
        ("report_zh.pptx", "markitdown", "项目验收汇报"),
        ("legacy_zh.xls", "markitdown", "报价"),
    ]
    for fixture, method, needle in cases:
        ex = extract_fixture(tmp_path / fixture.replace(".", "_"), fixture)
        assert ex.extraction_status == "SUCCESS", (fixture, ex.warnings)
        assert ex.extraction_method == method
        text = "\n".join(s.text for s in ex.segments)
        assert needle in text, fixture
        assert ex.segments and all(s.locator for s in ex.segments)


def test_t04_scanned_pdf_uses_ocr_only_with_consent(tmp_path):
    cfg = make_cfg(tmp_path)
    ocr = FakeOCR(["识别文本 医疗设备采购合同 编号 HT-2026-001"])
    ex = extract_fixture(tmp_path, "scanned_zh.pdf", cfg=cfg, ocr=ocr, consent=True)
    assert ex.extraction_method == "paddleocr"
    assert ex.extraction_status == "SUCCESS"
    assert ocr.calls == ["scanned_zh.pdf"]
    assert [s.locator for s in ex.segments] == ["page 1"]
    assert "医疗设备采购合同" in ex.segments[0].text
    assert ex.metadata["ocr_raw_pages"] == 1
    assert ex.metadata["page_count"] == 1

    # no consent -> no remote call, no fake text
    ocr2 = FakeOCR()
    ex2 = extract_fixture(tmp_path / "noconsent", "scanned_zh.pdf", cfg=make_cfg(tmp_path / "noconsent"), ocr=ocr2, consent=False)
    assert ocr2.calls == []
    assert ex2.extraction_status == "METADATA_ONLY"
    assert "OCR_NOT_CONSENTED" in ex2.warnings
    assert ex2.segments == []


def test_t04_mixed_pdf_marked_partial_with_ocr_coverage_warning(tmp_path):
    ocr = FakeOCR(["第一页文本 OCR", "第二页扫描 OCR"])
    ex = extract_fixture(tmp_path, "mixed_zh.pdf", ocr=ocr, consent=True)
    assert ex.extraction_method == "paddleocr"
    assert ex.extraction_status == "PARTIAL"
    assert "MIXED_PDF_OCR_COVERAGE" in ex.warnings
    assert [s.locator for s in ex.segments] == ["page 1", "page 2"]
    assert ex.metadata["mixed_pdf"] is True


def test_t04_ocr_page_budget_truncates_and_marks_partial(tmp_path):
    cfg = make_cfg(tmp_path, extraction={"ocr_page_budget": 4})
    ocr = FakeOCR([f"page text {i}" for i in range(1, 7)])  # 6 pages
    ex = extract_fixture(tmp_path, "scanned_zh.pdf", cfg=cfg, ocr=ocr, consent=True)
    assert ex.extraction_status == "PARTIAL"
    assert [s.locator for s in ex.segments] == ["page 1", "page 2", "page 3", "page 6"]
    assert ex.metadata["ocr_truncated"] is True
    assert ex.metadata["ocr_pages_processed"] == [1, 2, 3, 6]
    warn = next(w for w in ex.warnings if w.startswith("OCR_PAGE_BUDGET_EXCEEDED"))
    assert "processed=[1, 2, 3, 6]" in warn
    assert "unprocessed=4-5" in warn


def test_t04_image_ocr_and_unavailable_paths(tmp_path):
    ocr = FakeOCR(["图片文字 医疗设备采购合同"])
    ex = extract_fixture(tmp_path / "a", "scan_zh.png", ocr=ocr, consent=True)
    assert ex.extraction_method == "paddleocr" and ex.extraction_status == "SUCCESS"
    assert "医疗设备采购合同" in ex.segments[0].text

    ex_no = extract_fixture(tmp_path / "b", "scan_zh.png", consent=False)
    assert ex_no.extraction_status == "METADATA_ONLY" and "OCR_NOT_CONSENTED" in ex_no.warnings

    ex_unavail = extract_fixture(
        tmp_path / "c", "scan_zh.png", ocr=FakeOCR(available=False), consent=True
    )
    assert ex_unavail.extraction_status == "METADATA_ONLY" and "OCR_UNAVAILABLE" in ex_unavail.warnings

    ex_err = extract_fixture(
        tmp_path / "d", "scan_zh.png",
        ocr=FakeOCR(error=OCRCloudError("boom", code="OCR_CLOUD_TIMEOUT")), consent=True,
    )
    assert ex_err.extraction_status == "METADATA_ONLY"
    assert "OCR_FAILED:OCR_CLOUD_TIMEOUT" in ex_err.warnings

    ex_empty = extract_fixture(tmp_path / "e", "scan_zh.png", ocr=FakeOCR([""]), consent=True)
    assert ex_empty.extraction_status == "METADATA_ONLY" and "OCR_EMPTY" in ex_empty.warnings


def test_t05_archives_and_executables_metadata_only_no_markitdown(tmp_path, monkeypatch):
    import backend.extractors.markitdown_ext as md_ext

    def _forbidden():
        raise AssertionError("MarkItDown must not be called for archives/executables")

    monkeypatch.setattr(md_ext, "_markitdown", _forbidden)
    zip_ex = extract_fixture(tmp_path / "z", "archive.zip")
    assert zip_ex.extraction_method == "metadata"
    assert zip_ex.extraction_status == "METADATA_ONLY"
    assert zip_ex.segments == []
    blob = json.dumps(zip_ex.metadata, ensure_ascii=False)
    assert "inner" not in blob and "secret" not in blob  # no archive member names

    exe = extract_fixture(tmp_path / "e", "sample.exe")
    assert exe.extraction_method == "metadata"
    assert exe.extraction_status == "METADATA_ONLY"
    assert exe.segments == []
    assert "MZ" not in json.dumps(exe.metadata, ensure_ascii=False)

    for legacy in ("legacy_zh.doc", "legacy_zh.ppt"):
        ex = extract_fixture(tmp_path / legacy.replace(".", "_"), legacy)
        assert ex.extraction_status == "METADATA_ONLY"
        assert "LEGACY_OFFICE_NO_CONVERTER" in ex.warnings


def test_t06_text_code_json_csv_and_bad_encoding(tmp_path):
    ex = extract_fixture(tmp_path / "py", "code_sample.py")
    assert ex.extraction_method == "text" and ex.extraction_status == "SUCCESS"
    assert "def total" in ex.segments[0].text

    ex_json = extract_fixture(tmp_path / "json", "data_zh.json")
    assert ex_json.extraction_status == "SUCCESS" and "医疗设备采购" in ex_json.segments[0].text

    ex_csv = extract_fixture(tmp_path / "csv", "table_zh.csv")
    assert ex_csv.extraction_status == "SUCCESS" and "XH-9000" in ex_csv.segments[0].text

    # GB18030 text decodes without replacement
    ex_gbk = extract_fixture(tmp_path / "gbk", content="会议纪要\n医疗设备采购项目\n".encode("gb18030"), as_name="gbk.txt")
    assert ex_gbk.extraction_status == "SUCCESS"
    assert ex_gbk.metadata["encoding"] == "gb18030"
    assert "医疗设备采购项目" in ex_gbk.segments[0].text

    # undecodable bytes with .txt extension -> degrade to metadata only, no arbitrary strings scan
    garbage = bytes([0x80, 0x81, 0xFF, 0xFE, 0x00, 0x90, 0x8D] * 40)
    ex_bad = extract_fixture(tmp_path / "bad", content=garbage, as_name="bad.txt")
    assert ex_bad.extraction_status == "METADATA_ONLY"
    assert "TEXT_DECODE_FAILED" in ex_bad.warnings
    assert ex_bad.segments == []

    # unknown binary
    ex_unknown = extract_fixture(tmp_path / "unk", content=bytes(range(1, 256)) * 8, as_name="blob.xyz")
    assert ex_unknown.extraction_status == "UNKNOWN"
    assert ex_unknown.segments == []
    assert "UNKNOWN_TYPE" in ex_unknown.warnings


def test_t06_corrupted_docx_fails_explicitly(tmp_path):
    real = (FIXTURES / "contract_zh.docx").read_bytes()
    ex = extract_fixture(tmp_path / "a", content=real[: len(real) // 2], as_name="broken.docx")
    assert ex.extraction_method == "markitdown"
    assert ex.extraction_status == "FAILED"
    assert ex.warnings and ex.warnings[0].startswith("EXTRACTOR_ERROR")
    assert ex.segments == []

    # plain text masquerading as .docx is routed by real content with a mismatch warning
    ex_text = extract_fixture(tmp_path / "b", content="这其实是纯文本".encode("utf-8"), as_name="fake.docx")
    assert ex_text.extraction_method == "text"
    assert ex_text.extraction_status == "SUCCESS"
    assert any(w.startswith("EXTENSION_MISMATCH:.docx->") for w in ex_text.warnings)


def test_t06_extension_mismatch_warns_without_renaming(tmp_path):
    ex = extract_fixture(tmp_path, "notes_zh.txt", as_name="actually_text.pdf")
    assert ex.extraction_method == "text"
    assert any(w.startswith("EXTENSION_MISMATCH:.pdf->") for w in ex.warnings)
    assert ex.metadata["original_name"] == "actually_text.pdf"


def test_sec15_large_text_truncated_and_oversized_file_skipped(tmp_path):
    cfg = make_cfg(tmp_path / "a", extraction={"max_text_bytes": 200})
    ex = extract_fixture(tmp_path / "a", content=("A" * 1000 + "\n") * 5, as_name="big.txt", cfg=cfg)
    assert ex.extraction_status == "PARTIAL"
    assert any(w.startswith("TEXT_TRUNCATED_AT_200_BYTES") for w in ex.warnings)
    assert ex.metadata["truncated"] is True
    assert sum(len(s.text) for s in ex.segments) <= 200

    cfg2 = make_cfg(tmp_path / "b", extraction={"max_file_size_bytes": 10})
    ex2 = extract_fixture(tmp_path / "b", "contract_zh.docx", cfg=cfg2)
    assert ex2.extraction_status == "METADATA_ONLY"
    assert "FILE_TOO_LARGE" in ex2.warnings
    assert ex2.segments == []
