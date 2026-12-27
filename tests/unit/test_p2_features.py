"""P2 batch regressions: evidence_summary strictness, P02/P03 caches, backoff jitter, concurrency default."""
from __future__ import annotations

import random
from pathlib import Path

import httpx
from openai import APIConnectionError

from backend.api.service import evidence_summary
from backend.config import LLMConfig
from backend.llm.provider import OpenAICompatibleProvider


def _legacy_profile(evidence: list[dict]) -> dict:
    return {
        "title": "X",
        "document_type": "合同",
        "basis": "CONTENT",
        "content_parsed": True,
        "dates": {"signed_date": "2020-01-01"},
        "identifiers": {"contract_number": "FAKE-1"},
        "entities": {"organizations": ["某公司"]},
        "evidence": evidence,
        "field_sources": {},
    }


def test_evidence_summary_rejects_container_level_evidence_for_leaf_fields() -> None:
    prof = _legacy_profile(
        [
            {"field": "dates", "source": "TEXT_SEGMENT", "quote": "合同", "locator": "p1", "source_ref": "s1"},
            {"field": "identifiers", "source": "TEXT_SEGMENT", "quote": "金额", "locator": "p1", "source_ref": "s1"},
            {"field": "title", "source": "TEXT_SEGMENT", "quote": "X", "locator": "p1", "source_ref": "s1"},
            {"field": "document_type", "source": "TEXT_SEGMENT", "quote": "合同", "locator": "p1", "source_ref": "s1"},
        ]
    )
    summary = evidence_summary({"profile": prof}, None)
    assert summary["status"] == "insufficient"
    assert "dates.signed_date" in summary["missing_fields"]
    assert "identifiers.contract_number" in summary["missing_fields"]
    fields = {f["field"]: f for f in summary["fields"]}
    assert fields["dates.signed_date"]["sufficient"] is False
    assert fields["identifiers.contract_number"]["sufficient"] is False
    # leaf-level evidence still counts
    assert fields["title"]["sufficient"] is True


def test_evidence_summary_leaf_evidence_counts() -> None:
    prof = _legacy_profile(
        [
            {"field": "identifiers.contract_number", "source": "TEXT_SEGMENT", "quote": "HT-1", "locator": "p1", "source_ref": "s1"},
            {"field": "entities.organizations", "source": "TEXT_SEGMENT", "quote": "某公司", "locator": "p1", "source_ref": "s1"},
            {"field": "title", "source": "TEXT_SEGMENT", "quote": "X", "locator": "p1", "source_ref": "s1"},
            {"field": "document_type", "source": "TEXT_SEGMENT", "quote": "合同", "locator": "p1", "source_ref": "s1"},
        ]
    )
    s = evidence_summary({"profile": prof}, None)
    # leaf-level path evidence is accepted
    assert "identifiers.contract_number" not in s["missing_fields"]
    assert "entities.organizations" not in s["missing_fields"]
    # the only genuinely uncovered field remains the date
    assert s["missing_fields"] == ["dates.signed_date"]


def test_llm_default_concurrency_below_rate_limit_threshold() -> None:
    assert LLMConfig().max_concurrency <= 4


def test_provider_backoff_has_jitter() -> None:
    calls: list[float] = []

    class Client:
        def __init__(self) -> None:
            self.chat = self
            self.completions = self

        def create(self, **kw):
            raise APIConnectionError(request=httpx.Request("POST", "http://x"))

    prov = OpenAICompatibleProvider(
        LLMConfig(max_retries=2), api_key="k", client=Client(), sleep=calls.append, rand=lambda: 0.0
    )
    try:
        prov.generate_structured(task="t", system_prompt="s", payload={}, response_schema={"type": "object"}, timeout_s=1)
    except Exception:
        pass
    # With rand()==0.0 the sleep is half the base backoff (0.25, 0.5)
    assert calls == [0.25, 0.5]

    calls.clear()
    class Client2(Client):
        pass
    prov2 = OpenAICompatibleProvider(
        LLMConfig(max_retries=2), api_key="k", client=Client2(), sleep=calls.append, rand=lambda: 1.0
    )
    try:
        prov2.generate_structured(task="t", system_prompt="s", payload={}, response_schema={"type": "object"}, timeout_s=1)
    except Exception:
        pass
    assert calls == [0.5, 1.0]
    rng = random.Random(7)
    prov3 = OpenAICompatibleProvider(
        LLMConfig(max_retries=2), api_key="k", client=Client2(), sleep=calls.append, rand=rng.random
    )
    # range check: jittered delays stay inside [base/2, base]
    calls.clear()
    try:
        prov3.generate_structured(task="t", system_prompt="s", payload={}, response_schema={"type": "object"}, timeout_s=1)
    except Exception:
        pass
    assert 0.25 <= calls[0] <= 0.5 and 0.5 <= calls[1] <= 1.0


def test_review_page_loads_all_pages_and_uses_total(tmp_path: Path) -> None:
    """The review page must not treat page_size=500 as the whole world."""
    src = (Path(__file__).resolve().parents[2] / "frontend/src/pages/ReviewPage.tsx").read_text()
    assert "PAGE_FETCH" in src and "&page=${page}" in src
    assert "allFileCount" in src
    assert "files-truncated" in src
    # the old hard-coded single page call must be gone
    assert "page_size=500&sort=path" not in src


def test_preview_page_has_directory_tree_view(tmp_path: Path) -> None:
    src = (Path(__file__).resolve().parents[2] / "frontend/src/pages/PreviewPage.tsx").read_text()
    assert "plan-tree" in src
    assert "plan-view-tree" in src
    assert "目录树" in src


def test_taxonomy_editor_supports_merge_split_and_parent() -> None:
    src = (Path(__file__).resolve().parents[2] / "frontend/src/components/TaxonomyEditor.tsx").read_text()
    for marker in ("tax-merge-controls", "tax-merge-from", "tax-merge-into", "tax-merge-apply", "tax-parent-", "tax-split-"):
        assert marker in src, marker
    assert "function mergeCategories" in src
    assert "function splitCategory" in src


def test_review_page_loads_all_pages_and_uses_total(tmp_path: Path) -> None:
    """The review page must not treat page_size=500 as the whole world."""
    src = (Path(__file__).resolve().parents[2] / "frontend/src/pages/ReviewPage.tsx").read_text()
    assert "PAGE_FETCH" in src and "&page=${page}" in src
    assert "allFileCount" in src
    assert "files-truncated" in src
    # the old hard-coded single page call must be gone
    assert "page_size=500&sort=path" not in src


def test_preview_page_has_directory_tree_view(tmp_path: Path) -> None:
    src = (Path(__file__).resolve().parents[2] / "frontend/src/pages/PreviewPage.tsx").read_text()
    assert "plan-tree" in src
    assert "plan-view-tree" in src
    assert "目录树" in src


def test_taxonomy_editor_supports_merge_split_and_parent() -> None:
    src = (Path(__file__).resolve().parents[2] / "frontend/src/components/TaxonomyEditor.tsx").read_text()
    for marker in ("tax-merge-controls", "tax-merge-from", "tax-merge-into", "tax-merge-apply", "tax-parent-", "tax-split-"):
        assert marker in src, marker
    assert "function mergeCategories" in src
    assert "function splitCategory" in src
