"""Live structured-output check against the configured OpenAI-compatible LLM.

Default target: MiniMax M3.1 Flash (https://api.minimaxi.com/v1).
Excluded from default pytest runs (marker: cloud). Run with:
    .venv/bin/python -m pytest -q -m cloud tests/p1/test_llm_live.py
"""
from __future__ import annotations

import pytest

from backend.config import load_config
from backend.llm.provider import build_llm_provider
from backend.llm.smoke import SMOKE_SCHEMA, SMOKE_SYSTEM_PROMPT

pytestmark = [pytest.mark.cloud]


def test_minimax_m31_flash_structured_output():
    cfg = load_config()
    provider = build_llm_provider(cfg)
    if not provider.available:
        pytest.skip(f"{cfg.llm.api_key_env} not configured")
    res = provider.generate_structured(
        task="llm_connectivity_smoke",
        system_prompt=SMOKE_SYSTEM_PROMPT,
        payload={
            "filename": "设备采购合同.pdf",
            "text": "设备采购合同\n合同编号：HT-2026-001\n甲方：北京星河科技有限公司",
        },
        response_schema=SMOKE_SCHEMA,
        timeout_s=60.0,
    )
    assert res.model == cfg.llm.model
    assert res.data["title"] == "设备采购合同"
    assert res.data["contract_no"] == "HT-2026-001"
    assert res.usage.get("total_tokens", 0) > 0


@pytest.mark.cloud
def test_minimax_m31_flash_profiles_contract_docx(tmp_path):
    """Real end-to-end P1 profile on one synthetic docx (scan -> extract -> MiniMax -> validate)."""
    from backend.pipeline.analyze import analyze_task, create_task
    from backend.storage import Store
    from tests.p1.util import copy_fixture, snapshot_tree

    cfg = load_config()
    cfg.data_dir = tmp_path / "data"
    src = tmp_path / "src"
    copy_fixture(src, "contract_zh.docx", "合同/设备采购合同.docx")
    store = Store(cfg.db_path)
    before = snapshot_tree(src)
    task = create_task(store, cfg, src, goal="整理医疗设备采购资料")
    res = analyze_task(store, cfg, task["id"], consent_remote=True)
    assert res.state == "REVIEW_READY"
    files = store.list_files(task["id"])
    assert len(files) == 1
    prof = store.get_profile(files[0]["id"])
    assert prof is not None
    d = prof["profile"]
    assert d["file_id"] == files[0]["id"]
    assert d["identifiers"]["contract_number"] == "HT-2026-001"
    assert d["document_type"] and "合同" in d["document_type"]
    assert prof["model"] == cfg.llm.model
    assert prof["prompt_version"].startswith("P01_profile@")
    assert prof["request_meta"]["evidence_validation"]["invalid_count"] == 0 or d["needs_review"]
    assert snapshot_tree(src) == before
