"""Single-file DocumentProfile generator: sample -> cache -> LLM -> validate."""
from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from backend.classification.deterministic import RULE_VERSION, deterministic_classification, type_to_label
from backend.config import AppConfig
from backend.llm.provider import LLMError, LLMProvider
from backend.profiling.evidence import (
    TRACE_POLICY_VERSION,
    EvidenceValidation,
    enforce_key_field_traceability,
    validate_profile,
)
from backend.profiling.privacy import POLICY_VERSION
from backend.profiling.prompts import load_prompt
from backend.profiling.sampler import SAMPLER_VERSION, PayloadBundle, build_payload
from backend.profiling.semantics import SEMANTIC_POLICY_VERSION, enrich_profile_semantics

PROFILE_TASK = "document_profile"
SCHEMA_PATH = Path(__file__).resolve().parents[2] / "specs" / "document_profile.schema.json"
PROMPT_NAME = "P01_profile"


@lru_cache(maxsize=4)
def load_profile_schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=4)
def schema_version() -> str:
    return hashlib.sha256(SCHEMA_PATH.read_bytes()).hexdigest()[:12]


def augment_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Add length/count bounds so oversized model output fails validation and gets repaired."""
    out = copy.deepcopy(schema)

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            t = node.get("type")
            types = t if isinstance(t, list) else [t] if t else []
            if "string" in types and "enum" not in node and "maxLength" not in node:
                node["maxLength"] = 4000
            if "array" in types and "maxItems" not in node:
                node["maxItems"] = 40
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(out)
    return out


def compute_cache_key(
    *,
    file_rec: dict[str, Any],
    extraction: dict[str, Any],
    bundle: PayloadBundle,
    cfg: AppConfig,
    prompt_version: str,
    schema_ver: str,
) -> str:
    body = {
        "content_sha256": file_rec.get("sha256"),
        "detected_type": file_rec.get("detected_type"),
        "detected_mime": file_rec.get("detected_mime"),
        "extraction_method": extraction.get("extraction_method"),
        "extraction_status": extraction.get("extraction_status"),
        "extractor_version": extraction.get("extractor_version"),
        "payload_digest": bundle.digest,
        "sampling_strategy": bundle.sampling.get("strategy"),
        "sampler_version": SAMPLER_VERSION,
        "prompt_version": prompt_version,
        "schema_version": schema_ver,
        "model": cfg.llm.model,
        "base_url": cfg.llm.base_url,
        "temperature": 0,
        "reasoning_effort": getattr(cfg.llm, "reasoning_effort", ""),
        "max_output_tokens": cfg.llm.max_output_tokens,
        "input_token_budget": cfg.llm.input_token_budget,
        "privacy_policy_version": POLICY_VERSION,
        "deterministic_rule_version": RULE_VERSION,
        "trace_policy_version": TRACE_POLICY_VERSION,
        "semantic_policy_version": SEMANTIC_POLICY_VERSION,
    }
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass
class ProfileOutcome:
    profile: dict[str, Any]
    raw_response: str
    model: str
    cache_key: str
    cache_hit: bool
    prompt_version: str
    schema_version: str
    sampling: dict[str, Any] = field(default_factory=dict)
    evidence_validation: dict[str, Any] = field(default_factory=dict)
    usage: dict[str, Any] = field(default_factory=dict)
    latency_s: float = 0.0
    attempts: int = 0
    repaired: bool = False
    request_meta: dict[str, Any] = field(default_factory=dict)


def profile_file(
    *,
    store: Any,
    cfg: AppConfig,
    task_id: str,
    file_rec: dict[str, Any],
    extraction: dict[str, Any],
    provider: LLMProvider,
    user_goal: str = "",
) -> ProfileOutcome:
    prompt = load_prompt(PROMPT_NAME)
    schema_ver = schema_version()
    bundle = build_payload(
        file_rec,
        extraction,
        goal=user_goal,
        budget_tokens=cfg.llm.input_token_budget,
        apply_privacy=True,
    )
    cache_key = compute_cache_key(
        file_rec=file_rec,
        extraction=extraction,
        bundle=bundle,
        cfg=cfg,
        prompt_version=prompt.version,
        schema_ver=schema_ver,
    )

    cached = store.get_cache(cache_key)
    if cached is not None:
        # Cache key excludes file_id; each file keeps its own server-owned id.
        cached_profile = dict(cached["profile"])
        cached_profile["file_id"] = file_rec["id"]
        meta = {
            "task": PROFILE_TASK,
            "cache_hit": True,
            "cache_key": cache_key,
            "prompt_version": cached["prompt_version"] or prompt.version,
            "schema_version": cached["schema_version"] or schema_ver,
            "sampler_version": SAMPLER_VERSION,
            "privacy_policy_version": POLICY_VERSION,
            "payload_digest": bundle.digest,
            "sampling": bundle.sampling,
            "model": cached["model"] or cfg.llm.model,
        }
        store.log_llm_call(
            task_id=task_id,
            file_id=file_rec["id"],
            kind=PROFILE_TASK,
            model=cached["model"] or cfg.llm.model,
            prompt_version=cached["prompt_version"] or prompt.version,
            cache_key=cache_key,
            cached=True,
        )
        return ProfileOutcome(
            profile=cached_profile,
            raw_response=cached["raw_response"],
            model=cached["model"] or cfg.llm.model,
            cache_key=cache_key,
            cache_hit=True,
            prompt_version=cached["prompt_version"] or prompt.version,
            schema_version=cached["schema_version"] or schema_ver,
            sampling=bundle.sampling,
            evidence_validation={"cache_hit": True},
            request_meta=meta,
        )

    schema = augment_schema(load_profile_schema())
    try:
        resp = provider.generate_structured(
            task=PROFILE_TASK,
            system_prompt=prompt.text,
            payload=bundle.payload,
            response_schema=schema,
            timeout_s=cfg.llm.timeout_s,
        )
    except LLMError as exc:
        store.log_llm_call(
            task_id=task_id,
            file_id=file_rec["id"],
            kind=PROFILE_TASK,
            model=cfg.llm.model,
            prompt_version=prompt.version,
            cache_key=cache_key,
            error=f"{exc.code}:{str(exc)[:200]}",
        )
        raise

    validated, ev = validate_profile(
        resp.data,
        file_id=file_rec["id"],
        segments=bundle.payload["segments"],
        metadata=bundle.payload["metadata"],
        extraction_status=extraction["extraction_status"],
    )
    # Deterministic document-type layer: container/media/code formats and
    # explicit content cues override the model's free-form type name with the
    # canonical vocabulary (model temperature is not controllable server-side).
    extraction_text = "\n".join(str(s.get("text") or "") for s in (extraction.get("segments") or []))
    det = deterministic_classification(
        original_name=str(file_rec.get("original_name") or ""),
        detected_type=file_rec.get("detected_type"),
        text=extraction_text,
    )
    deterministic_meta: dict[str, Any] | None = None
    if det is not None:
        model_dt = validated.get("document_type")
        same_label = type_to_label(model_dt) == det.label
        keep_model = bool(model_dt) and same_label and not det.rule.startswith("format:")
        deterministic_meta = {
            "rule": det.rule,
            "reason": det.reason,
            "document_type": det.document_type,
            "label": det.label,
            "model_document_type": model_dt,
            "applied": not keep_model,
        }
        if not keep_model:
            validated["document_type"] = det.document_type
    trace = enforce_key_field_traceability(
        validated,
        segments=bundle.payload["segments"],
        metadata=bundle.payload["metadata"],
    )
    semantic = enrich_profile_semantics(
        validated,
        file_rec=file_rec,
        extraction=extraction,
        segments=bundle.payload["segments"],
        metadata=bundle.payload["metadata"],
        deterministic_meta=deterministic_meta,
    )
    usage = resp.usage or {}
    meta = {
        "task": PROFILE_TASK,
        "cache_hit": False,
        "cache_key": cache_key,
        "prompt_version": prompt.version,
        "schema_version": schema_ver,
        "sampler_version": SAMPLER_VERSION,
        "privacy_policy_version": POLICY_VERSION,
        "payload_digest": bundle.digest,
        "sampling": bundle.sampling,
        "evidence_validation": ev.to_dict(),
        "deterministic_type": deterministic_meta,
        "traceability": trace,
        "semantics": semantic,
        "usage": usage,
        "latency_s": resp.latency_s,
        "attempts": resp.attempts,
        "repaired": resp.repaired,
        "model": resp.model,
    }
    outcome = ProfileOutcome(
        profile=validated,
        raw_response=resp.raw_text,
        model=resp.model,
        cache_key=cache_key,
        cache_hit=False,
        prompt_version=prompt.version,
        schema_version=schema_ver,
        sampling=bundle.sampling,
        evidence_validation=ev.to_dict(),
        usage=usage,
        latency_s=resp.latency_s,
        attempts=resp.attempts,
        repaired=resp.repaired,
        request_meta=meta,
    )
    store.put_cache(
        cache_key,
        validated,
        raw_response=resp.raw_text,
        model=resp.model,
        prompt_version=prompt.version,
        schema_version=schema_ver,
    )
    store.log_llm_call(
        task_id=task_id,
        file_id=file_rec["id"],
        kind=PROFILE_TASK,
        model=resp.model,
        prompt_version=prompt.version,
        cache_key=cache_key,
        cached=False,
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        total_tokens=usage.get("total_tokens"),
        latency_s=resp.latency_s,
        attempts=resp.attempts,
        repaired=resp.repaired,
    )
    return outcome
