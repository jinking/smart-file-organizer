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
