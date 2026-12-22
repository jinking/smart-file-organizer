from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "benchmarks" / "synthetic" / "p0"
pytestmark = pytest.mark.skipif(not FIX.exists(), reason="run scripts/make_synthetic_fixtures.py first")


def test_magika_detects_synthetic_types():
    from magika import Magika

    m = Magika()
    expected = {
        "normal_zh.pdf": "pdf",
        "contract_zh.docx": "docx",
        "budget_zh.xlsx": "xlsx",
        "report_zh.pptx": "pptx",
        "legacy_zh.doc": "doc",
        "legacy_zh.xls": "xls",
        "legacy_zh.ppt": "ppt",
        "scan_zh.png": "png",
        "archive.zip": "zip",
    }
    for name, label in expected.items():
        r = m.identify_path(str(FIX / name))
        assert r.output.label == label, f"{name}: {r.output.label}"


def test_markitdown_extracts_chinese_text():
    from markitdown import MarkItDown

    md = MarkItDown()
    for name in ["normal_zh.pdf", "contract_zh.docx", "budget_zh.xlsx", "report_zh.pptx", "legacy_zh.xls"]:
        text = md.convert(str(FIX / name)).text_content or ""
        assert any("\u4e00" <= c <= "\u9fff" for c in text), name
        assert "HT-2026-001" in text or "XH-9000" in text or "报价明细" in text, name


def test_scanned_pdf_has_no_text_layer():
    from markitdown import MarkItDown

    md = MarkItDown()
    text = md.convert(str(FIX / "scanned_zh.pdf")).text_content or ""
    assert text.strip() == ""


def test_legacy_doc_ppt_unsupported_by_markitdown():
    from markitdown import MarkItDown

    md = MarkItDown()
    for name in ["legacy_zh.doc", "legacy_zh.ppt"]:
        with pytest.raises(Exception):
            md.convert(str(FIX / name))


def test_zip_must_not_go_through_markitdown():
    # Documents the reason the product routes archives to MetadataExtractor only.
    from markitdown import MarkItDown

    text = MarkItDown().convert(str(FIX / "archive.zip")).text_content or ""
    assert "secret_note.txt" in text
