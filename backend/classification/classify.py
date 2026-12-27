"""Per-file classification under a confirmed Taxonomy (P2, T-11).

Two-stage:
1. Structured rule baseline (normalized labels + category name/definition/rules
   cosine overlap) proposes a category when the signal is clear and unambiguous.
2. Hard cases (weak/ambiguous rules, metadata-only, conflicts, low evidence) are
   reviewed by the P03 model. Model output is only a suggestion: schema,
   category existence, evidence refs and server-side review flags are validated
   locally. Users confirm ordinary items in batch; NEEDS_REVIEW items require an
   explicit choice or skip.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import jsonschema

from backend.classification.clustering import cosine_distance
from backend.classification.deterministic import (
    RULE_VERSION as DET_RULE_VERSION,
    deterministic_classification,
    resolve_category_id,
)
from backend.classification.errors import ClassificationError
from backend.classification.features import tokenize
from backend.classification.normalize import NormalizedLabels, normalize_profile_labels
from backend.classification.relations import refresh_task_relations
from backend.config import AppConfig
from backend.domain.models import new_id
from backend.llm.provider import LLMError, LLMProvider, build_llm_provider
from backend.naming.naming import compute_task_names
from backend.naming.policy import ensure_naming_policy
from backend.profiling.privacy import redact_text
from backend.profiling.prompts import load_prompt

ROOT = Path(__file__).resolve().parents[2]
DECISION_SCHEMA_PATH = ROOT / "specs" / "classification_decision.schema.json"
CLASSIFY_TASK = "classify_file"
CLASSIFY_PROMPT = "P03_classify"
REMOTE_LLM_SCOPE = "remote_llm"

REVIEW_STATES = ("PROPOSED", "NEEDS_REVIEW", "USER_CONFIRMED", "SKIPPED")


@lru_cache(maxsize=4)
def load_decision_schema() -> dict[str, Any]:
    return json.loads(DECISION_SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=4)
def decision_schema_version() -> str:
    return hashlib.sha256(DECISION_SCHEMA_PATH.read_bytes()).hexdigest()[:12]


def augment_decision_schema(schema: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(schema)

    def visit(node: Any) -> None:
        if isinstance(node, dict):
            t = node.get("type")
            types = t if isinstance(t, list) else [t] if t else []
            if "string" in types and "enum" not in node and "maxLength" not in node:
                node["maxLength"] = 2000
            if "array" in types and "maxItems" not in node:
                node["maxItems"] = 20
            for value in node.values():
                visit(value)
        elif isinstance(node, list):
            for item in node:
                visit(item)

    visit(out)
    return out


@dataclass
class CategoryProfile:
    category_id: str
    name: str
    definition: str
    include_rules: list[str]
    exclude_rules: list[str]
    inc_tokens: dict[str, float]
    exc_tokens: dict[str, float]
    is_leaf: bool = True

    def exclude_overlap(self, doctype_tokens: dict[str, float]) -> list[str]:
        """Exclude-rule tokens that contradict the profile's declared document type.

        Exclude rules describe which document types a category is NOT. LLM-written
        rules naturally restate the category's own vocabulary ("不属于采购合同"), so
        tokens also present in the include/name tokens are ignored. Only the
        profile's document_type is compared: a meeting about procurement, or a
        contract that mentions a meeting, is not a type conflict; a maintenance
        contract offered to a procurement-contract category is.
        """
        hits: list[str] = []
        for tok in self.exc_tokens:
            if tok in self.inc_tokens:
                continue
            if tok in doctype_tokens:
                hits.append(tok)
        return sorted(hits)

    def to_model_dict(self) -> dict[str, Any]:
        return {
            "category_id": self.category_id,
            "name": self.name[:60],
            "definition": self.definition[:300],
            "include_rules": [str(r)[:120] for r in self.include_rules][:6],
            "exclude_rules": [str(r)[:120] for r in self.exclude_rules][:6],
        }


def _add_tokens(tokens: dict[str, float], text: Any, weight: float) -> None:
    if not isinstance(text, str):
        return
    for tok in tokenize(text):
        tokens[tok] = tokens.get(tok, 0.0) + weight


def build_category_profiles(taxonomy: dict[str, Any]) -> list[CategoryProfile]:
    out: list[CategoryProfile] = []
    categories = list(taxonomy.get("categories", []))
    ids = {c.get("category_id") for c in categories if isinstance(c, dict)}
    parent_ids = {
        c.get("parent_id") for c in categories if isinstance(c, dict) and c.get("parent_id") in ids
    }
    for c in categories:
        inc: dict[str, float] = {}
        exc: dict[str, float] = {}
        _add_tokens(inc, str(c.get("name", "")), 3.0)
        _add_tokens(inc, str(c.get("definition", "")), 1.0)
        for rule in c.get("include_rules") or []:
            _add_tokens(inc, rule, 1.5)
        for rule in c.get("exclude_rules") or []:
            _add_tokens(exc, rule, 1.5)
        out.append(
            CategoryProfile(
                category_id=c["category_id"],
                name=str(c.get("name", "")),
                definition=str(c.get("definition", "")),
                include_rules=list(c.get("include_rules") or []),
                exclude_rules=list(c.get("exclude_rules") or []),
                inc_tokens=inc,
                exc_tokens=exc,
                is_leaf=c.get("category_id") not in parent_ids,
            )
        )
    return out


def profile_label_tokens(
    profile: dict[str, Any],
    normalized: NormalizedLabels | None = None,
) -> dict[str, float]:
    """Weighted label tokens (no field prefix) used for rule similarity."""
    n = normalized or normalize_profile_labels(profile)
    factor = {"CONTENT": 1.0, "MIXED": 0.85, "METADATA": 0.45}.get(str(profile.get("basis") or "CONTENT"), 0.6)
    tokens: dict[str, float] = {}
    _add_tokens(tokens, n.document_type or "", 4.0 * factor)
    _add_tokens(tokens, n.domain or "", 2.0 * factor)
    for t in n.topics:
        _add_tokens(tokens, t, 2.0 * factor)
    for t in n.keywords:
        _add_tokens(tokens, t, 1.5 * factor)
    for t in n.organizations:
        _add_tokens(tokens, t, 2.0 * factor)
    for t in n.products:
        _add_tokens(tokens, t, 1.5 * factor)
    for t in n.models:
        _add_tokens(tokens, t, 1.5 * factor)
    for t in n.purposes:
        _add_tokens(tokens, t, 1.0 * factor)
    _add_tokens(tokens, profile.get("title"), 1.0 * factor)
    _add_tokens(tokens, profile.get("summary"), 0.5 * factor)
    return tokens


def semantic_label_tokens(
    profile: dict[str, Any],
    normalized: NormalizedLabels | None = None,
) -> dict[str, float]:
    """Tokens of the declared document_type, used for exclude-rule conflicts."""
    n = normalized or normalize_profile_labels(profile)
    tokens: dict[str, float] = {}
    _add_tokens(tokens, n.document_type or "", 4.0)
    return tokens


def _cosine_sim(a: dict[str, float], b: dict[str, float]) -> float:
    return 1.0 - cosine_distance(a, b) if a and b else 0.0


def score_categories(
    label_tokens: dict[str, float],
    cat_profiles: list[CategoryProfile],
    semantic_tokens: dict[str, float] | None = None,
) -> list[dict[str, Any]]:
    sem = semantic_tokens if semantic_tokens is not None else label_tokens
    scored: list[dict[str, Any]] = []
    for cp in cat_profiles:
        score = _cosine_sim(label_tokens, cp.inc_tokens)
        matched = sorted(
            (tok for tok in cp.inc_tokens if tok in label_tokens),
            key=lambda t: (-min(cp.inc_tokens[t], label_tokens[t]), t),
        )[:4]
        exc_overlap = cp.exclude_overlap(sem)
        excluded = bool(exc_overlap)
        scored.append(
            {
                "category_id": cp.category_id,
                "name": cp.name,
                "score": round(score, 4),
                "matched": matched,
                "excluded": excluded,
                "exclude_overlap": exc_overlap[:4],
            }
        )
    scored.sort(key=lambda s: (-s["score"], s["category_id"]))
    return scored


def profile_evidence_index(profile: dict[str, Any]) -> tuple[set[str], list[str]]:
    """Allowed evidence_refs (source_ref / field / evidence[i]) and a default list."""
    allowed: set[str] = set()
    defaults: list[str] = []
    for i, ev in enumerate(profile.get("evidence") or []):
        if not isinstance(ev, dict):
            continue
        f = ev.get("field")
        ref = ev.get("source_ref")
        if isinstance(f, str) and f:
            allowed.add(f)
            if f not in defaults:
                defaults.append(f)
        if isinstance(ref, str) and ref:
            allowed.add(ref)
            if ref not in defaults:
                defaults.append(ref)
        idx = f"evidence[{i}]"
        allowed.add(idx)
    return allowed, defaults[:8]


def _norm_ref_text(value: str) -> str:
    t = unicodedata.normalize("NFKC", value).lower()
    return re.sub(r"[\s\"'“”‘’`「」『』《》]+", "", t)


_EVIDENCE_IDX_RE = re.compile(r"evidence\[\s*([^\]]+?)\s*\]", re.IGNORECASE)


def validate_evidence_refs(refs: Any, profile: dict[str, Any] | None) -> tuple[list[str], list[str]]:
    """Verify model evidence references against the profile's real evidence list.

    Accepted verbatim: field name, source_ref, ``evidence[i]``. Real models often
    write descriptive citations such as ``profile.evidence[title] (...): "quote"``
    or ``TEXT_SEGMENT:s1 lines 1-5: 会议纪要``; those are accepted only when they
    resolve to an actual evidence entry (field/index mentioned or a real evidence
    quote contained), and are canonicalised to a short server-side ref. Anything
    that cannot be tied back to profile evidence is dropped and flagged.
    """
    prof = profile or {}
    entries: list[dict[str, Any]] = []
    for i, ev in enumerate(prof.get("evidence") or []):
        if not isinstance(ev, dict):
            continue
        entries.append(
            {
                "i": i,
                "field": ev.get("field") if isinstance(ev.get("field"), str) else None,
                "source_ref": ev.get("source_ref") if isinstance(ev.get("source_ref"), str) else None,
                "quote_norm": _norm_ref_text(ev.get("quote") or "") if isinstance(ev.get("quote"), str) else "",
            }
        )
    allowed, _defaults = profile_evidence_index(prof)
    valid: list[str] = []
    dropped: list[str] = []

    def canonical(entry: dict[str, Any]) -> str:
        return entry["field"] or entry["source_ref"] or f"evidence[{entry['i']}]"

    for r in refs if isinstance(refs, list) else []:
        if not isinstance(r, str) or not r.strip():
            dropped.append(str(r)[:160])
            continue
        if r in allowed:
            if r not in valid:
                valid.append(r)
            continue
        nr = _norm_ref_text(r)
        row = str(r).strip()
        chosen: dict[str, Any] | None = None
        idx_match = _EVIDENCE_IDX_RE.search(row)
        if idx_match:
            key = idx_match.group(1).strip()
            if key.isdigit():
                for e in entries:
                    if e["i"] == int(key):
                        chosen = e
                        break
            else:
                for e in entries:
                    if e["field"] == key:
                        chosen = e
                        break
        if chosen is None:
            best_len = 0
            for e in entries:
                q = e["quote_norm"]
                if len(q) >= 2 and q in nr and len(q) > best_len:
                    chosen, best_len = e, len(q)
        if chosen is not None:
            ref = canonical(chosen)
            if ref not in valid:
                valid.append(ref)
            continue
        dropped.append(row[:160])
    return valid, dropped


def rule_baseline(
    profile: dict[str, Any],
    cat_profiles: list[CategoryProfile],
    cfg: AppConfig,
) -> dict[str, Any]:
    labels = normalize_profile_labels(profile)
    tokens = profile_label_tokens(profile, labels)
    semantic = semantic_label_tokens(profile, labels)
    scored = score_categories(tokens, cat_profiles, semantic_tokens=semantic)
    positive = [s for s in scored if s["score"] > 0]
    # Container categories (nodes with children) organise the tree; only leaf
    # categories are auto-assigned by the rule baseline. Categories whose exclude
    # rules contradict the declared document type are skipped, not fatal.
    leaf_ids = {cp.category_id for cp in cat_profiles if cp.is_leaf}
    leaf_positive = [s for s in positive if s["category_id"] in leaf_ids and not s["excluded"]]
    top1 = leaf_positive[0] if leaf_positive else None
    top2 = leaf_positive[1] if len(leaf_positive) > 1 else None
    margin = (top1["score"] - top2["score"]) if (top1 and top2) else (top1["score"] if top1 else 0.0)
    basis = str(profile.get("basis") or "CONTENT")
    eligible = bool(
        top1
        and basis != "METADATA"
        and top1["score"] >= cfg.classification.rule_min_score
        and margin >= cfg.classification.rule_margin
        and not top1["excluded"]
        and profile.get("document_type")
    )
    candidates = [
        {
            "category_id": s["category_id"],
            "reason": f"rule_score={s['score']:.3f}; matched={','.join(s['matched']) or '-'}",
        }
        for s in positive[: cfg.classification.max_candidates]
    ]
    return {
        "labels": labels,
        "label_tokens": tokens,
        "semantic_tokens": semantic,
        "scored": scored,
        "positive": positive,
        "top1": top1,
        "top2": top2,
        "margin": round(margin, 4),
        "rule_eligible": eligible,
        "candidates": candidates,
    }


def _compact_profile(profile: dict[str, Any], *, max_chars: int = 900) -> dict[str, Any]:
    def _r(v: Any, limit: int = max_chars) -> Any:
        if isinstance(v, str):
            red, _ = redact_text(v)
            return red[:limit] + ("…" if len(red) > limit else "")
        return v

    ev_out = []
    for ev in profile.get("evidence") or []:
        if isinstance(ev, dict):
            ev_out.append(
                {
                    "field": ev.get("field"),
                    "source": ev.get("source"),
                    "source_ref": ev.get("source_ref"),
                    "quote": _r(ev.get("quote"), 160),
                    "locator": ev.get("locator"),
                }
            )
    out = {
        "title": _r(profile.get("title"), 200),
        "summary": _r(profile.get("summary")),
        "document_type": _r(profile.get("document_type"), 120),
        "domain": _r(profile.get("domain"), 120),
        "business_purpose": _r(profile.get("business_purpose"), 200),
        "topics": [_r(t, 60) for t in (profile.get("topics") or [])][:10],
        "keywords": [_r(t, 60) for t in (profile.get("keywords") or [])][:12],
        "entities": {
            k: [_r(x, 80) for x in ((profile.get("entities") or {}).get(k) or [])][:6]
            for k in ("organizations", "persons", "projects", "products", "models")
        },
        "dates": profile.get("dates") or {},
        "identifiers": profile.get("identifiers") or {},
        "version": _r(profile.get("version"), 60),
        "basis": profile.get("basis"),
        "needs_review": bool(profile.get("needs_review")),
        "evidence": ev_out[:12],
    }
    return out


def build_classify_payload(
    *,
    file_rec: dict[str, Any],
    profile: dict[str, Any],
    rule: dict[str, Any],
    taxonomy_row: dict[str, Any],
    taxonomy: dict[str, Any],
    cat_profiles: list[CategoryProfile],
) -> dict[str, Any]:
    rel, _ = redact_text(file_rec["relative_path"])
    name, _ = redact_text(file_rec["original_name"])
    return {
        "file_id": file_rec["id"],
        "taxonomy_id": taxonomy_row["id"],
        "taxonomy_version": taxonomy_row["version"],
        "file": {
            "relative_path": rel[:300],
            "original_name": name[:200],
            "detected_type": file_rec.get("detected_type"),
            "detected_mime": file_rec.get("detected_mime"),
        },
        "taxonomy": [cp.to_model_dict() for cp in cat_profiles],
        "profile": _compact_profile(profile),
        "candidates": rule["candidates"],
    }


def _decision_schema_errors(data: Any) -> list[str]:
    if not isinstance(data, dict):
        return ["top-level JSON must be an object"]
    validator = jsonschema.Draft202012Validator(augment_decision_schema(load_decision_schema()))
    errors = sorted(validator.iter_errors(data), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.message}" for e in errors]


def _classify_cache_key(payload: dict[str, Any], *, prompt_version: str, model: str) -> str:
    """Content-addressed key for P03 model decisions.

    Excludes volatile identity fields (file_id / taxonomy_id / version) so the
    same file+profile+taxonomy content reuses a prior decision even after a
    re-classification run; includes scope fields (prompt/schema/model/schema
    version) so policy changes invalidate it.
    """
    stable = copy.deepcopy(payload)
    stable.pop("file_id", None)
    stable.pop("taxonomy_id", None)
    stable.pop("taxonomy_version", None)
    body = {
        "payload": stable,
        "prompt_version": prompt_version,
        "model": model,
        "schema_version": decision_schema_version(),
    }
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "p03:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _call_classify_model(
    *,
    store: Any,
    cfg: AppConfig,
    task_id: str,
    file_rec: dict[str, Any],
    provider: LLMProvider,
    system_prompt: str,
    payload: dict[str, Any],
    prompt_version: str,
    category_ids: set[str],
) -> tuple[dict[str, Any] | None, str | None, str, list[str]]:
    """Returns (validated raw model decision | None, error_code | None, model, corrections)."""
    schema = augment_decision_schema(load_decision_schema())
    corrections: list[str] = []
    cache_key = _classify_cache_key(payload, prompt_version=prompt_version, model=cfg.llm.model)
    cached = store.get_cache(cache_key)
    if cached is not None:
        data = copy.deepcopy(cached["profile"])
        # Re-apply server-owned identity fields against the *current* taxonomy.
        if isinstance(data, dict):
            if data.get("file_id") != file_rec["id"]:
                corrections.append("FILE_ID_OVERRIDDEN")
                data["file_id"] = file_rec["id"]
            if data.get("taxonomy_id") != payload["taxonomy_id"]:
                corrections.append("TAXONOMY_ID_OVERRIDDEN")
                data["taxonomy_id"] = payload["taxonomy_id"]
            if data.get("taxonomy_version") != payload["taxonomy_version"]:
                corrections.append("TAXONOMY_VERSION_OVERRIDDEN")
                data["taxonomy_version"] = payload["taxonomy_version"]
            cid = data.get("category_id")
            if cid is not None and cid not in category_ids:
                # Cached decision referenced a category that no longer exists in
                # the current taxonomy: fall through to a fresh model call.
                cached = None
        if cached is not None:
            store.log_llm_call(
                task_id=task_id,
                file_id=file_rec["id"],
                kind=CLASSIFY_TASK,
                model=cached["model"] or cfg.llm.model,
                prompt_version=cached["prompt_version"] or prompt_version,
                cache_key=cache_key,
                cached=1,
                latency_s=0.0,
                attempts=0,
                repaired=False,
            )
            return data, None, cached["model"] or cfg.llm.model, corrections
    sp = system_prompt
    for attempt in range(2):
        try:
            resp = provider.generate_structured(
                task=CLASSIFY_TASK,
                system_prompt=sp,
                payload=payload,
                response_schema=schema,
                timeout_s=cfg.llm.timeout_s,
            )
        except LLMError as exc:
            store.log_llm_call(
                task_id=task_id,
                file_id=file_rec["id"],
                kind=CLASSIFY_TASK,
                model=cfg.llm.model,
                prompt_version=prompt_version,
                error=f"{exc.code}:{str(exc)[:200]}",
            )
            return None, exc.code, cfg.llm.model, corrections
        usage = resp.usage or {}
        store.log_llm_call(
            task_id=task_id,
            file_id=file_rec["id"],
            kind=CLASSIFY_TASK,
            model=resp.model or cfg.llm.model,
            prompt_version=prompt_version,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            total_tokens=usage.get("total_tokens"),
            latency_s=resp.latency_s,
            attempts=resp.attempts,
            repaired=resp.repaired,
        )
        data = copy.deepcopy(resp.data) if isinstance(resp.data, dict) else resp.data
        errors = _decision_schema_errors(data)
        if not errors and isinstance(data, dict):
            # server owns identity fields
            if data.get("file_id") != file_rec["id"]:
                corrections.append("FILE_ID_OVERRIDDEN")
                data["file_id"] = file_rec["id"]
            if data.get("taxonomy_id") != payload["taxonomy_id"]:
                corrections.append("TAXONOMY_ID_OVERRIDDEN")
                data["taxonomy_id"] = payload["taxonomy_id"]
            if data.get("taxonomy_version") != payload["taxonomy_version"]:
                corrections.append("TAXONOMY_VERSION_OVERRIDDEN")
                data["taxonomy_version"] = payload["taxonomy_version"]
            cid = data.get("category_id")
            if cid is not None and cid not in category_ids:
                errors.append(f"category_id not in taxonomy: {cid}")
        if not errors:
            try:
                store.put_cache(
                    cache_key,
                    data,
                    raw_response=resp.raw_text,
                    model=resp.model or cfg.llm.model,
                    prompt_version=prompt_version,
                    schema_version=decision_schema_version(),
                )
            except Exception:  # pragma: no cover - cache write must never fail a decision
                pass
            return data, None, (resp.model or cfg.llm.model), corrections
        if attempt == 0:
            sp = (
                system_prompt
                + "\n\n上一轮输出未通过服务端校验，必须修正以下问题后重新输出完整 JSON：\n- "
                + "\n- ".join(errors[:8])
            )
        else:
            return None, "invalid_output", (resp.model or cfg.llm.model), corrections + errors
    return None, "invalid_output", cfg.llm.model, corrections  # pragma: no cover


def _dedupe_reasons(reasons: list[str]) -> list[str]:
    out: list[str] = []
    for r in reasons:
        if isinstance(r, str) and r and r not in out:
            out.append(r)
    return out


def apply_server_flags(
    decision: dict[str, Any],
    *,
    profile: dict[str, Any] | None,
    cat_by_id: dict[str, dict[str, Any]],
    label_tokens: dict[str, float],
    cat_profiles_by_id: dict[str, CategoryProfile],
    failed_code: str | None = None,
    strong_rule: bool = False,
) -> dict[str, Any]:
    """Server-side review rules; model cannot clear these flags.

    ``strong_rule`` marks a deterministic format/cue outcome (e.g. .zip →
    压缩包, .epub → 电子书, image → 图片素材): the container/media format is
    itself the evidence, so metadata-only inference is not a review reason.
    """
    reasons = list(decision.get("review_reasons") or [])
    cid = decision.get("category_id")
    if cid is not None and cid not in cat_by_id:
        cid = None
        decision["category_id"] = None
        reasons.append("CATEGORY_NOT_IN_TAXONOMY")
    if profile is not None and not strong_rule:
        basis = str(profile.get("basis") or "")
        if basis == "METADATA":
            reasons.append("METADATA_ONLY_INFERENCE")
        if not profile.get("document_type") and not (profile.get("topics") or []):
            reasons.append("LOW_EVIDENCE")
    if cid is None:
        reasons.append("NO_RELIABLE_CATEGORY")
    else:
        cp = cat_profiles_by_id.get(cid)
        if cp is not None:
            overlap = cp.exclude_overlap(label_tokens)
            if overlap:
                reasons.append("CATEGORY_CONFLICT")
        if not (decision.get("evidence_refs") or []):
            reasons.append("MISSING_EVIDENCE_REF")
    if failed_code:
        reasons.append(f"MODEL_FAILED:{failed_code}")
    reasons = _dedupe_reasons(reasons)
    needs = bool(reasons) or bool(decision.get("needs_review"))
    decision["needs_review"] = needs
    decision["review_reasons"] = reasons
    decision["review_state"] = "NEEDS_REVIEW" if needs else "PROPOSED"
    return decision


def compute_name_collisions(
    *,
    store: Any,
    cfg: AppConfig,
    task_id: str,
    taxonomy_row: dict[str, Any],
    files: list[dict[str, Any]],
    policy: dict[str, Any],
) -> dict[str, Any]:
    """Assign NAME_COLLISION flags to non-user decisions and return the name preview."""
    decisions = store.list_decisions(task_id, taxonomy_row["id"])
    profiles = {f["id"]: store.get_profile(f["id"]) for f in files}
    names = compute_task_names(
        files=files,
        profiles=profiles,
        decisions=decisions,
        taxonomy=taxonomy_row["taxonomy"],
        policy=policy,
    )
    collided = {fid for fid, r in names.items() if r.get("collision") or r.get("conflict")}
    changed = 0
    for d in decisions:
        if d["review_state"] in ("USER_CONFIRMED", "SKIPPED"):
            continue
        old_reasons = [r for r in d["review_reasons"] if r != "NAME_COLLISION"]
        if d["file_id"] in collided and d.get("category_id"):
            old_reasons.append("NAME_COLLISION")
            new_needs = True
            new_reasons = _dedupe_reasons(old_reasons)
            new_state = "NEEDS_REVIEW"
        elif d["file_id"] not in collided and "NAME_COLLISION" in d["review_reasons"]:
            new_reasons = _dedupe_reasons(old_reasons)
            new_needs = bool(old_reasons)
            new_state = "NEEDS_REVIEW" if old_reasons else "PROPOSED"
        else:
            continue
        if new_needs == d["needs_review"] and new_state == d["review_state"] and new_reasons == d["review_reasons"]:
            continue
        d["review_reasons"] = new_reasons
        d["needs_review"] = new_needs
        d["review_state"] = new_state
        store.upsert_decision(d)
        changed += 1
    return {"names": names, "collided_file_ids": sorted(collided), "changed": changed}


def decision_counts(decisions: list[dict[str, Any]]) -> dict[str, Any]:
    by_state: dict[str, int] = {}
    by_category: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for d in decisions:
        by_state[d["review_state"]] = by_state.get(d["review_state"], 0) + 1
        by_category[d["category_id"] or "_unassigned"] = by_category.get(d["category_id"] or "_unassigned", 0) + 1
        by_source[d["source"]] = by_source.get(d["source"], 0) + 1
    return {
        "decisions": len(decisions),
        "by_review_state": by_state,
        "by_category": by_category,
        "by_source": by_source,
        "needs_review": by_state.get("NEEDS_REVIEW", 0),
        "proposed": by_state.get("PROPOSED", 0),
        "user_confirmed": by_state.get("USER_CONFIRMED", 0),
        "skipped": by_state.get("SKIPPED", 0),
    }


def _extraction_text(store: Any, file_id: str) -> str:
    """Full extracted text for deterministic content-cue rules (read-only)."""
    ex = store.get_extraction(file_id)
    if not ex:
        return ""
    segments = ex.get("segments")
    if segments is None:
        segments = json.loads(ex.get("segments_json") or "[]")
    return "\n".join(str(s.get("text") or "") for s in segments)


def deterministic_rule_for(
    file_rec: dict[str, Any],
    text: str,
    taxonomy: dict[str, Any],
) -> dict[str, Any] | None:
    """Deterministic format/cue outcome resolved to a confirmed category."""
    det = deterministic_classification(
        original_name=str(file_rec.get("original_name") or ""),
        detected_type=file_rec.get("detected_type"),
        text=text,
    )
    if det is None:
        return None
    cid = resolve_category_id(det.label, taxonomy)
    if cid is None:
        return None
    return {
        "category_id": cid,
        "label": det.label,
        "document_type": det.document_type,
        "rule": det.rule,
        "reason": det.reason,
    }


def classify_task(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    *,
    provider: LLMProvider | None = None,
    use_model: bool = True,
    force: bool = False,
    actor: str = "system",
) -> dict[str, Any]:
    task = store.get_task(task_id)
    if task is None:
        raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {task_id}")
    if task["state"] != "REVIEW_READY":
        raise ClassificationError(
            "ANALYSIS_NOT_COMPLETE",
            f"task state is {task['state']}; analysis must reach REVIEW_READY before classification",
        )
    taxonomy_row = store.confirmed_taxonomy(task_id)
    if taxonomy_row is None:
        raise ClassificationError(
            "TAXONOMY_NOT_CONFIRMED", "confirm the latest taxonomy version before classifying files"
        )
    taxonomy = taxonomy_row["taxonomy"]
    cat_by_id = {c["category_id"]: c for c in taxonomy.get("categories", [])}
    cat_profiles = build_category_profiles(taxonomy)
    cat_profiles_by_id = {cp.category_id: cp for cp in cat_profiles}

    files = store.list_files(task_id)
    policy = ensure_naming_policy(store, cfg, task_id)

    prov: LLMProvider | None = None
    prompt_version = ""
    if use_model:
        if not store.has_consent(task_id, [REMOTE_LLM_SCOPE]):
            raise ClassificationError(
                "REMOTE_CONSENT_REQUIRED", "classification review sends profile data to the remote model; consent is required"
            )
        prov = provider if provider is not None else build_llm_provider(cfg)
        if not getattr(prov, "available", True):
            raise ClassificationError("LLM_API_KEY_MISSING", "LLM API key is not configured")
        prompt = load_prompt(CLASSIFY_PROMPT)
        prompt_version = prompt.version
    else:
        prompt = None

    existing = {d["file_id"]: d for d in store.list_decisions(task_id, taxonomy_row["id"])}
    stats = {"rule": 0, "model": 0, "model_sent": 0, "model_failed": 0, "system": 0, "kept_user": 0}
    model_names: list[str] = []
    changed = 0

    # Pre-compute the remote P03 review calls concurrently (each is ~10-60 s of
    # network latency). The decision loop below stays sequential and writes in
    # file order, so results are identical to the sequential path.
    model_prefetch: dict[str, tuple[dict[str, Any] | None, str | None, str, list[str]]] = {}
    classify_workers = max(1, min(int(getattr(cfg.llm, "max_concurrency", 4) or 1), 16))
    if use_model and prov is not None and prompt is not None and classify_workers > 1:
        pending: list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]] = []
        for f in files:
            prev = existing.get(f["id"])
            if prev and prev["review_state"] in ("USER_CONFIRMED", "SKIPPED") and not force:
                continue
            prof_row = store.get_profile(f["id"])
            if prof_row is None:
                continue
            if deterministic_rule_for(f, _extraction_text(store, f["id"]), taxonomy) is not None:
                continue
            rule_p = rule_baseline(prof_row["profile"], cat_profiles, cfg)
            if rule_p["rule_eligible"]:
                continue
            pending.append((f, prof_row["profile"], rule_p))
        if len(pending) > 1:
            category_ids = set(cat_by_id)

            def _prefetch(item: tuple[dict[str, Any], dict[str, Any], dict[str, Any]]) -> tuple[str, tuple[dict[str, Any] | None, str | None, str, list[str]]]:
                f_rec, prof, rule_p = item
                payload = build_classify_payload(
                    file_rec=f_rec,
                    profile=prof,
                    rule=rule_p,
                    taxonomy_row=taxonomy_row,
                    taxonomy=taxonomy,
                    cat_profiles=cat_profiles,
                )
                res = _call_classify_model(
                    store=store,
                    cfg=cfg,
                    task_id=task_id,
                    file_rec=f_rec,
                    provider=prov,
                    system_prompt=prompt.text,
                    payload=payload,
                    prompt_version=prompt.version,
                    category_ids=category_ids,
                )
                return f_rec["id"], res

            with ThreadPoolExecutor(max_workers=classify_workers, thread_name_prefix="sfo-classify") as pool:
                for fid, res in pool.map(_prefetch, pending):
                    model_prefetch[fid] = res

    for f in files:
        prev = existing.get(f["id"])
        if prev and prev["review_state"] in ("USER_CONFIRMED", "SKIPPED") and not force:
            stats["kept_user"] += 1
            continue
        prof_row = store.get_profile(f["id"])
        base = {
            "id": new_id(),
            "task_id": task_id,
            "taxonomy_id": taxonomy_row["id"],
            "taxonomy_version": taxonomy_row["version"],
            "file_id": f["id"],
            "model": "",
            "prompt_version": "",
        }
        if prof_row is None:
            if f["status"] == "ERROR":
                base.update(
                    {
                        "category_id": None,
                        "candidates": [],
                        "rationale": "解析失败或缺少可用画像，无法自动归类，需人工选择类别或跳过。",
                        "evidence_refs": [],
                        "needs_review": True,
                        "review_reasons": ["PARSE_FAILED"],
                        "review_state": "NEEDS_REVIEW",
                        "source": "SYSTEM",
                        "server_fields": {"error": f.get("error")},
                    }
                )
            else:
                base.update(
                    {
                        "category_id": None,
                        "candidates": [],
                        "rationale": "非普通文件或已排除/跳过，不参与分类。",
                        "evidence_refs": [],
                        "needs_review": False,
                        "review_reasons": [f"NOT_CLASSIFIED:{f.get('skip_reason') or f['kind']}"],
                        "review_state": "SKIPPED",
                        "source": "SYSTEM",
                        "server_fields": {"kind": f["kind"], "skip_reason": f.get("skip_reason")},
                    }
                )
            stats["system"] += 1
            store.upsert_decision(base)
            changed += 1
            continue

        profile = prof_row["profile"]
        det = deterministic_rule_for(f, _extraction_text(store, f["id"]), taxonomy)
        rule = rule_baseline(profile, cat_profiles, cfg)
        allowed_refs, default_refs = profile_evidence_index(profile)
        server_fields: dict[str, Any] = {
            "rule": {
                "eligible": rule["rule_eligible"],
                "scores": [
                    {
                        "category_id": s["category_id"],
                        "score": s["score"],
                        "matched": s["matched"],
                        "excluded": s["excluded"],
                        "exclude_overlap": s["exclude_overlap"],
                    }
                    for s in rule["scored"][:6]
                ],
                "margin": rule["margin"],
            }
        }
        top1 = rule["top1"]
        failed_code: str | None = None

        if det is not None:
            cid = det["category_id"]
            server_fields["deterministic"] = {
                "rule_version": DET_RULE_VERSION,
                "rule": det["rule"],
                "reason": det["reason"],
                "label": det["label"],
                "document_type": det["document_type"],
                "category_id": cid,
            }
            base.update(
                {
                    "category_id": cid,
                    "candidates": [{"category_id": cid, "reason": f"deterministic:{det['rule']}"}],
                    "rationale": (
                        f"确定性规则[{det['rule']}]：{det['reason']}；"
                        f"文档类型「{det['document_type']}」→ 类别「{cat_by_id[cid].get('name')}」。"
                    ),
                    "evidence_refs": default_refs,
                    "needs_review": False,
                    "review_reasons": [],
                    "source": "RULE",
                }
            )
            stats["rule"] += 1
        elif rule["rule_eligible"]:
            cid = top1["category_id"]
            base.update(
                {
                    "category_id": cid,
                    "candidates": rule["candidates"],
                    "rationale": (
                        f"结构化规则基线：类别「{top1['name']}」score={top1['score']:.3f}，"
                        f"与次优差距={rule['margin']:.3f}，命中词={','.join(top1['matched']) or '-'}。"
                    ),
                    "evidence_refs": default_refs,
                    "needs_review": False,
                    "review_reasons": [],
                    "source": "RULE",
                }
            )
            stats["rule"] += 1
        elif use_model and prov is not None and prompt is not None:
            payload = build_classify_payload(
                file_rec=f,
                profile=profile,
                rule=rule,
                taxonomy_row=taxonomy_row,
                taxonomy=taxonomy,
                cat_profiles=cat_profiles,
            )
            stats["model_sent"] += 1
            if f["id"] in model_prefetch:
                data, err, model_name, corrections = model_prefetch[f["id"]]
            else:
                data, err, model_name, corrections = _call_classify_model(
                    store=store,
                    cfg=cfg,
                    task_id=task_id,
                    file_rec=f,
                    provider=prov,
                    system_prompt=prompt.text,
                    payload=payload,
                    prompt_version=prompt.version,
                    category_ids=set(cat_by_id),
                )
            if corrections:
                server_fields["corrections"] = corrections
            model_names.append(model_name)
            if data is None:
                failed_code = err or "unknown"
                stats["model_failed"] += 1
                # Single-file isolation: keep rule suggestion only as a suggestion, force review.
                cid = top1["category_id"] if (top1 and not top1["excluded"]) else None
                base.update(
                    {
                        "category_id": cid,
                        "candidates": rule["candidates"],
                        "rationale": f"模型复核失败（{failed_code}），仅保留规则候选建议，需人工审核。",
                        "evidence_refs": default_refs if cid else [],
                        "needs_review": True,
                        "review_reasons": [],
                        "source": "RULE" if cid else "SYSTEM",
                    }
                )
            else:
                cid = data.get("category_id")
                candidates: list[dict[str, str]] = []
                dropped_candidates: list[str] = []
                for c in data.get("candidates") or []:
                    ccid = c.get("category_id")
                    if ccid in cat_by_id:
                        candidates.append({"category_id": ccid, "reason": str(c.get("reason", ""))[:500]})
                    else:
                        dropped_candidates.append(str(ccid))
                valid_refs, dropped_refs = validate_evidence_refs(data.get("evidence_refs"), profile)
                reasons = [str(r)[:200] for r in (data.get("review_reasons") or []) if isinstance(r, str)]
                if dropped_candidates:
                    reasons.append("INVALID_CANDIDATE_REMOVED")
                    server_fields["dropped_candidates"] = dropped_candidates
                if dropped_refs:
                    server_fields["dropped_evidence_refs"] = dropped_refs
                    reasons.append("INVALID_EVIDENCE_REF")
                base.update(
                    {
                        "category_id": cid,
                        "candidates": candidates,
                        "rationale": str(data.get("rationale", ""))[:1000],
                        "evidence_refs": valid_refs,
                        "needs_review": bool(data.get("needs_review")),
                        "review_reasons": reasons,
                        "source": "MODEL",
                        "model": model_name,
                        "prompt_version": prompt_version,
                    }
                )
                stats["model"] += 1
        else:
            # Offline rule-only mode: never auto-propose ambiguous/low-evidence items.
            if rule["rule_eligible"]:
                cid = top1["category_id"]
                base.update(
                    {
                        "category_id": cid,
                        "candidates": rule["candidates"],
                        "rationale": (
                            f"结构化规则基线（离线无模型复核）：类别「{top1['name']}」score={top1['score']:.3f}。"
                        ),
                        "evidence_refs": default_refs,
                        "needs_review": False,
                        "review_reasons": [],
                        "source": "RULE",
                    }
                )
                stats["rule"] += 1
            elif top1 and not top1["excluded"] and top1["score"] > 0:
                base.update(
                    {
                        "category_id": top1["category_id"],
                        "candidates": rule["candidates"],
                        "rationale": (
                            f"离线模式：规则信号不足（score={top1['score']:.3f}, margin={rule['margin']:.3f}），"
                            "仅作为候选建议，需人工审核或启用模型复核。"
                        ),
                        "evidence_refs": default_refs,
                        "needs_review": True,
                        "review_reasons": ["LOW_CONFIDENCE_RULE_ONLY"],
                        "source": "RULE",
                    }
                )
                stats["rule"] += 1
            else:
                base.update(
                    {
                        "category_id": None,
                        "candidates": [],
                        "rationale": "离线模式：结构化规则未能命中任何类别，需人工审核或启用模型复核。",
                        "evidence_refs": [],
                        "needs_review": True,
                        "review_reasons": [],
                        "source": "SYSTEM",
                    }
                )
                stats["system"] += 1

        base["server_fields"] = server_fields
        apply_server_flags(
            base,
            profile=profile,
            cat_by_id=cat_by_id,
            label_tokens=rule["semantic_tokens"],
            cat_profiles_by_id=cat_profiles_by_id,
            failed_code=failed_code,
            strong_rule=det is not None,
        )
        store.upsert_decision(base)
        changed += 1

    # Name collision flags are part of the review queue (T-11/T-12).
    collisions = compute_name_collisions(
        store=store, cfg=cfg, task_id=task_id, taxonomy_row=taxonomy_row, files=files, policy=policy
    )
    changed += collisions["changed"]
    decisions = store.list_decisions(task_id, taxonomy_row["id"])
    # V1.1: evidence-backed cross-file relations + global classification validation.
    rel_out = refresh_task_relations(store, task_id, persist=True)
    new_revision = int(task["revision"])
    if changed:
        new_revision = store.bump_task_revision(task_id, phase="REVIEW")
    return {
        "task_id": task_id,
        "taxonomy_id": taxonomy_row["id"],
        "taxonomy_version": taxonomy_row["version"],
        "revision": new_revision,
        "counts": decision_counts(decisions),
        "run": stats,
        "model_used": [m for m in model_names if m],
        "llm": store.llm_call_stats(task_id),
        "names": collisions["names"],
        "relations": (rel_out.get("validation") or {}).get("relations") or {"total": len(rel_out["relations"]), "by_type": {}},
        "global_validation": rel_out.get("validation"),
    }


def decisions_with_files(store: Any, task_id: str, taxonomy_id: str | None = None) -> list[dict[str, Any]]:
    """Decisions joined with file info for CLI/API output and previews."""
    taxonomy_row = store.get_taxonomy(taxonomy_id) if taxonomy_id else store.confirmed_taxonomy(task_id)
    if taxonomy_row is None:
        taxonomy_row = store.latest_taxonomy(task_id)
    if taxonomy_row is None:
        return []
    files = {f["id"]: f for f in store.list_files(task_id)}
    out: list[dict[str, Any]] = []
    for d in store.list_decisions(task_id, taxonomy_row["id"]):
        f = files.get(d["file_id"])
        if f is None:
            continue
        out.append(
            {
                "file_id": d["file_id"],
                "relative_path": f["relative_path"],
                "original_name": f["original_name"],
                "file_status": f["status"],
                "kind": f["kind"],
                "category_id": d["category_id"],
                "review_state": d["review_state"],
                "needs_review": d["needs_review"],
                "review_reasons": d["review_reasons"],
                "candidates": d["candidates"],
                "evidence_refs": d["evidence_refs"],
                "rationale": d["rationale"],
                "source": d["source"],
                "taxonomy_id": d["taxonomy_id"],
                "taxonomy_version": d["taxonomy_version"],
                "server_fields": d["server_fields"],
                "model": d["model"],
                "prompt_version": d["prompt_version"],
            }
        )
    out.sort(key=lambda x: x["relative_path"])
    return out
