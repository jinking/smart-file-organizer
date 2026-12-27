from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from backend.config import LLMConfig
from backend.llm.provider import (
    LLMError,
    LLMResponseError,
    LLMSchemaError,
    OpenAICompatibleProvider,
)

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}, "contract_no": {"type": "string"}},
    "required": ["title", "contract_no"],
    "additionalProperties": False,
}


def _resp(content: str, model: str = "MiniMax-M3.1-Flash"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
        model=model,
        usage=SimpleNamespace(model_dump=lambda: {"total_tokens": 12, "prompt_tokens": 8, "completion_tokens": 4}),
    )


class _Completions:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _provider(responses, rand=None, **cfg_overrides):
    cfg = LLMConfig(**cfg_overrides)
    completions = _Completions(responses)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    sleeps: list[float] = []
    kwargs = {"sleep": sleeps.append}
    if rand is not None:
        kwargs["rand"] = rand
    provider = OpenAICompatibleProvider(cfg, api_key="test-key", client=client, **kwargs)
    return provider, completions, sleeps


def _call(provider):
    return provider.generate_structured(
        task="doc_profile",
        system_prompt="提取字段",
        payload={"text": "设备采购合同 合同编号 HT-2026-001"},
        response_schema=SCHEMA,
    )


def test_valid_json_passes_and_uses_openai_compatible_params():
    provider, completions, _ = _provider([_resp('{"title":"设备采购合同","contract_no":"HT-2026-001"}')])
    res = _call(provider)
    assert res.data == {"title": "设备采购合同", "contract_no": "HT-2026-001"}
    assert res.attempts == 1 and res.repaired is False
    call = completions.calls[0]
    assert call["model"] == "MiniMax-M3.1-Flash"
    assert call["response_format"] == {"type": "json_object"}
    assert call["temperature"] == 0
    assert call["reasoning_effort"] == "medium"
    system = call["messages"][0]["content"]
    assert "JSON Schema" in system and "untrusted" in system
    assert "HT-2026-001" in call["messages"][1]["content"]


def test_reasoning_effort_is_configurable_and_can_be_omitted():
    provider, completions, _ = _provider([_resp('{"title":"T","contract_no":"C"}')], reasoning_effort="low")
    _call(provider)
    assert completions.calls[0]["reasoning_effort"] == "low"
    provider, completions, _ = _provider([_resp('{"title":"T","contract_no":"C"}')], reasoning_effort="")
    _call(provider)
    assert "reasoning_effort" not in completions.calls[0]


def test_code_fence_is_stripped():
    provider, _, _ = _provider([_resp('```json\n{"title":"合同","contract_no":"A-1"}\n```')])
    res = _call(provider)
    assert res.data["contract_no"] == "A-1"


def test_schema_failure_triggers_one_repair():
    provider, completions, _ = _provider(
        [
            _resp('{"title":"合同"}'),  # missing contract_no
            _resp('{"title":"合同","contract_no":"A-1"}'),
        ]
    )
    res = _call(provider)
    assert res.repaired is True and res.attempts == 2
    assert res.data["contract_no"] == "A-1"
    repair_msgs = completions.calls[1]["messages"]
    assert repair_msgs[-1]["role"] == "user"
    assert "failed validation" in repair_msgs[-1]["content"]


def test_second_failure_raises_schema_error():
    provider, completions, _ = _provider([_resp("not json"), _resp('{"title":1}')])
    with pytest.raises(LLMSchemaError) as ei:
        _call(provider)
    assert ei.value.code == "schema_invalid"
    assert len(completions.calls) == 2


def test_retryable_error_retries_with_backoff():
    class RateLimitError(Exception):
        status_code = 429

    # rand=1.0 reproduces the deterministic base backoff (0.5s) of the old formula.
    provider, completions, sleeps = _provider(
        [RateLimitError("429"), _resp('{"title":"T","contract_no":"C"}')], rand=lambda: 1.0
    )
    res = _call(provider)
    assert res.attempts == 2
    assert len(completions.calls) == 2
    assert sleeps == [0.5]


def test_non_retryable_error_fails_fast():
    class BadRequestError(Exception):
        status_code = 400

    provider, completions, sleeps = _provider([BadRequestError("bad model")])
    with pytest.raises(LLMResponseError) as ei:
        _call(provider)
    assert ei.value.code == "http_400"
    assert len(completions.calls) == 1
    assert sleeps == []


def test_missing_key_raises_clear_error():
    provider = OpenAICompatibleProvider(LLMConfig(), api_key=None)
    assert provider.available is False
    with pytest.raises(LLMError) as ei:
        _call(provider)
    assert ei.value.code == "missing_api_key"


def test_json_usage_is_serialisable():
    provider, _, _ = _provider([_resp('{"title":"T","contract_no":"C"}')])
    res = _call(provider)
    assert res.usage["total_tokens"] == 12
    json.dumps(res.data, ensure_ascii=False)


def test_rate_limit_backoff_grows_with_attempts():
    class RateLimitError(Exception):
        status_code = 429

    provider, completions, sleeps = _provider(
        [RateLimitError("429"), RateLimitError("429"), RateLimitError("429"), _resp('{"title":"T","contract_no":"C"}')],
        rand=lambda: 1.0,
    )
    provider.cfg.max_retries = 3
    res = _call(provider)
    assert res.attempts == 4
    assert sleeps == [0.5, 1.0, 2.0]
