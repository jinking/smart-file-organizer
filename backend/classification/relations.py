"""Cross-file relation discovery and global classification validation (V1.1).

Every relation is backed by concrete, traceable evidence from both files
(profile field evidence, filename inference, SHA-256, or located text
segments).  Relations never change a file's single primary archive location;
global validation only reports risky splits / duplicate categories / missing
categories / unsupported relations for human review.
"""
from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import Counter
from itertools import combinations
from typing import Any

from backend.classification.features import tokenize
from backend.domain.models import new_id, utc_now

RELATION_VERSION = "rel-v1"
VALIDATION_VERSION = "global-v1"

RELATION_TYPES = (
    "same_project",
    "same_organization",
    "companion_material",
    "version_relation",
    "exact_duplicate",
    "similar_content",
)

_VERSION_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])v\d+(?:\.\d+){0,3}(?![A-Za-z0-9])|第[一二三四五六七八九十\d]+版|最终版|终版|定稿|修订版|修改版|草稿|初稿"
)
_COPY_RE = re.compile(r"(?:\s*\(\d+\)|[-_ ]?副本(?:\s*\d+)?|[-_ ]?copy(?:\s*\d+)?)$", re.IGNORECASE)
_PUNCT_RE = re.compile(r"[\s_\-—–·•,，、.。/\\:：;；'\"“”‘’()（）\[\]【】{}<>《》]+")

_FORMAT_DIM_RE = re.compile(
    r"^(?:pdf|word|doc|docx|ppt|pptx|excel|xls|xlsx|png|jpg|jpeg|gif|webp|zip|rar|7z|tar|txt|md|markdown|csv|json|html)"
    r"(?:文档|文件|格式|素材|图片|表格|演示文稿)?$",
    re.IGNORECASE,
)

_COMPLEMENTARY: set[frozenset[str]] = {
    frozenset(("招标文件", "投标文件")),
    frozenset(("招标文件", "合同")),
    frozenset(("投标文件", "合同")),
    frozenset(("合同", "检测报告")),
    frozenset(("合同", "企业资质")),
    frozenset(("招标文件", "企业资质")),
    frozenset(("投标文件", "企业资质")),
    frozenset(("合同", "会议纪要")),
    frozenset(("检测报告", "企业资质")),
    frozenset(("研究报告", "论文")),
    frozenset(("试卷", "习题集")),
    frozenset(("试卷", "学案")),
    frozenset(("教材", "教案")),
    frozenset(("讲义", "习题集")),
}

_SPLIT_CHECK_TYPES = {"same_project", "companion_material", "version_relation", "exact_duplicate"}


def _norm(value: Any) -> str:
    t = unicodedata.normalize("NFKC", str(value or "")).casefold()
    return _PUNCT_RE.sub("", t)


def _canonical_type(value: Any) -> str:
    t = re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(value or "")))
    if not t:
        return ""
    if "招标" in t or "采购文件" in t or "磋商" in t or "询价" in t or "标书" in t:
        return "招标文件"
    if "投标" in t or "响应文件" in t:
        return "投标文件"
    if "合同" in t or "协议" in t:
        return "合同"
    if any(k in t for k in ("检测报告", "检验报告", "测试报告", "质检报告")):
        return "检测报告"
    if any(k in t for k in ("资质", "许可证", "营业执照", "认证证书")):
        return "企业资质"
    if "会议纪要" in t or "会议记录" in t or t == "纪要":
        return "会议纪要"
    if any(k in t for k in ("论文", "期刊")):
        return "论文"
    if "研究" in t or "白皮书" in t:
        return "研究报告"
    if "试卷" in t or "真题" in t:
        return "试卷"
    if "习题" in t or "题库" in t:
        return "习题集"
    if "学案" in t:
        return "学案"
    if "教案" in t or "教学设计" in t:
        return "教案"
    if "教材" in t or "课本" in t:
        return "教材"
    if "讲义" in t or "课件" in t:
        return "讲义"
    return t


def _segments_of(extraction: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not extraction:
        return []
    segs = extraction.get("segments")
    if segs is None:
        try:
            import json

            segs = json.loads(extraction.get("segments_json") or "[]")
        except Exception:  # noqa: BLE001
            segs = []
    return [s for s in (segs or []) if isinstance(s, dict)]


def _collect_evidence(profile_row: dict[str, Any] | None, file_id: str) -> list[dict[str, Any]]:
    if not profile_row:
        return []
    p = profile_row.get("profile") or profile_row
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str, str]] = set()
    for ev in p.get("evidence") or []:
        if not isinstance(ev, dict):
            continue
        item = {
            "file_id": ev.get("file_id") or file_id,
            "field": str(ev.get("field") or ""),
            "source": str(ev.get("source") or ""),
            "source_ref": str(ev.get("source_ref") or ""),
            "quote": str(ev.get("quote") or ""),
            "locator": str(ev.get("locator") or ""),
        }
        key = (item["file_id"], item["field"], item["source"], item["quote"])
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _ev_for(evs: list[dict[str, Any]], aliases: tuple[str, ...], file_id: str) -> list[dict[str, Any]]:
    out = []
    for ev in evs:
        ef = ev.get("field") or ""
        if any(ef == a or ef.startswith(a + ".") or a.startswith(ef + ".") for a in aliases):
            item = dict(ev)
            item["file_id"] = file_id
            out.append(item)
    return out


def _file_ctx(file_rec: dict[str, Any], profile_row: dict[str, Any] | None, extraction: dict[str, Any] | None) -> dict[str, Any]:
    fid = file_rec["id"]
    p = (profile_row or {}).get("profile") or {}
    evs = _collect_evidence(profile_row, fid)
    ents = p.get("entities") or {}
    return {
        "file_id": fid,
        "original_name": file_rec.get("original_name") or "",
        "relative_path": file_rec.get("relative_path") or "",
        "sha256": file_rec.get("sha256"),
        "size": int(file_rec.get("size") or 0),
        "profile": p,
        "evidence": evs,
        "doc_type_raw": p.get("document_type") or "",
        "doc_type": _canonical_type(p.get("document_type")),
        "business_category": p.get("business_category") or "",
        "title": p.get("title") or "",
        "version": str(p.get("version") or "").strip(),
        "projects": [str(x).strip() for x in (ents.get("projects") or []) if str(x).strip()],
        "organizations": [str(x).strip() for x in (ents.get("organizations") or []) if str(x).strip()],
        "segments": _segments_of(extraction),
        "meta_only": str((profile_row or {}).get("basis") or p.get("basis") or "") == "METADATA" or p.get("content_parsed") is False,
    }


def _filename_ev(ctx: dict[str, Any], field: str, quote: str | None = None) -> dict[str, Any]:
    return {
        "file_id": ctx["file_id"],
        "field": field,
        "source": "FILENAME_INFERENCE",
        "source_ref": "original_name",
        "quote": str(quote or ctx["original_name"]),
        "locator": "original_name",
    }


def _approved_evidence(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    seen = set()
    for ev in items:
        if not isinstance(ev, dict):
            continue
        if not ev.get("file_id") or not ev.get("source") or not ev.get("quote"):
            continue
        key = (ev["file_id"], ev.get("field"), ev["source"], ev["quote"], ev.get("locator"))
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "file_id": ev["file_id"],
                "field": ev.get("field") or "",
                "source": ev["source"],
                "source_ref": ev.get("source_ref") or "",
                "quote": str(ev.get("quote") or "")[:240],
                "locator": ev.get("locator") or "",
            }
        )
    return out


def _relation(
    task_id: str,
    relation_type: str,
    ctx_a: dict[str, Any],
    ctx_b: dict[str, Any],
    evidence: list[dict[str, Any]],
    summary: str,
    *,
    anchor: str = "",
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    ev = _approved_evidence(evidence)
    if not ev:
        return None
    a, b = sorted([ctx_a["file_id"], ctx_b["file_id"]])
    if a == b:
        return None
    fp_body = {"t": relation_type, "a": a, "b": b, "anchor": _norm(anchor)}
    fingerprint = hashlib.sha256(
        repr(sorted(fp_body.items())).encode("utf-8")
    ).hexdigest()[:32]
    return {
        "id": new_id(),
        "task_id": task_id,
        "relation_type": relation_type,
        "file_a": a,
        "file_b": b,
        "files": [a, b],
        "fingerprint": fingerprint,
        "summary": summary,
        "evidence": ev,
        "detail": {"anchor": anchor, "metrics": metrics or {}, "version": RELATION_VERSION},
        "created_at": utc_now(),
    }


def _pair_values(ctx_a: dict[str, Any], ctx_b: dict[str, Any], field: str, aliases: tuple[str, ...], values_key: str) -> list[tuple[str, list[dict[str, Any]]]]:
    out: list[tuple[str, list[dict[str, Any]]]] = []
    va = {_norm(v): v for v in ctx_a.get(values_key) or [] if _norm(v)}
    vb = {_norm(v): v for v in ctx_b.get(values_key) or [] if _norm(v)}
    for nv in sorted(set(va) & set(vb)):
        evs = _ev_for(ctx_a["evidence"], aliases, ctx_a["file_id"]) + _ev_for(ctx_b["evidence"], aliases, ctx_b["file_id"])
        if evs:
            out.append((va[nv], evs))
    return out


def _version_info(ctx: dict[str, Any]) -> tuple[str | None, dict[str, Any] | None]:
    if ctx["version"]:
        evs = _ev_for(ctx["evidence"], ("version",), ctx["file_id"])
        if evs:
            return ctx["version"], evs[0]
        return ctx["version"], _filename_ev(ctx, "version", ctx["original_name"])
    candidates = [ctx["title"], ctx["original_name"]]
    for text in candidates:
        if not isinstance(text, str) or not text:
            continue
        m = _VERSION_RE.search(text)
        if m:
            evs = _ev_for(ctx["evidence"], ("title",), ctx["file_id"])
            if text == ctx["original_name"] or not evs:
                return m.group(0), _filename_ev(ctx, "version", text)
            return m.group(0), {**evs[0], "field": "version", "quote": m.group(0)}
    return None, None


def _version_base(ctx: dict[str, Any]) -> str:
    for text in (ctx["title"], ctx["original_name"]):
        if not isinstance(text, str) or not text.strip():
            continue
        base = _VERSION_RE.sub("", text)
        base = _COPY_RE.sub("", base)
        extless = base.rsplit(".", 1)[0] if "." in base and len(base.rsplit(".", 1)[1]) <= 6 else base
        nb = _norm(extless)
        if len(nb) >= 3:
            return nb
    return ""


def _find_token_quote(ctx: dict[str, Any], token: str) -> dict[str, Any] | None:
    for seg in ctx["segments"]:
        text = str(seg.get("text") or "")
        if not text:
            continue
        m = re.search(re.escape(token), text, re.IGNORECASE)
        if m:
            method = str(seg.get("source_method") or "").lower()
            source = "OCR" if ("ocr" in method or "paddle" in method or "image" in method) else "TEXT_SEGMENT"
            return {
                "file_id": ctx["file_id"],
                "field": "content_similarity",
                "source": source,
                "source_ref": str(seg.get("segment_id") or ""),
                "quote": m.group(0)[:80],
                "locator": str(seg.get("locator") or ""),
            }
    return None


def build_relations(
    *,
    task_id: str,
    files: list[dict[str, Any]],
    profiles: dict[str, dict[str, Any] | None],
    extractions: dict[str, dict[str, Any] | None],
) -> list[dict[str, Any]]:
    """Discover evidence-backed relations among all files of a task."""
    ctxs = {
        f["id"]: _file_ctx(f, profiles.get(f["id"]), extractions.get(f["id"]))
        for f in files
        if f.get("kind") == "file"
    }
    ids = sorted(ctxs)
    out: dict[str, dict[str, Any]] = {}

    def add(rel: dict[str, Any] | None) -> None:
        if rel is None:
            return
        key = rel["fingerprint"]
        if key not in out:
            out[key] = rel

    # 1) exact duplicates by sha256
    by_sha: dict[str, list[str]] = {}
    for fid in ids:
        sha = ctxs[fid].get("sha256")
        if isinstance(sha, str) and len(sha) == 64:
            by_sha.setdefault(sha, []).append(fid)
    for sha, group in by_sha.items():
        if len(group) < 2:
            continue
        for a, b in combinations(sorted(group), 2):
            ca, cb = ctxs[a], ctxs[b]
            ev = [
                {"file_id": a, "field": "sha256", "source": "SHA256", "source_ref": "file.sha256", "quote": sha, "locator": "file.sha256"},
                {"file_id": b, "field": "sha256", "source": "SHA256", "source_ref": "file.sha256", "quote": sha, "locator": "file.sha256"},
            ]
            add(_relation(task_id, "exact_duplicate", ca, cb, ev, "完全重复文件：SHA-256 与大小一致", anchor=sha, metrics={"size": ca["size"]}))

    # 2) same project / same organisation — bucketed by normalized value so
    # only files that actually share a value are ever paired (was O(n^2)).
    by_project: dict[str, list[str]] = {}
    by_org: dict[str, list[str]] = {}
    for fid in ids:
        ca = ctxs[fid]
        for v in ca.get("projects") or []:
            nv = _norm(v)
            if nv:
                by_project.setdefault(nv, []).append(fid)
        for v in ca.get("organizations") or []:
            nv = _norm(v)
            if len(nv) >= 2:
                by_org.setdefault(nv, []).append(fid)
    for nv, group in by_project.items():
        if len(group) < 2:
            continue
        for a, b in combinations(sorted(group), 2):
            ca, cb = ctxs[a], ctxs[b]
            for val, evs in _pair_values(ca, cb, "project", ("entities.projects", "project"), "projects"):
                if _norm(val) == nv:
                    add(_relation(task_id, "same_project", ca, cb, evs, f"同一项目：{val}", anchor=val))
    for nv, group in by_org.items():
        if len(group) < 2:
            continue
        for a, b in combinations(sorted(group), 2):
            ca, cb = ctxs[a], ctxs[b]
            for val, evs in _pair_values(ca, cb, "organization", ("entities.organizations", "organization"), "organizations"):
                if _norm(val) == nv:
                    add(_relation(task_id, "same_organization", ca, cb, evs, f"同一企业或机构：{val}", anchor=val))

    # 3) version relations — bucketed by version base string (was O(n^2)).
    version_info: dict[str, tuple[str | None, dict[str, Any] | None]] = {}
    version_base: dict[str, str] = {}
    by_base: dict[str, list[str]] = {}
    for fid in ids:
        ca = ctxs[fid]
        vi = _version_info(ca)
        base = _version_base(ca)
        version_info[fid] = vi
        version_base[fid] = base
        if base and (vi[0] or vi[1]):
            by_base.setdefault(base, []).append(fid)
    for base, group in by_base.items():
        if len(group) < 2:
            continue
        for a, b in combinations(sorted(group), 2):
            ca, cb = ctxs[a], ctxs[b]
            if ca.get("sha256") and ca.get("sha256") == cb.get("sha256"):
                continue
            va, eva = version_info[a]
            vb, evb = version_info[b]
            if not (va or vb):
                continue
            if va and vb and _norm(va) == _norm(vb):
                continue
            if eva is None or evb is None:
                continue
            title_ev = _ev_for(ca["evidence"], ("title",), ca["file_id"])[:1] or [_filename_ev(ca, "title", ca["title"] or ca["original_name"])]
            title_ev_b = _ev_for(cb["evidence"], ("title",), cb["file_id"])[:1] or [_filename_ev(cb, "title", cb["title"] or cb["original_name"])]
            summary = f"文件版本关系：{base}（{va or '无版本标记'} → {vb or '无版本标记'}）"
            add(_relation(task_id, "version_relation", ca, cb, [eva, evb, *title_ev, *title_ev_b], summary, anchor=base, metrics={"version_a": va, "version_b": vb}))

    # 4) companion business materials — only doc-type pairs in the small
    # _COMPLEMENTARY table can interact, so pair those two doc-type buckets.
    by_doc_type: dict[str, list[str]] = {}
    for fid in ids:
        t = ctxs[fid]["doc_type"]
        if t:
            by_doc_type.setdefault(t, []).append(fid)
    seen_companion: set[tuple[str, str]] = set()
    for ta, tb in sorted({(min(a, b), max(a, b)) for a, b in (tuple(sorted(p)) for p in _COMPLEMENTARY)}):
        ga = by_doc_type.get(ta) or []
        gb = by_doc_type.get(tb) or []
        if ta == tb or not ga or not gb:
            continue
        for a in ga:
            for b in gb:
                pair_key = (a, b) if a < b else (b, a)
                if pair_key in seen_companion:
                    continue
                ca, cb = ctxs[a], ctxs[b]
                ta_, tb_ = ca["doc_type"], cb["doc_type"]
                if not ta_ or not tb_ or ta_ == tb_:
                    continue
                if frozenset((ta_, tb_)) not in _COMPLEMENTARY:
                    continue
                shared_projects = _pair_values(ca, cb, "project", ("entities.projects", "project"), "projects")
                shared_orgs = _pair_values(ca, cb, "organization", ("entities.organizations", "organization"), "organizations")
                anchor_evs: list[dict[str, Any]] = []
                anchor_label = ""
                if shared_projects:
                    anchor_label = f"项目「{shared_projects[0][0]}」"
                    anchor_evs = shared_projects[0][1]
                elif shared_orgs:
                    anchor_label = f"机构「{shared_orgs[0][0]}」"
                    anchor_evs = shared_orgs[0][1]
                if not anchor_label:
                    continue
                ev_a = _ev_for(ca["evidence"], ("document_type",), ca["file_id"])
                ev_b = _ev_for(cb["evidence"], ("document_type",), cb["file_id"])
                if not ev_a or not ev_b:
                    continue
                seen_companion.add(pair_key)
                summary = f"配套业务材料：{ta_} 与 {tb_}，共享{anchor_label}"
                add(_relation(task_id, "companion_material", ca, cb, [*ev_a[:2], *ev_b[:2], *anchor_evs], summary, anchor=anchor_label))

    # 5) similar content (parsed text segments only) — inverted index over
    # tokens produces candidate pairs sharing >= 10 tokens; the full cosine /
    # jaccard check still runs only on candidates (was O(n^2) over all text
    # files with per-pair set intersections and norm sums).
    raw_text: dict[str, str] = {}
    for fid in ids:
        if ctxs[fid]["meta_only"]:
            continue
        text = "\n".join(str(s.get("text") or "") for s in ctxs[fid]["segments"])
        if len(re.sub(r"\s+", "", text)) >= 120:
            raw_text[fid] = text
    counters: dict[str, Counter[str]] = {}
    norms: dict[str, float] = {}
    keysets: dict[str, frozenset[str]] = {}
    postings: dict[str, list[str]] = {}
    for fid, text in raw_text.items():
        toks = tokenize(text)
        # drop single CJK chars / very noisy tokens; keep bigrams and ascii words
        c = Counter(t for t in toks if len(t) >= 2)
        counters[fid] = c
        norms[fid] = sum(v * v for v in c.values()) ** 0.5
        if len(c) >= 12:
            keysets[fid] = frozenset(c)
            for tok in c:
                postings.setdefault(tok, []).append(fid)
    # pairs sharing >= 10 tokens: count co-occurrences per (a, b), a < b
    pair_shared: dict[tuple[str, str], int] = {}
    for tok, group in postings.items():
        if len(group) < 2:
            continue
        for a, b in combinations(group, 2):
            key = (a, b) if a < b else (b, a)
            pair_shared[key] = pair_shared.get(key, 0) + 1
    for (a, b), shared_count in sorted(pair_shared.items()):
        if shared_count < 10:
            continue
        ca, cb = ctxs[a], ctxs[b]
        if ca.get("sha256") and ca.get("sha256") == cb.get("sha256"):
            continue
        va, vb = counters[a], counters[b]
        ka, kb = keysets.get(a), keysets.get(b)
        if ka is None or kb is None:
            continue
        # Intersect the smaller key set against the larger (pre-built frozensets;
        # well-spread docs have very large vocabularies — rebuilding set(va) per
        # candidate was the dominant cost).
        shared = ka & kb if len(ka) <= len(kb) else kb & ka
        if len(shared) < 10:
            continue
        union = len(ka) + len(kb) - len(shared)
        jaccard = len(shared) / union if union else 0.0
        if jaccard < 0.35:
            continue
        dot = sum(va[t] * vb[t] for t in shared)
        na, nb = norms[a], norms[b]
        cosine = dot / (na * nb) if na and nb else 0.0
        if cosine < 0.62:
            continue
        ranked = sorted(shared, key=lambda t: (-min(va[t], vb[t]), -len(t), t))
        evs: list[dict[str, Any]] = []
        used_terms: list[str] = []
        for tok in ranked:
            qa = _find_token_quote(ca, tok)
            qb = _find_token_quote(cb, tok)
            if qa and qb:
                evs.extend([qa, qb])
                used_terms.append(tok)
            if len(used_terms) >= 4:
                break
        if not used_terms:
            continue
        summary = f"内容相似：共享片段/词组 {len(shared)} 个（余弦 {cosine:.2f}，Jaccard {jaccard:.2f}）"
        add(
            _relation(
                task_id,
                "similar_content",
                ca,
                cb,
                evs,
                summary,
                anchor=",".join(used_terms[:4]),
                metrics={
                    "cosine": round(cosine, 4),
                    "jaccard": round(jaccard, 4),
                    "shared_token_count": len(shared),
                    "terms": used_terms,
                },
            )
        )

    return sorted(out.values(), key=lambda r: (r["relation_type"], r["file_a"], r["file_b"], r["fingerprint"]))


def validate_global_classification(
    *,
    task_id: str,
    taxonomy: dict[str, Any],
    taxonomy_version: int,
    files: list[dict[str, Any]],
    decisions: list[dict[str, Any]],
    profiles: dict[str, dict[str, Any] | None],
    relations: list[dict[str, Any]],
) -> dict[str, Any]:
    """Global checks: split related files, sibling dimensions, duplicates, uncategorised, unsupported relations."""
    issues: list[dict[str, Any]] = []
    file_ids = {f["id"] for f in files}
    categories = [c for c in (taxonomy.get("categories") or []) if isinstance(c, dict)]
    cat_by_id = {c.get("category_id"): c for c in categories if c.get("category_id")}
    cat_names = {cid: str(c.get("name") or "") for cid, c in cat_by_id.items()}

    # duplicate categories (normalized name anywhere in tree)
    seen_names: dict[str, list[str]] = {}
    for cid, name in cat_names.items():
        seen_names.setdefault(_norm(name), []).append(cid)
    for nkey, cids in seen_names.items():
        if nkey and len(cids) > 1:
            issues.append(
                {
                    "code": "DUPLICATE_CATEGORY",
                    "severity": "warning",
                    "message": f"存在重复分类：{cat_names[cids[0]]}（{len(cids)} 处）",
                    "category_ids": cids,
                    "file_ids": [],
                    "evidence": [],
                }
            )
    # sibling dimension consistency / overlap
    by_parent: dict[str | None, list[dict[str, Any]]] = {}
    for c in categories:
        if not c.get("category_id"):
            continue
        by_parent.setdefault(c.get("parent_id"), []).append(c)
    for parent, siblings in by_parent.items():
        if len(siblings) < 2:
            continue
        names = [str(c.get("name") or "") for c in siblings]
        format_hits = [n for n in names if _FORMAT_DIM_RE.match(re.sub(r"\s+", "", n))]
        non_format = [n for n in names if n not in format_hits]
        if format_hits and non_format:
            issues.append(
                {
                    "code": "SIBLING_DIMENSION_INCONSISTENT",
                    "severity": "warning",
                    "message": f"同级分类混用了文件格式维度与内容维度：{format_hits} / {non_format}",
                    "category_ids": [c["category_id"] for c in siblings],
                    "file_ids": [],
                    "evidence": [],
                }
            )
        for i in range(len(siblings)):
            a = _norm(names[i])
            if not a:
                continue
            for j in range(i + 1, len(siblings)):
                b = _norm(names[j])
                if b and a != b and (a in b or b in a):
                    issues.append(
                        {
                            "code": "SIBLING_OVERLAP",
                            "severity": "warning",
                            "message": f"同级分类存在包含/重叠：{names[i]} ↔ {names[j]}",
                            "category_ids": [siblings[i]["category_id"], siblings[j]["category_id"]],
                            "file_ids": [],
                            "evidence": [],
                        }
                    )

    # decisions / uncategorised
    dec_by_file = {d["file_id"]: d for d in decisions}
    missing_dec = sorted(file_ids - set(dec_by_file))
    if missing_dec:
        issues.append(
            {
                "code": "MISSING_DECISION",
                "severity": "error",
                "message": f"{len(missing_dec)} 个文件尚未归类",
                "category_ids": [],
                "file_ids": missing_dec,
                "evidence": [],
            }
        )
    uncategorized = []
    for fid, d in dec_by_file.items():
        cid = d.get("category_id")
        if d.get("review_state") == "SKIPPED":
            continue
        if not cid or cid not in cat_by_id:
            uncategorized.append(fid)
    if uncategorized:
        issues.append(
            {
                "code": "UNCATEGORIZED_FILE",
                "severity": "warning",
                "message": f"{len(uncategorized)} 个文件没有有效分类",
                "category_ids": [],
                "file_ids": sorted(uncategorized),
                "evidence": [],
            }
        )

    # unsupported relations (missing/invalid evidence or unknown files)
    valid_relations: list[dict[str, Any]] = []
    for rel in relations:
        evs = rel.get("evidence") or []
        ok = (
            rel.get("relation_type") in RELATION_TYPES
            and rel.get("file_a") in file_ids
            and rel.get("file_b") in file_ids
            and len(evs) >= 1
            and all(isinstance(e, dict) and e.get("file_id") in file_ids and e.get("source") and e.get("quote") for e in evs)
        )
        if not ok:
            issues.append(
                {
                    "code": "UNSUPPORTED_RELATION",
                    "severity": "warning",
                    "message": "存在缺少有效证据或文件引用的关联关系，已忽略",
                    "category_ids": [],
                    "file_ids": [x for x in (rel.get("file_a"), rel.get("file_b")) if x],
                    "evidence": [],
                    "relation_id": rel.get("id") or rel.get("fingerprint"),
                }
            )
            continue
        valid_relations.append(rel)

    # related files split across categories
    split_count = 0
    for rel in valid_relations:
        if rel["relation_type"] not in _SPLIT_CHECK_TYPES:
            continue
        a, b = rel["file_a"], rel["file_b"]
        da, db = dec_by_file.get(a), dec_by_file.get(b)
        if not da or not db:
            continue
        ca, cb = da.get("category_id"), db.get("category_id")
        if ca and cb and ca in cat_by_id and cb in cat_by_id and ca != cb:
            split_count += 1
            issues.append(
                {
                    "code": "RELATED_FILES_SPLIT",
                    "severity": "warning",
                    "message": f"相关文件被分到不同分类：{cat_names.get(ca)} ↔ {cat_names.get(cb)}（{rel['summary']}）",
                    "category_ids": [ca, cb],
                    "file_ids": [a, b],
                    "evidence": rel.get("evidence") or [],
                    "relation_id": rel.get("id"),
                    "relation_type": rel.get("relation_type"),
                }
            )

    counts = {
        "split_related": split_count,
        "duplicate_categories": sum(1 for i in issues if i["code"] == "DUPLICATE_CATEGORY"),
        "sibling_dimension_inconsistent": sum(1 for i in issues if i["code"] == "SIBLING_DIMENSION_INCONSISTENT"),
        "sibling_overlap": sum(1 for i in issues if i["code"] == "SIBLING_OVERLAP"),
        "uncategorized": len(uncategorized),
        "missing_decision": len(missing_dec),
        "unsupported_relations": sum(1 for i in issues if i["code"] == "UNSUPPORTED_RELATION"),
    }
    by_type: dict[str, int] = {}
    for rel in valid_relations:
        by_type[rel["relation_type"]] = by_type.get(rel["relation_type"], 0) + 1
    return {
        "version": VALIDATION_VERSION,
        "task_id": task_id,
        "taxonomy_version": taxonomy_version,
        "issues": issues,
        "counts": counts,
        "relations": {"total": len(valid_relations), "by_type": by_type},
        "checked": {"files": len(file_ids), "categories": len(categories), "relations": len(relations)},
        "single_primary_location": True,
    }


def _compute_task_relations(
    store: Any, task_id: str
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, Any] | None]:
    """Pure computation: read inputs from the app DB, build relations and validation."""
    taxonomy_row = store.confirmed_taxonomy(task_id) or store.latest_taxonomy(task_id)
    files = [f for f in store.list_files(task_id) if f.get("kind") == "file"]
    profiles = {f["id"]: store.get_profile(f["id"]) for f in files}
    extractions = {f["id"]: store.get_extraction(f["id"]) for f in files}
    relations = build_relations(task_id=task_id, files=files, profiles=profiles, extractions=extractions)
    validation: dict[str, Any] | None = None
    if taxonomy_row is not None:
        decisions = store.list_decisions(task_id, taxonomy_row["id"])
        validation = validate_global_classification(
            task_id=task_id,
            taxonomy=taxonomy_row["taxonomy"],
            taxonomy_version=int(taxonomy_row["version"]),
            files=store.list_files(task_id),
            decisions=decisions,
            profiles=profiles,
            relations=relations,
        )
    return taxonomy_row, relations, validation


def refresh_task_relations(store: Any, task_id: str, *, persist: bool = True) -> dict[str, Any]:
    """Recompute (and optionally persist) relations + global validation for a task.

    Reads app DB only; never touches source or target directories.  Persisting
    clears the task's relations_dirty flag in the same call, so the next read
    does not recompute again.
    """
    taxonomy_row, relations, validation = _compute_task_relations(store, task_id)
    if persist:
        store.replace_file_relations(task_id, int(taxonomy_row["version"]) if taxonomy_row else 0, relations)
        if taxonomy_row is not None and validation is not None:
            store.save_global_validation(task_id, taxonomy_row["id"], validation, int(taxonomy_row["version"]))
        store.clear_relations_dirty(task_id)
    return {"relations": relations, "validation": validation}


def ensure_task_relations(store: Any, task_id: str) -> list[dict[str, Any]]:
    """Read-side accessor used by API views (task detail / relations / validation).

    Never computes on every call: returns the stored rows when they are current
    (relations_dirty == 0 and rows exist or there is nothing to compute yet).
    Recomputes + re-persists exactly once after a write invalidated them
    (review changes, taxonomy change, profile re-save), which keeps relations
    and the split-related check in sync with review edits instead of serving
    the stale snapshot classified earlier.
    """
    rows = store.list_file_relations(task_id)
    if not store.relations_dirty(task_id) and rows:
        return rows
    tax = store.confirmed_taxonomy(task_id) or store.latest_taxonomy(task_id)
    if tax is None:
        # Nothing to validate against yet; make sure a stale flag cannot loop.
        if store.relations_dirty(task_id):
            store.clear_relations_dirty(task_id)
        return rows
    if not store.list_decisions(task_id, tax["id"]):
        return rows
    files = store.list_files(task_id)
    if not files or not any(store.get_profile(f["id"]) for f in files):
        return rows
    refresh_task_relations(store, task_id, persist=True)
    return store.list_file_relations(task_id)
