"""One-shot structured-output smoke check against the configured LLM."""
from __future__ import annotations

from typing import Any

from backend.config import AppConfig
from backend.llm.provider import LLMError, build_llm_provider

SMOKE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "contract_no": {"type": "string"},
    },
    "required": ["title", "contract_no"],
    "additionalProperties": False,
}

SMOKE_SYSTEM_PROMPT = (
    "你是文档信息抽取器。从 payload.text 中提取文档标题与合同编号；"
    "找不到的字段用空字符串，不要编造。"
)


def run_llm_check(cfg: AppConfig) -> dict[str, Any]:
    provider = build_llm_provider(cfg)
    info: dict[str, Any] = {
        "provider": cfg.llm.provider,
        "model": cfg.llm.model,
        "base_url": cfg.llm.base_url,
        "api_key_present": provider.available,
    }
    if not provider.available:
        info.update({"ok": False, "error": f"API key not configured ({cfg.llm.api_key_env})", "code": "missing_api_key"})
        return info
    try:
        resp = provider.generate_structured(
            task="llm_connectivity_smoke",
            system_prompt=SMOKE_SYSTEM_PROMPT,
            payload={
                "filename": "设备采购合同.pdf",
                "text": "设备采购合同\n合同编号：HT-2026-001\n甲方：北京星河科技有限公司",
            },
            response_schema=SMOKE_SCHEMA,
            timeout_s=min(cfg.llm.timeout_s, 60.0),
        )
    except LLMError as exc:
        info.update({"ok": False, "error": str(exc), "code": exc.code})
        return info
    info.update(
        {
            "ok": True,
            "model": resp.model,
            "latency_s": resp.latency_s,
            "attempts": resp.attempts,
            "repaired": resp.repaired,
            "data": resp.data,
            "usage": resp.usage,
        }
    )
    return info
