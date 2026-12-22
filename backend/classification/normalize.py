"""Label normalization for clustering features and taxonomy statistics (T-09).

Only clearly synonymous labels are merged, via a small curated table of exact
matches after Unicode/whitespace/case normalization. Raw values are never
modified in DocumentProfile; every normalized label keeps a raw -> canonical
mapping for audit. Entity names are only normalized for comparison keys and are
never merged automatically.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Mapping

_EDGE_PUNCT = " \t\r\n,，、;；:：.。!！?？'\"“”‘’()（）[]【】{}<>《》-—–_/\\|"

# Exact-match synonym groups (after normalize_label applied to both sides).
SYNONYMS: dict[str, dict[str, str]] = {
    "document_type": {
        "合同": "合同",
        "合同书": "合同",
        "合同文件": "合同",
        "协议书": "合同",
        "协议": "合同",
        "会议记录": "会议纪要",
        "会议纪要文件": "会议纪要",
        "检验报告": "检测报告",
        "测试报告": "检测报告",
        "检测报告单": "检测报告",
        "资质证明": "企业资质",
        "资质证书": "企业资质",
    },
    "domain": {
        "医疗健康": "医疗",
        "healthcare": "医疗",
        "医疗设备": "医疗",
        "医疗器械": "医疗",
        "财务税务": "财务",
        "财税": "财务",
        "法律": "法务",
    },
    "topic": {
        "招标采购": "采购",
        "采购招标": "采购",
        "设备采购": "采购",
        "投标": "招投标",
    },
}


def normalize_label(value: Any) -> str:
    """NFKC + collapse whitespace + trim edge punctuation + casefold."""
    if not isinstance(value, str):
        return ""
    t = unicodedata.normalize("NFKC", value)
    t = re.sub(r"\s+", " ", t).strip()
    t = t.strip(_EDGE_PUNCT)
    return t.casefold()


def canonicalize(raw: Any, *, kind: str = "document_type", synonyms: Mapping[str, Mapping[str, str]] | None = None) -> str:
    norm = normalize_label(raw)
    if not norm:
        return ""
    table = (synonyms if synonyms is not None else SYNONYMS).get(kind, {})
    table_norm = {normalize_label(k): normalize_label(v) for k, v in table.items()}
    return table_norm.get(norm, norm)


@dataclass
class NormalizedLabels:
    document_type: str | None = None
    domain: str | None = None
    topics: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    organizations: list[str] = field(default_factory=list)
    products: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)
    purposes: list[str] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)  # raw -> canonical/normalized

    def to_dict(self) -> dict[str, Any]:
        return {
            "document_type": self.document_type,
            "domain": self.domain,
            "topics": self.topics,
            "keywords": self.keywords,
            "organizations": self.organizations,
            "products": self.products,
            "models": self.models,
            "purposes": self.purposes,
            "aliases": self.aliases,
        }


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for v in values:
        if v and v not in seen:
            seen.add(v)
            out.append(v)
    return out


def normalize_profile_labels(
    profile: Mapping[str, Any],
    *,
    synonyms: Mapping[str, Mapping[str, str]] | None = None,
) -> NormalizedLabels:
    """Build canonical labels from a validated DocumentProfile (never mutates it)."""
    out = NormalizedLabels()
    aliases: dict[str, str] = {}

    raw_dt = profile.get("document_type")
    if isinstance(raw_dt, str) and raw_dt.strip():
        canon = canonicalize(raw_dt, kind="document_type", synonyms=synonyms)
        out.document_type = canon or None
        if canon:
            aliases[raw_dt.strip()] = canon
    raw_domain = profile.get("domain")
    if isinstance(raw_domain, str) and raw_domain.strip():
        canon = canonicalize(raw_domain, kind="domain", synonyms=synonyms)
        out.domain = canon or None
        if canon:
            aliases[raw_domain.strip()] = canon

    for key, attr, kind in (("topics", "topics", "topic"), ("keywords", "keywords", "topic")):
        vals: list[str] = []
        for item in profile.get(key) or []:
            if not isinstance(item, str) or not item.strip():
                continue
            canon = canonicalize(item, kind=kind, synonyms=synonyms)
            if canon:
                vals.append(canon)
                aliases[item.strip()] = canon
        setattr(out, attr, _dedupe(vals))

    purpose = profile.get("business_purpose")
    if isinstance(purpose, str) and purpose.strip():
        out.purposes.append(normalize_label(purpose))
        aliases[purpose.strip()] = out.purposes[0]

    entities = profile.get("entities") or {}
    for key, attr in (("organizations", "organizations"), ("products", "products"), ("models", "models")):
        vals = []
        for item in entities.get(key) or []:
            norm = normalize_label(item)
            if norm:
                vals.append(norm)
                aliases[item.strip()] = norm
        setattr(out, attr, _dedupe(vals))

    out.aliases = aliases
    return out
