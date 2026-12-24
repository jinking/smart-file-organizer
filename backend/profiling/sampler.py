"""Token-budgeted payload sampler for the single-file profiling prompt.

Budget applies to segment text only (system prompt / schema overhead is
reported separately by the provider usage). Long inputs use deterministic
head / middle / tail sampling; nothing is silently dropped from the record.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Any

from backend.profiling.privacy import POLICY_VERSION, redact_text

SAMPLER_VERSION = "sampler-v1"
_META_FIELDS = ("original_name", "relative_path", "detected_type", "size", "mtime_ns")
_META_ONLY_STATUSES = {"METADATA_ONLY", "UNKNOWN", "FAILED"}


def estimate_tokens(text: str) -> int:
    """Conservative estimate: CJK/full-width chars ~1 token, other chars ~4 per token."""
    if not text:
        return 0
    cjk = 0
    other = 0
    for ch in text:
        if ch.isspace():
            continue
        if ord(ch) >= 0x2E80:
            cjk += 1
        else:
            other += 1
    return cjk + math.ceil(other / 4)


def _canonical(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def payload_digest(payload: dict[str, Any]) -> str:
    """Digest of everything sent except the per-task random file_id."""
    body = {k: v for k, v in payload.items() if k != "file_id"}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


def _prefix_fit(text: str, budget: int) -> str:
    """Longest prefix of text whose estimated tokens <= budget."""
    if budget <= 0 or not text:
        return ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


def _suffix_fit(text: str, budget: int) -> str:
    if budget <= 0 or not text:
        return ""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[len(text) - mid :]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[len(text) - lo :] if lo else ""


def _middle_fit(text: str, budget: int) -> str:
    """A slice from the middle of text fitting budget."""
    if budget <= 0 or not text:
        return ""
    lo, hi = 0, len(text)
    best = ""
    while lo < hi:
        mid = (lo + hi + 1) // 2
        start = max(0, (len(text) - mid) // 2)
        piece = text[start : start + mid]
        if estimate_tokens(piece) <= budget:
            best = piece
            lo = mid
        else:
            hi = mid - 1
    return best


@dataclass
class PayloadBundle:
    payload: dict[str, Any]
    sampling: dict[str, Any] = field(default_factory=dict)
    redactions: int = 0
    digest: str = ""


def build_payload(
    file_rec: dict[str, Any],
    extraction: dict[str, Any],
    *,
    goal: str = "",
    budget_tokens: int = 2500,
    apply_privacy: bool = True,
) -> PayloadBundle:
    redactions = 0

    def clean(value: str) -> str:
        nonlocal redactions
        if not apply_privacy:
            return value
        redacted, hits = redact_text(value)
        redactions += hits
        return redacted

    metadata: dict[str, Any] = {}
    for key in _META_FIELDS:
        val = file_rec.get(key)
        metadata[key] = clean(val) if isinstance(val, str) else val

    extraction_status = extraction.get("extraction_status", "UNKNOWN")
    raw_segments = [] if extraction_status in _META_ONLY_STATUSES else extraction.get("segments", [])
    segments: list[dict[str, Any]] = []
    for seg in raw_segments:
        text = clean(seg.get("text", ""))
        if not text.strip():
            continue
        item = {
            "segment_id": seg["segment_id"],
            "locator": seg["locator"],
            "text": text,
        }
        # Preserve extraction method so validate_profile can distinguish OCR evidence.
        if seg.get("source_method"):
            item["source_method"] = seg["source_method"]
        segments.append(item)

    original_chars = sum(len(s["text"]) for s in segments)
    total_tokens = sum(estimate_tokens(s["text"]) for s in segments)
    budget = max(0, int(budget_tokens))
    omitted_ids: list[str] = []
    truncated = False
    strategy = "full"

    if total_tokens <= budget:
        sampled = segments
    else:
        truncated = True
        strategy = "head_middle_tail"
        if len(segments) == 1:
            text = segments[0]["text"]
            reserve = estimate_tokens("\n[...]\n") * 2
            usable = max(1, budget - reserve)
            head_b = max(1, int(usable * 0.5))
            mid_b = max(0, int(usable * 0.25))
            tail_b = max(0, usable - head_b - mid_b)
            head = _prefix_fit(text, head_b)
            tail = _suffix_fit(text, tail_b)
            mid = _middle_fit(text, mid_b)
            # keep order head -> middle -> tail with explicit omission markers
            parts = [p for p in (head, mid, tail) if p]
            combined = "\n[...]\n".join(parts)
            seg = dict(segments[0])
            seg["text"] = combined
            sampled = [seg]
            omitted_ids = []
        else:
            head_b = int(budget * 0.5)
            tail_b = int(budget * 0.25)
            mid_b = max(0, budget - head_b - tail_b)
            chosen: dict[int, str] = {}

            # head
            remaining = head_b
            for i, seg in enumerate(segments):
                t = estimate_tokens(seg["text"])
                if t <= remaining:
                    chosen[i] = seg["text"]
                    remaining -= t
                else:
                    piece = _prefix_fit(seg["text"], remaining)
                    if piece:
                        chosen[i] = piece
                    break

            # tail
            remaining = tail_b
            for i in range(len(segments) - 1, -1, -1):
                if i in chosen:
                    break
                t = estimate_tokens(segments[i]["text"])
                if t <= remaining:
                    chosen[i] = segments[i]["text"]
                    remaining -= t
                else:
                    piece = _suffix_fit(segments[i]["text"], remaining)
                    if piece:
                        chosen[i] = piece
                    break

            # middle: evenly spaced remaining segments
            middle_idx = [i for i in range(len(segments)) if i not in chosen]
            if middle_idx and mid_b > 0:
                step = max(1, len(middle_idx) // 4)
                candidates = middle_idx[::step]
                remaining = mid_b
                for i in candidates:
                    if remaining <= 0:
                        break
                    t = estimate_tokens(segments[i]["text"])
                    if t <= remaining:
                        chosen[i] = segments[i]["text"]
                        remaining -= t
                    else:
                        piece = _prefix_fit(segments[i]["text"], remaining)
                        if piece:
                            chosen[i] = piece
                        remaining = 0
                        break

            sampled = [
                {"segment_id": segments[i]["segment_id"], "locator": segments[i]["locator"], "text": chosen[i]}
                for i in sorted(chosen)
            ]
            included = set(chosen)
            omitted_ids = [segments[i]["segment_id"] for i in range(len(segments)) if i not in included]

    payload = {
        "file_id": file_rec["id"],
        "metadata": metadata,
        "extraction_status": extraction_status,
        "segments": sampled,
        "user_goal": goal or None,
    }
    sampling = {
        "sampler_version": SAMPLER_VERSION,
        "strategy": strategy,
        "budget_tokens": budget,
        "estimated_tokens": sum(estimate_tokens(s["text"]) for s in sampled),
        "original_tokens_est": total_tokens,
        "original_chars": original_chars,
        "included_chars": sum(len(s["text"]) for s in sampled),
        "truncated": truncated,
        "included_segment_ids": [s["segment_id"] for s in sampled],
        "omitted_segment_ids": omitted_ids,
        "redactions": redactions,
        "privacy_policy_version": POLICY_VERSION,
    }
    return PayloadBundle(payload=payload, sampling=sampling, redactions=redactions, digest=payload_digest(payload))
