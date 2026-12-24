"""V1.1 semantic profile enrichment: format / type / business category separation.

The model proposes structured semantic fields from sampled content.  This
module deterministically separates three concepts that used to be conflated:

- file_format        container format (doc, docx, pdf, png, ...), server-owned;
- document_type      document kind (合同, 招标文件, 检测报告, ...);
- business_category  business ownership bucket (合同管理, 招投标采购, ...).

It also records per-key-field evidence sources (TEXT_SEGMENT = body text,
OCR, FILENAME_INFERENCE, METADATA, USER_CONFIRMATION), attaches the server
file_id to every evidence item, and guarantees that METADATA_ONLY files are
never presented as parsed content.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

from backend.naming.naming import split_name

SEMANTIC_POLICY_VERSION = "semantic-v1"

META_ONLY_STATUSES = {"METADATA_ONLY", "UNKNOWN", "FAILED"}

_EVIDENCE_SOURCE_BODY = "TEXT_SEGMENT"
_EVIDENCE_SOURCE_OCR = "OCR"
_EVIDENCE_SOURCE_FILENAME = "FILENAME_INFERENCE"
_EVIDENCE_SOURCE_METADATA = "METADATA"

_BUSINESS_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("合同管理", ("合同", "协议")),
    ("招投标采购", ("招标", "投标", "采购文件", "采购公告", "磋商", "询价", "标书", "中标", "成交", "采购")),
    ("质量检测", ("检测", "检验", "测试报告", "质检", "检查报告")),
    ("企业资质", ("资质", "许可证", "营业执照", "执照", "认证证书")),
    ("会议管理", ("会议纪要", "会议记录", "纪要")),
    ("教学教研", ("试卷", "试题", "习题", "真题", "练习题", "讲义", "学案", "教案", "教材", "课程标准", "知识地图", "教程", "学习笔记", "课件", "教学", "复习", "考试")),
    ("研究分析", ("研究报告", "论文", "白皮书", "调研", "综述", "研报", "研究")),
    ("技术资料", ("源代码", "配置文件", "数据文件", "技术文档", "网页文件", "代码", "程序", "源码")),
    ("图片素材", ("图片", "图像", "照片", "截图")),
    ("压缩归档", ("压缩包", "归档", "压缩文件")),
    ("电子书", ("电子书", "图书", "书籍")),
    ("其他", ("其他", "其它", "未知", "杂项")),
]

_FILENAME_TYPE_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("投标文件", ("投标文件", "投标书", "响应文件")),
    ("招标文件", ("招标文件", "招标公告", "采购公告", "磋商文件", "询价文件", "标书")),
    ("合同", ("合同", "协议")),
    ("检测报告", ("检测报告", "检验报告", "测试报告", "质检报告")),
    ("企业资质", ("资质证书", "资质证明", "营业执照", "许可证")),
    ("会议纪要", ("会议纪要", "会议记录")),
    ("试卷", ("试卷", "试题卷", "期末卷", "期中卷")),
    ("习题集", ("习题集", "习题", "题库", "练习题")),
    ("讲义", ("讲义", "课件")),
    ("学案", ("学案", "导学案")),
    ("教案", ("教案", "教学设计")),
    ("教材", ("教材", "课本")),
    ("知识地图", ("知识地图", "知识速查")),
    ("课程标准", ("课程标准",)),
    ("研究报告", ("研究报告", "调研报告", "白皮书")),
    ("论文", ("论文",)),
    ("教程", ("教程", "指南", "手册")),
    ("学习笔记", ("学习笔记", "笔记")),
    ("简历", ("简历", "履历")),
    ("发票", ("发票",)),
    ("通知", ("通知", "公告")),
]

# canonical doc type -> cue synonyms for locating honest body-text evidence
_DOC_TYPE_CUES: dict[str, tuple[str, ...]] = {
    "招标文件": ("招标文件", "招标公告", "采购公告", "磋商文件", "询价文件", "标书", "发售稿"),
    "投标文件": ("投标文件", "投标书", "响应文件", "投标人"),
    "合同": ("合同", "协议", "甲方", "乙方", "合同编号"),
    "检测报告": ("检测报告", "检验报告", "测试报告", "质检报告"),
    "企业资质": ("资质证书", "资质证明", "营业执照", "许可证"),
    "会议纪要": ("会议纪要", "会议记录", "纪要"),
    "试卷": ("试卷", "试题", "考生须知", "答题卡"),
    "习题集": ("习题集", "习题", "试题", "题库", "练习题"),
    "讲义": ("讲义", "课件", "课堂笔记"),
    "学案": ("学案", "导学案", "学习单"),
    "教案": ("教案", "教学设计"),
    "教材": ("教材", "课本", "教科书"),
    "知识地图": ("知识地图", "知识速查", "知识点"),
    "课程标准": ("课程标准",),
    "研究报告": ("研究报告", "调研报告", "白皮书", "研究"),
    "论文": ("论文", "摘要", "参考文献", "期刊"),
    "教程": ("教程", "指南", "手册", "操作说明", "使用说明"),
    "学习笔记": ("学习笔记", "笔记"),
    "源代码": ("源代码", "源码", "代码", "脚本"),
    "配置文件": ("配置", "配置文件"),
    "数据文件": ("数据文件", "结构化数据", "数据"),
    "技术文档": ("技术文档", "技术方案", "接口文档", "设计文档", "架构"),
    "网页文件": ("网页", "HTML", "html"),
    "图片": ("图片", "图像", "照片", "截图"),
    "压缩包": ("压缩包", "压缩文件", "归档"),
    "电子书": ("电子书", "图书", "书籍"),
}

_FORMAT_ALIASES = {"jpeg": "jpg", "tif": "tiff", "htm": "html", "markdown": "md"}
_BOMS = "﻿​‌‍"


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", str(value or ""))).strip()


def file_format_for(file_rec: dict[str, Any] | None, extraction: dict[str, Any] | None, original_name: str = "") -> str:
    """Authoritative server-side format label derived from extension / detected type."""
    name = original_name or str((file_rec or {}).get("original_name") or "")
    _stem, ext = split_name(name)
    fmt = ext.lower().lstrip(".")
    if not fmt:
        dt = str((file_rec or {}).get("detected_type") or (extraction or {}).get("detected_type") or "").lower().strip()
        fmt = dt.split("_")[0] if dt else ""
    fmt = _FORMAT_ALIASES.get(fmt, fmt)
    return fmt or "unknown"


def business_category_for(document_type: str | None, domain: str | None = None) -> str | None:
    """Deterministic business ownership bucket; never an opaque model score."""
    dt = _clean(document_type)
    if dt:
        for label, tokens in _BUSINESS_RULES:
            if any(tok in dt for tok in tokens):
                return label
    dom = _clean(domain)
    if dom and dom not in ("综合", "其他", "未知"):
        return dom
    return None


def infer_from_filename(original_name: str) -> dict[str, Any] | None:
    """Filename-only type inference for METADATA_ONLY files (never treated as parsed text)."""
    stem, _ext = split_name(_clean(original_name))
    if not stem:
        return None
    for doc_type, tokens in _FILENAME_TYPE_RULES:
        for tok in tokens:
            if tok and tok in stem:
                return {
                    "document_type": doc_type,
                    "business_category": business_category_for(doc_type),
                    "matched": tok,
                }
    return None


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
        if not isinstance(cur, dict):
            return
        cur = cur.get(part)
    if isinstance(cur, dict) and parts[-1] in cur:
        cur[parts[-1]] = value


def _empty_entities() -> dict[str, list[str]]:
    return {"organizations": [], "persons": [], "projects": [], "products": [], "models": []}


def _source_for_segment(seg: dict[str, Any]) -> str:
    method = str(seg.get("source_method") or "").lower()
    if "ocr" in method or "paddle" in method or "image" in method:
        return _EVIDENCE_SOURCE_OCR
    return _EVIDENCE_SOURCE_BODY


def _ev(field: str, source: str, source_ref: str, quote: str, locator: str, file_id: str) -> dict[str, Any]:
    return {
        "field": field,
        "source": source,
        "source_ref": source_ref,
        "quote": _clean(quote)[:240],
        "locator": locator,
        "file_id": file_id,
    }


def _find_cue_evidence(field: str, document_type: str, segments: list[dict[str, Any]], file_id: str) -> dict[str, Any] | None:
    cues = _DOC_TYPE_CUES.get(document_type, ())
    if not cues:
        cues = (document_type,)
    ordered = sorted((c for c in cues if c), key=len, reverse=True)
    for seg in segments or []:
        text = str(seg.get("text") or "")
        if not text:
            continue
        for cue in ordered:
            idx = text.find(cue)
            if idx >= 0:
                return _ev(field, _source_for_segment(seg), str(seg.get("segment_id") or ""), cue, str(seg.get("locator") or ""), file_id)
    return None


def _build_field_sources(profile: dict[str, Any], evidence: list[dict[str, Any]], identity: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    out: dict[str, list[dict[str, Any]]] = {}
    for ev in evidence:
        field = str(ev.get("field") or "")
        if not field:
            continue
        item = {
            "field": field,
            "source": ev.get("source"),
            "source_ref": ev.get("source_ref"),
            "quote": ev.get("quote"),
            "locator": ev.get("locator"),
            "file_id": ev.get("file_id") or identity.get("file_id"),
            "original_name": identity.get("original_name"),
        }
        out.setdefault(field, []).append(item)
    return out


def _has_evidence(evidence: list[dict[str, Any]], path: str) -> bool:
    for ev in evidence:
        ef = str(ev.get("field") or "")
        if not ef:
            continue
        if ef == path or path.startswith(ef + "."):
            return True
        if "." in path and ev.get("field") == path.rsplit(".", 1)[0]:
            return True
    return False


def enrich_profile_semantics(
    profile: dict[str, Any],
    *,
    file_rec: dict[str, Any],
    extraction: dict[str, Any],
    segments: list[dict[str, Any]],
    metadata: dict[str, Any],
    deterministic_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Populate file_format / business_category / field_sources and fix METADATA_ONLY semantics.

    Mutates profile in place and returns a compact summary for request_meta.
    """
    from backend.profiling.evidence import find_quote

    file_id = str(file_rec.get("id") or profile.get("file_id") or metadata.get("file_id") or "")
    original_name = str(file_rec.get("original_name") or metadata.get("original_name") or "")
    extraction_status = str(extraction.get("extraction_status") or "")
    warnings = [str(w) for w in (extraction.get("warnings") or [])]
    meta_only = extraction_status in META_ONLY_STATUSES or not segments
    evidence: list[dict[str, Any]] = []
    for ev in profile.get("evidence") or []:
        if isinstance(ev, dict):
            item = dict(ev)
            item["file_id"] = item.get("file_id") or file_id
            evidence.append(item)

    fmt = file_format_for(file_rec, extraction, original_name)
    profile["file_format"] = fmt
    profile["content_parsed"] = not meta_only
    profile["extraction_status"] = extraction_status or ("METADATA_ONLY" if meta_only else "SUCCESS")
    profile["source_file"] = {
        "file_id": file_id,
        "original_name": original_name,
        "relative_path": str(file_rec.get("relative_path") or metadata.get("relative_path") or original_name),
        "display_name": original_name,
    }
    summary: dict[str, Any] = {"policy_version": SEMANTIC_POLICY_VERSION, "meta_only": meta_only, "file_format": fmt, "added_fields": [], "cleared_fields": []}

    # file_format evidence always comes from real metadata (extension / detected type).
    meta_ref = "detected_type" if metadata.get("detected_type") else "original_name"
    meta_quote = str(metadata.get(meta_ref) or fmt)
    evidence.append(_ev("file_format", _EVIDENCE_SOURCE_METADATA, meta_ref, meta_quote, f"metadata.{meta_ref}", file_id))

    if meta_only:
        # Never let a model present metadata-only guesses as parsed-content semantics.
        cleared: list[str] = []
        for key in ("summary", "domain", "business_purpose", "topics", "keywords", "business_category"):
            if profile.get(key) not in (None, "", []):
                cleared.append(key)
            profile[key] = None if key not in ("topics", "keywords") else []
        if profile.get("entities") not in ({}, None) and any((profile.get("entities") or {}).values()):
            cleared.append("entities")
        profile["entities"] = _empty_entities()
        if any((profile.get("dates") or {}).values()):
            cleared.append("dates")
        profile["dates"] = {"issue_date": None, "signed_date": None, "expiry_date": None}
        if any((profile.get("identifiers") or {}).values()):
            cleared.append("identifiers")
        profile["identifiers"] = {"document_number": None, "contract_number": None}
        if profile.get("version"):
            cleared.append("version")
        profile["version"] = None

        evidence = [e for e in evidence if e.get("field") in ("file_format",)]
        title_ev = _ev("title", _EVIDENCE_SOURCE_FILENAME, "original_name", original_name, "original_name", file_id)
        profile["title"] = original_name
        evidence.append(title_ev)

        det_format = None
        if deterministic_meta and str(deterministic_meta.get("rule") or "").startswith("format:"):
            det_format = str(deterministic_meta.get("document_type") or "")
        inferred = infer_from_filename(original_name)
        doc_type: str | None = None
        doc_source: str | None = None
        doc_quote: str | None = None
        doc_ref: str | None = None
        doc_locator: str | None = None
        if det_format:
            doc_type = det_format
            doc_source = _EVIDENCE_SOURCE_METADATA
            doc_ref = meta_ref
            doc_quote = meta_quote
            doc_locator = f"metadata.{meta_ref}"
        elif inferred:
            doc_type = str(inferred["document_type"])
            doc_source = _EVIDENCE_SOURCE_FILENAME
            doc_ref = "original_name"
            doc_quote = original_name
            doc_locator = "original_name"
            summary["filename_inference"] = inferred
        profile["document_type"] = doc_type
        if doc_type and doc_source:
            evidence.append(_ev("document_type", doc_source, str(doc_ref), str(doc_quote), str(doc_locator), file_id))
            bc = business_category_for(doc_type)
            profile["business_category"] = bc
            if bc:
                evidence.append(_ev("business_category", doc_source, str(doc_ref), str(doc_quote), str(doc_locator), file_id))
        else:
            profile["business_category"] = None

        profile["basis"] = "METADATA"
        reasons = list(profile.get("review_reasons") or [])
        for code in ("METADATA_ONLY", *warnings):
            if code and code not in reasons:
                reasons.append(code)
        if not doc_type:
            if "DOCUMENT_TYPE_UNVERIFIED" not in reasons:
                reasons.append("DOCUMENT_TYPE_UNVERIFIED")
        profile["review_reasons"] = reasons
        profile["needs_review"] = True
        profile["evidence"] = evidence
        profile["field_sources"] = _build_field_sources(profile, evidence, profile["source_file"])
        summary["cleared_fields"] = sorted(set(cleared))
        summary["document_type"] = doc_type
        summary["business_category"] = profile["business_category"]
        return summary

    # ---------------- parsed content (SUCCESS / PARTIAL with segments) ----------------
    profile["basis"] = profile.get("basis") or "CONTENT"
    doc_type = _clean(profile.get("document_type")) or None
    rule = str((deterministic_meta or {}).get("rule") or "")
    if doc_type and _has_evidence(evidence, "document_type") and rule.startswith("cue:"):
        has_body_ev = any(
            e.get("field") == "document_type" and e.get("source") in (_EVIDENCE_SOURCE_BODY, _EVIDENCE_SOURCE_OCR)
            for e in evidence
        )
        if not has_body_ev:
            cue_ev = _find_cue_evidence("document_type", doc_type, segments, file_id)
            if cue_ev is not None:
                evidence.append(cue_ev)
    if doc_type and not _has_evidence(evidence, "document_type"):
        cue_ev = None
        if rule.startswith("cue:") or (deterministic_meta and deterministic_meta.get("applied")):
            cue_ev = _find_cue_evidence("document_type", doc_type, segments, file_id)
        if cue_ev is None:
            q = find_quote(doc_type, segments, min_len=2)
            if q is not None:
                cue_ev = _ev("document_type", q["source"], q["source_ref"], q["quote"], q["locator"], file_id)
        if cue_ev is None and rule.startswith("format:"):
            cue_ev = _ev("document_type", _EVIDENCE_SOURCE_METADATA, meta_ref, meta_quote, f"metadata.{meta_ref}", file_id)
        if cue_ev is None:
            profile["document_type"] = None
            doc_type = None
            profile["review_reasons"] = list(dict.fromkeys([*(profile.get("review_reasons") or []), "UNVERIFIED_FIELD_REMOVED:document_type"]))
            summary["cleared_fields"].append("document_type")
        else:
            evidence.append(cue_ev)

    # business_category: deterministic bucket, backed by the document_type evidence.
    bc = business_category_for(doc_type, profile.get("domain"))
    profile["business_category"] = bc
    if bc:
        doc_evs = [e for e in evidence if e.get("field") == "document_type"]
        doc_ev = next(
            (e for e in doc_evs if e.get("source") in (_EVIDENCE_SOURCE_OCR, _EVIDENCE_SOURCE_BODY)),
            doc_evs[0] if doc_evs else None,
        )
        if doc_ev is not None:
            evidence.append(
                _ev("business_category", str(doc_ev.get("source")), str(doc_ev.get("source_ref") or ""), str(doc_ev.get("quote") or bc), str(doc_ev.get("locator") or ""), file_id)
            )
        else:
            # No document type: try to locate the domain term in text, else clear.
            q = find_quote(bc, segments, min_len=2)
            if q is not None:
                evidence.append(_ev("business_category", q["source"], q["source_ref"], q["quote"], q["locator"], file_id))
            else:
                profile["business_category"] = None
                bc = None

    # Organisation / project evidence: keep only traceable values.
    ents = profile.get("entities") or _empty_entities()
    for key in ("organizations", "projects"):
        kept_vals: list[str] = []
        for val in ents.get(key) or []:
            if not isinstance(val, str) or not val.strip():
                continue
            field_path = f"entities.{key}"
            q = find_quote(val, segments, min_len=2)
            if q is None:
                q = find_quote(val, segments, min_len=2)
            already = any(
                e.get("field") == field_path and str(val) in str(e.get("quote") or "")
                for e in evidence
            )
            if q is not None:
                if not already:
                    evidence.append(_ev(field_path, q["source"], q["source_ref"], q["quote"], q["locator"], file_id))
                kept_vals.append(val.strip())
            elif already:
                kept_vals.append(val.strip())
            else:
                summary["cleared_fields"].append(f"{field_path}:{val}")
        ents[key] = list(dict.fromkeys(kept_vals))
    profile["entities"] = ents

    # Ensure every populated key field has at least one traceable evidence entry.
    key_paths = [
        ("file_format", "file_format"),
        ("document_type", "document_type"),
        ("business_category", "business_category"),
        ("title", "title"),
        ("domain", "domain"),
        ("dates.issue_date", "dates.issue_date"),
        ("dates.signed_date", "dates.signed_date"),
        ("identifiers.document_number", "identifiers.document_number"),
        ("identifiers.contract_number", "identifiers.contract_number"),
        ("version", "version"),
        ("entities.models", "entities.models"),
    ]
    for label, path in key_paths:
        val = _get_path(profile, path)
        if val in (None, "", []):
            continue
        if _has_evidence(evidence, path):
            continue
        found = None
        if isinstance(val, str):
            q = find_quote(val, segments, min_len=2)
            if q is not None:
                found = _ev(path, q["source"], q["source_ref"], q["quote"], q["locator"], file_id)
        if found is None and path in ("title", "document_type"):
            found = _ev(path, _EVIDENCE_SOURCE_FILENAME, "original_name", original_name, "original_name", file_id)
        if found is not None:
            evidence.append(found)
            summary["added_fields"].append(path)
        else:
            _set_path(profile, path, [] if isinstance(val, list) else None)
            summary["cleared_fields"].append(path)
            profile["review_reasons"] = list(dict.fromkeys([*(profile.get("review_reasons") or []), f"UNVERIFIED_FIELD_REMOVED:{path}"]))

    profile["evidence"] = evidence
    profile["field_sources"] = _build_field_sources(profile, evidence, profile["source_file"])
    profile["needs_review"] = bool(profile.get("needs_review") or profile.get("review_reasons"))
    return summary
