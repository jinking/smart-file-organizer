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
import functools
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\ufeff"), None)
_WS = re.compile(r"\s+")

META_ONLY_STATUSES = {"METADATA_ONLY", "UNKNOWN", "FAILED"}

# Fields that may carry an evidence item.  Leaf fields only: container names
# ("dates", "identifiers", "entities") are deliberately NOT here.  An evidence
# item attached to a container is indistinguishable from a blanket assertion
# that says nothing about which value it supports, so it cannot make a
# critical fact (e.g. identifiers.contract_number) traceable.
ALLOWED_FIELDS = {
    "file_id", "title", "summary", "document_type", "domain", "business_purpose",
    "topics", "entities.organizations", "entities.persons", "entities.projects",
    "entities.products", "entities.models", "dates.issue_date", "dates.signed_date",
    "dates.expiry_date", "identifiers.document_number",
    "identifiers.contract_number", "version", "keywords", "basis", "evidence",
    "needs_review", "review_reasons",
    # V1.1 semantic separation fields
    "file_format", "business_category", "content_parsed", "field_sources", "source_file",
}

# Legacy/structural containers some models still emit as evidence.field.
# Rejected explicitly (CONTAINER_FIELD_NOT_ALLOWED) so existing stored profiles
# and the model output log show a clear reason instead of a generic unknown field.
CONTAINER_EVIDENCE_FIELDS = {"entities", "dates", "identifiers"}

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

# Traceability policy: fields whose value is asserted must carry evidence that
# can be located in the payload.  title/document_type/domain are repaired from
# the text (or metadata) when the model omitted the citation; an untraceable
# domain is cleared rather than kept as an unverified claim.
TRACE_POLICY_VERSION = "trace-v1"
TRACE_REPAIR_FIELDS = ("title", "document_type", "domain")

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
    """Whether one validated evidence item can substantiate ``field_path``.

    Deliberately strict: an evidence item covers only the exact field it is
    attached to.  Container evidence (e.g. field="identifiers" or "dates")
    must not cover a leaf fact such as identifiers.contract_number or
    dates.issue_date — that would let an arbitrary quote validate any value
    in the container.  Alias normalization happens before this check, so a
    model using a leaf alias (e.g. "contract_number") is unaffected.
    """
    return ev_field == field_path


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
        source = str(ev.get("source") or "")
        source_ref = str(ev.get("source_ref", ""))
        quote = str(ev.get("quote", ""))
        locator = str(ev.get("locator", ""))
        reason: str | None = None
        actual_source = source
        if field_name in CONTAINER_EVIDENCE_FIELDS:
            reason = "CONTAINER_FIELD_NOT_ALLOWED"
        elif field_name not in ALLOWED_FIELDS:
            reason = "UNKNOWN_FIELD"
        elif source in ("TEXT_SEGMENT", "OCR"):
            if meta_only or not seg_map:
                reason = "TEXT_EVIDENCE_NOT_ALLOWED"
            elif source_ref not in seg_map:
                reason = "UNKNOWN_SEGMENT"
            else:
                seg = seg_map[source_ref]
                qn = normalize(quote)
                method = str(seg.get("source_method") or "").lower()
                is_ocr_seg = "ocr" in method or "paddle" in method or "image" in method
                if not qn or qn not in normalize(seg.get("text", "")):
                    reason = "QUOTE_NOT_FOUND"
                elif normalize(locator) != normalize(seg.get("locator", "")):
                    reason = "LOCATOR_MISMATCH"
                elif source == "OCR" and not is_ocr_seg:
                    reason = "OCR_SOURCE_MISMATCH"
                else:
                    actual_source = "OCR" if is_ocr_seg else "TEXT_SEGMENT"
        elif source in ("METADATA", "FILENAME_INFERENCE"):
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
                    # A reference to original_name is filename inference, not generic metadata.
                    if meta_ref == "original_name":
                        actual_source = "FILENAME_INFERENCE"
                    else:
                        actual_source = "METADATA"
        elif source == "USER_CONFIRMATION":
            # user confirmation is server-recorded only; model output cannot claim it.
            reason = "USER_CONFIRMATION_NOT_ALLOWED"
        else:
            reason = "UNKNOWN_SOURCE"

        if reason:
            result.invalid.append({"field": field_name, "source": source, "reason": reason})
            reasons.append(f"EVIDENCE_INVALID:{field_name}:{reason}")
        else:
            valid_evidence.append(
                {
                    "field": field_name,
                    "source": actual_source,
                    "source_ref": source_ref,
                    "quote": quote,
                    "locator": locator,
                    "file_id": file_id,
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

def _nospace(text: str) -> str:
    return _WS.sub("", str(text or ""))


@functools.lru_cache(maxsize=64)
def _segment_nospace_index(text: str) -> tuple[str, tuple[int, ...]]:
    """Whitespace-stripped view of a segment + original-char index (cached).

    Building this mapping inside find_quote for every call was the dominant
    cost when one profile enriches many entity values against the same long
    segments (each call re-walked the whole segment text).  The mapping is a
    pure function of the text, so a small bounded LRU is safe.
    """
    chars: list[str] = []
    idx: list[int] = []
    for i, ch in enumerate(text):
        if not ch.isspace():
            chars.append(ch)
            idx.append(i)
    return "".join(chars), tuple(idx)


def find_quote(value: str, segments: list[dict[str, Any]], *, min_len: int = 4) -> dict[str, Any] | None:
    """Locate the longest substring of ``value`` inside the given segments.

    Returns a TEXT_SEGMENT evidence dict whose quote is an exact substring of
    the segment (original spacing kept), or None when no substring of at least
    ``min_len`` non-space characters can be found.

    Semantics preserved: the longest whitespace-insensitive common substring,
    leftmost window in ``value`` first, first segment that contains it.  The
    whitespace-free segment view is cached per segment text, and a verbatim
    hit of the whole value (necessarily the longest possible match) short-
    circuits the length search.
    """
    target = _nospace(value)
    if len(target) < min_len:
        return None
    for seg in segments or []:
        text = str(seg.get("text") or "")
        ns, idx = _segment_nospace_index(text)
        if not ns:
            continue
        pos = -1
        size = 0
        if target in ns:
            pos, size = ns.find(target), len(target)
        else:
            max_len = min(len(target), len(ns))
            for cand in range(max_len, min_len - 1, -1):
                for start in range(0, len(target) - cand + 1):
                    p = ns.find(target[start : start + cand])
                    if p >= 0:
                        pos, size = p, cand
                        break
                if pos >= 0:
                    break
        if pos >= 0:
            quote = text[idx[pos] : idx[pos + size - 1] + 1]
            return {
                "source": "TEXT_SEGMENT",
                "source_ref": seg["segment_id"],
                "quote": quote[:240],
                "locator": seg.get("locator", ""),
            }
    return None


def _meta_evidence(field: str, ref: str, metadata: dict[str, Any]) -> dict[str, Any] | None:
    if ref not in metadata or metadata.get(ref) in (None, ""):
        return None
    return {
        "field": field,
        "source": "METADATA",
        "source_ref": ref,
        "quote": str(metadata[ref])[:240],
        "locator": ref,
    }


def enforce_key_field_traceability(
    profile: dict[str, Any],
    *,
    segments: list[dict[str, Any]],
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """Ensure title/document_type/domain carry locatable evidence.

    Mutates ``profile`` in place and returns a summary:
    ``{"added": [...], "cleared": [...]}``.  The model's own citations were
    already validated; this only repairs missing ones using the payload text
    (exact substring) or real metadata fields, and clears what cannot be tied
    to the payload (domain).
    """
    data = profile
    evidence = list(data.get("evidence") or [])
    added: list[dict[str, Any]] = []
    cleared: list[str] = []
    for field in TRACE_REPAIR_FIELDS:
        value = data.get(field)
        if value in (None, "", [], {}):
            continue
        if any(isinstance(ev, dict) and _covered(field, str(ev.get("field") or "")) for ev in evidence):
            continue
        ev = find_quote(str(value), segments, min_len=2 if field == "document_type" else 4)
        if ev is not None:
            evidence.append({"field": field, **ev})
            added.append({"field": field, "source": "TEXT_SEGMENT"})
            continue
        if field == "document_type":
            meta_ev = _meta_evidence(field, "detected_type", metadata)
            if meta_ev is not None:
                meta_ev["source"] = "METADATA"
                meta_ev["file_id"] = data.get("file_id")
                evidence.append(meta_ev)
                added.append({"field": field, "source": "METADATA:detected_type"})
                continue
        if field == "title":
            meta_ev = _meta_evidence(field, "original_name", metadata)
            if meta_ev is not None:
                meta_ev["source"] = "FILENAME_INFERENCE"
                meta_ev["file_id"] = data.get("file_id")
                evidence.append(meta_ev)
                added.append({"field": field, "source": "FILENAME_INFERENCE:original_name"})
                continue
        data[field] = None
        cleared.append(field)
    data["evidence"] = evidence
    return {"added": added, "cleared": cleared}
