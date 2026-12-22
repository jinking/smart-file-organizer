"""Server-side evidence and business validation for DocumentProfile.

Rules (docs/03 §3, specs/prompts.md P01):
- TEXT_SEGMENT evidence must reference a segment actually sent, quote must be
  found in that segment (normalized whitespace), locator must match.
- METADATA evidence must reference a real metadata field and its value.
- METADATA_ONLY / UNKNOWN / FAILED extractions accept metadata evidence only.
- Critical fact fields (dates, identifiers, version, models) without valid
  evidence are removed instead of being kept as unverified facts.
- Invalid evidence is dropped and the profile is flagged needs_review.
"""
from __future__ import annotations

import copy
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"), None)
_WS = re.compile(r"\s+")

META_ONLY_STATUSES = {"METADATA_ONLY", "UNKNOWN", "FAILED"}

ALLOWED_FIELDS = {
    "file_id", "title", "summary", "document_type", "domain", "business_purpose",
    "topics", "entities", "entities.organizations", "entities.persons", "entities.projects",
    "entities.products", "entities.models", "dates", "dates.issue_date", "dates.signed_date",
    "dates.expiry_date", "identifiers", "identifiers.document_number",
    "identifiers.contract_number", "version", "keywords", "basis", "evidence",
    "needs_review", "review_reasons",
}

# Leaf names models commonly use for nested fields; normalized to canonical paths.
FIELD_ALIASES = {
    "issue_date": "dates.issue_date",
    "signed_date": "dates.signed_date",
    "expiry_date": "dates.expiry_date",
    "document_number": "identifiers.document_number",
    "contract_number": "identifiers.contract_number",
    "organizations": "entities.organizations",
    "persons": "entities.persons",
    "projects": "entities.projects",
    "products": "entities.products",
    "models": "entities.models",
}

CRITICAL_FIELDS = [
    "dates.issue_date",
    "dates.signed_date",
    "dates.expiry_date",
    "identifiers.document_number",
    "identifiers.contract_number",
    "version",
    "entities.models",
]


def normalize(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").translate(_ZERO_WIDTH)
    return _WS.sub(" ", t).strip()


@dataclass
class EvidenceValidation:
    valid: list[dict[str, Any]] = field(default_factory=list)
    invalid: list[dict[str, Any]] = field(default_factory=list)
    review_reasons: list[str] = field(default_factory=list)
    removed_fields: list[str] = field(default_factory=list)
    basis: str | None = None
    needs_review: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid_count": len(self.valid),
            "invalid_count": len(self.invalid),
            "invalid": self.invalid,
            "review_reasons": self.review_reasons,
            "removed_fields": self.removed_fields,
            "basis": self.basis,
            "needs_review": self.needs_review,
        }


def _get_path(profile: dict[str, Any], path: str) -> Any:
    cur: Any = profile
    for part in path.split("."):
        if not isinstance(cur, dict):
            return None
        cur = cur.get(part)
    return cur


def _set_path(profile: dict[str, Any], path: str, value: Any) -> None:
    parts = path.split(".")
    cur: Any = profile
    for part in parts[:-1]:
        cur = cur.get(part)
        if not isinstance(cur, dict):
            return
    if isinstance(cur, dict) and parts[-1] in cur:
        cur[parts[-1]] = value


def _covered(field_path: str, ev_field: str) -> bool:
    if ev_field == field_path:
        return True
    if field_path.startswith(ev_field + "."):
        return True
    parent = field_path.rsplit(".", 1)[0] if "." in field_path else None
    return parent is not None and ev_field == parent


def _dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def validate_profile(
    profile: dict[str, Any],
    *,
    file_id: str,
    segments: list[dict[str, Any]],
    metadata: dict[str, Any],
    extraction_status: str,
) -> tuple[dict[str, Any], EvidenceValidation]:
    data = copy.deepcopy(profile)
    result = EvidenceValidation()
    reasons: list[str] = []

    # Server owns file_id.
    if data.get("file_id") != file_id:
        data["file_id"] = file_id
        reasons.append("FILE_ID_MISMATCH")

    seg_map = {s["segment_id"]: s for s in segments}
    meta_only = extraction_status in META_ONLY_STATUSES
    valid_evidence: list[dict[str, Any]] = []

    for ev in data.get("evidence", []) or []:
        raw_field = str(ev.get("field", ""))
        field_name = FIELD_ALIASES.get(raw_field, raw_field)
        source = ev.get("source")
        source_ref = str(ev.get("source_ref", ""))
        quote = str(ev.get("quote", ""))
        locator = str(ev.get("locator", ""))
        reason: str | None = None
        if field_name not in ALLOWED_FIELDS:
            reason = "UNKNOWN_FIELD"
        elif source == "TEXT_SEGMENT":
            if meta_only or not seg_map:
                reason = "TEXT_EVIDENCE_NOT_ALLOWED"
            elif source_ref not in seg_map:
                reason = "UNKNOWN_SEGMENT"
            else:
                seg = seg_map[source_ref]
                qn = normalize(quote)
                if not qn or qn not in normalize(seg.get("text", "")):
                    reason = "QUOTE_NOT_FOUND"
                elif normalize(locator) != normalize(seg.get("locator", "")):
                    reason = "LOCATOR_MISMATCH"
        elif source == "METADATA":
            # accept both "original_name" and "metadata.original_name" references
            meta_ref = source_ref[len("metadata."):] if source_ref.startswith("metadata.") else source_ref
            if meta_ref not in metadata:
                reason = "UNKNOWN_METADATA_FIELD"
            else:
                source_ref = meta_ref
                qn = normalize(quote)
                value_norm = normalize(str(metadata[meta_ref]))
                if not qn or qn not in value_norm:
                    reason = "QUOTE_NOT_FOUND"
                elif normalize(locator) not in (normalize(meta_ref), normalize(f"metadata.{meta_ref}")):
                    reason = "LOCATOR_MISMATCH"
        else:
            reason = "UNKNOWN_SOURCE"

        if reason:
            result.invalid.append({"field": field_name, "source": source, "reason": reason})
            reasons.append(f"EVIDENCE_INVALID:{field_name}:{reason}")
        else:
            valid_evidence.append(
                {
                    "field": field_name,
                    "source": source,
                    "source_ref": source_ref,
                    "quote": quote,
                    "locator": locator,
                }
            )

    data["evidence"] = valid_evidence
    result.valid = valid_evidence

    # Critical fact fields require valid evidence.
    for path in CRITICAL_FIELDS:
        value = _get_path(data, path)
        present = value not in (None, "", [])
        if not present:
            continue
        if not any(_covered(path, ev["field"]) for ev in valid_evidence):
            _set_path(data, path, [] if isinstance(value, list) else None)
            result.removed_fields.append(path)
            reasons.append(f"UNVERIFIED_FIELD_REMOVED:{path}")

    # Basis consistency.
    basis = data.get("basis")
    has_text_ev = any(ev["source"] == "TEXT_SEGMENT" for ev in valid_evidence)
    has_meta_ev = any(ev["source"] == "METADATA" for ev in valid_evidence)
    if meta_only:
        if basis != "METADATA":
            data["basis"] = "METADATA"
            reasons.append("BASIS_ADJUSTED_TO_METADATA")
    else:
        if basis == "CONTENT" and not has_text_ev:
            reasons.append("NO_TEXT_EVIDENCE")
        if basis == "MIXED" and not (has_text_ev and has_meta_ev):
            reasons.append("BASIS_INCONSISTENT")
    result.basis = data.get("basis")

    all_reasons = _dedupe([*list(data.get("review_reasons", []) or []), *reasons])
    data["review_reasons"] = all_reasons
    data["needs_review"] = bool(data.get("needs_review") or all_reasons)
    result.review_reasons = all_reasons
    result.needs_review = bool(data["needs_review"])
    return data, result
