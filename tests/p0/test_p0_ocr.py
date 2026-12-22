from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIX = ROOT / "benchmarks" / "synthetic" / "p0"
pytestmark = [
    pytest.mark.cloud,
    pytest.mark.skipif(not FIX.exists(), reason="run scripts/make_synthetic_fixtures.py first"),
]


def _client():
    from backend.config import load_config
    from backend.ocr_cloud import PaddleOCRCloudClient

    client = PaddleOCRCloudClient(load_config())
    if not client.available:
        pytest.skip("PADDLEOCR_API_TOKEN not configured")
    return client


def test_paddleocr_cloud_reads_scanned_pdf():
    res = _client().recognize_file(FIX / "scanned_zh.pdf")
    text = "\n".join(res.pages)
    assert "医疗设备采购合同" in text
    assert "HT-2026-001" in text


def test_paddleocr_cloud_reads_chinese_image():
    res = _client().recognize_file(FIX / "scan_zh.png")
    text = "\n".join(res.pages)
    assert "医疗设备采购合同" in text
    assert "HT-2026-001" in text
