"""Structured classification features from DocumentProfile (T-09 baseline).

No embeddings are needed for the baseline: labels are normalized, then turned
into sparse weighted token bags with per-field weights. Metadata-only profiles
receive a weaker multiplier than content-backed profiles.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

from backend.classification.normalize import NormalizedLabels, normalize_label, normalize_profile_labels

_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_ASCII_WORD = re.compile(r"[a-z0-9][a-z0-9_\-]{1,}")

BASIS_FACTOR = {"CONTENT": 1.0, "MIXED": 0.85, "METADATA": 0.45}

FIELD_WEIGHTS = {
    "document_type": 3.0,
    "domain": 2.0,
    "topics": 2.0,
    "keywords": 1.5,
    "organizations": 2.0,
    "products": 1.5,
    "models": 1.5,
    "business_purpose": 1.0,
    "title": 1.0,
    "summary": 0.6,
}


def tokenize(text: str) -> list[str]:
    """ASCII words + CJK character bigrams (single char when a run has length 1)."""
    if not text:
        return []
    t = normalize_label(text)
    tokens: list[str] = []
    tokens.extend(_ASCII_WORD.findall(t))
    for run in _CJK_RUN.findall(t):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i : i + 2] for i in range(len(run) - 1))
    return tokens


def _add(feat: dict[str, float], prefix: str, text: str | None, weight: float) -> None:
    if not text:
        return
    for tok in tokenize(text):
        key = f"{prefix}:{tok}"
        feat[key] = feat.get(key, 0.0) + weight


def build_features(
    file_rec: Mapping[str, Any],
    profile: Mapping[str, Any] | None,
    *,
    normalized: NormalizedLabels | None = None,
) -> dict[str, float]:
    """Sparse weighted feature bag for one file. Empty dict = unclustered."""
    feat: dict[str, float] = {}
    if profile:
        n = normalized or normalize_profile_labels(profile)
        factor = BASIS_FACTOR.get(str(profile.get("basis") or "CONTENT"), 0.6)
        _add(feat, "dt", n.document_type, FIELD_WEIGHTS["document_type"] * factor)
        _add(feat, "dm", n.domain, FIELD_WEIGHTS["domain"] * factor)
        for v in n.topics:
            _add(feat, "tp", v, FIELD_WEIGHTS["topics"] * factor)
        for v in n.keywords:
            _add(feat, "kw", v, FIELD_WEIGHTS["keywords"] * factor)
        for v in n.organizations:
            _add(feat, "org", v, FIELD_WEIGHTS["organizations"] * factor)
        for v in n.products:
            _add(feat, "pd", v, FIELD_WEIGHTS["products"] * factor)
        for v in n.models:
            _add(feat, "md", v, FIELD_WEIGHTS["models"] * factor)
        for v in n.purposes:
            _add(feat, "bp", v, FIELD_WEIGHTS["business_purpose"] * factor)
        _add(feat, "ti", profile.get("title"), FIELD_WEIGHTS["title"] * factor)
        _add(feat, "sm", profile.get("summary"), FIELD_WEIGHTS["summary"] * factor)
    # Filename stem is a weak metadata hint, available even for metadata-only files.
    name = str(file_rec.get("original_name") or "")
    stem = name.rsplit(".", 1)[0] if "." in name else name
    _add(feat, "fn", stem, 0.25)
    return feat


def profile_embedding_text(profile: Mapping[str, Any] | None, file_rec: Mapping[str, Any] | None = None) -> str:
    """Plain redacted text representation used by embedding variants."""
    parts: list[str] = []
    if profile:
        for key in ("document_type", "title", "domain", "business_purpose"):
            v = profile.get(key)
            if isinstance(v, str) and v.strip():
                parts.append(v.strip())
        for key in ("topics", "keywords"):
            for v in profile.get(key) or []:
                if isinstance(v, str) and v.strip():
                    parts.append(v.strip())
        ents = profile.get("entities") or {}
        for key in ("organizations", "products", "models"):
            for v in ents.get(key) or []:
                if isinstance(v, str) and v.strip():
                    parts.append(v.strip())
        s = profile.get("summary")
        if isinstance(s, str) and s.strip():
            parts.append(s.strip())
    if file_rec and file_rec.get("original_name"):
        parts.append(str(file_rec["original_name"]))
    return " ".join(parts)
