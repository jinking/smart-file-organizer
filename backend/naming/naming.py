"""Deterministic naming engine (P2 T-12, upgraded in V1.1).

The model only provides structured profile fields; templates are field lists
from a whitelist and are rendered by plain string joining.  V1.1 adds:

- semantic field deduplication (inside the name and against the folder path);
- detection of document type / date / subject already present in the title;
- original-name preference when the existing filename is already standard;
- preservation of key business tokens (numbers, models, projects, versions);
- evidence-sufficiency guard (METADATA-only / no content evidence keeps original);
- a deterministic naming quality evaluator used by tests and the review UI.

Filesystem mtime is never used as a date.  Missing fields are omitted, never
fabricated.  User overrides always take priority over automatic suggestions.
"""
from __future__ import annotations

import datetime as _dt
import re
import unicodedata
from typing import Any

from backend.naming.policy import select_template_key

_FILE_COMPOUND_SUFFIXES = (
    ".tar.gz",
    ".tar.bz2",
    ".tar.xz",
    ".tar.zst",
    ".tar.lz4",
    ".tar.lzma",
)

# Illegal on common filesystems / Windows plus full-width variants normalized by NFC.
ILLEGAL_CHARS = set('/\\:*?"<>|') | set("：／＼＊？＂＜＞｜") | {"\u0000"}
_WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {
    f"LPT{i}" for i in range(1, 10)
}
_DATE_RE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?")
_DATE_ANY_RE = re.compile(r"\d{4}\s*[-/.年]\s*\d{1,2}\s*[-/.月]\s*\d{1,2}\s*日?")
_WS = re.compile(r"\s+")

# Extensions that a model occasionally leaves on a title/subject (e.g.
# "LWScreenShot 2026-12-14 at 10.41.47.png").  Only these are stripped: using a
# generic rsplit(".") would chop real dotted names like "Report v1.2".
_KNOWN_TITLE_EXTENSIONS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".heic", ".svg",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".txt", ".md", ".rtf",
    ".csv", ".json", ".xml", ".html", ".htm", ".zip", ".rar", ".7z", ".tar", ".gz",
    ".mp3", ".wav", ".m4a", ".flac", ".mp4", ".mov", ".avi", ".mkv", ".epub", ".py",
}
_UNDERSCORES = re.compile(r"_{2,}")
_PUNCT_RE = re.compile(r"[\s_\-—–·•,，、.。/\\:：;；'\"“”‘’()（）\[\]【】{}<>《》]+")
# Edge punctuation stripped from a subject.  Brackets are NOT included here:
# a balanced pair such as "电子发票(普通发票)" must be kept intact.
_EDGE_PUNCT = re.compile(r"^[\s_\-—–·•,，、.。/\\:：;；]+|[\s_\-—–·•,，、.。/\\:：;；]+$")
_OPEN_BRACKETS = "([{（【《〈「『"
_CLOSE_BRACKETS = ")]}）】》〉」』"


def _strip_edge_punct(text: str) -> str:
    """Strip leading/trailing punctuation, dropping edge brackets ONLY when unpaired."""
    t = _EDGE_PUNCT.sub("", text)
    changed = True
    while changed and t:
        changed = False
        # a leading opening bracket with no matching close is dangling -> drop it
        cand = t.lstrip()
        if cand and cand[0] in _OPEN_BRACKETS and cand.count(cand[0]) > t.count(_matching_close(cand[0])):
            t = _EDGE_PUNCT.sub("", cand[1:])
            changed = True
            continue
        # a trailing closing bracket with no matching open is dangling -> drop it
        cand = t.rstrip()
        if cand and cand[-1] in _CLOSE_BRACKETS and cand.count(cand[-1]) > t.count(_matching_open(cand[-1])):
            t = _EDGE_PUNCT.sub("", cand[:-1])
            changed = True
            continue
    return t


def _matching_open(close: str) -> str:
    return {")": "(", "]": "[", "}": "{", "）": "（", "】": "【", "》": "《", "〉": "〈", "」": "「", "』": "『"}.get(close, close)


def _matching_close(open_ch: str) -> str:
    return {"(": ")", "[": "]", "{": "}", "（": "）", "【": "】", "《": "》", "〈": "〉", "「": "」", "『": "』"}.get(open_ch, open_ch)

# Key business fields are never removed by deduplication or length fitting.
KEY_FIELDS = {"document_number", "contract_number", "product_model", "version", "project"}
_NON_KEY_TEXT_FIELDS = {"document_type", "subject", "title", "organization", "date"}

# A single field segment (subject/title/organization/key token) longer than this
# is treated as a concatenation smell: a listing of many products/models forced
# into one part (e.g. 7 systems joined by "_" into one 60+ char segment).
MAX_SEGMENT_LEN = 60

_GENERIC_WORDS = {
    "产品", "文档", "文件", "报告", "合同", "扫描件", "资料", "附件", "正文", "内容",
    "材料", "通用", "图片", "图像", "副本", "拷贝", "新建", "未命名", "无标题",
    "测试", "测试文档", "示例", "示例文档", "样本", "样本文档", "临时", "临时文件",
    "待定", "未知", "其他", "杂项", "归档",
}
_DOC_TYPE_PREFIXES = (
    "产品", "企业", "公司", "单位", "普通", "通用", "项目", "年度", "季度", "月度",
    "正式", "标准", "电子", "综合", "日常", "一般",
)
_GENERIC_NAME_RE = re.compile(
    r"^(?:"
    r"img|dsc|dscn|dcim|pxl|screenshot|screen[ _-]?shot|scan|scanned|document|doc|file|"
    r"photo|image|picture|pic|mmexport|wx_camera_|微信图片|微信截图|图片|截图|扫描件|扫描|"
    r"新建|未命名|无标题|资料|副本|copy|untitled|new"
    r")[-_ ]?\d*$",
    re.IGNORECASE,
)
_RANDOM_ID_RE = re.compile(r"^[a-z]{1,3}[-_]?\d{2,10}$", re.IGNORECASE)
_HEX_RE = re.compile(r"^[0-9a-f]{12,}$", re.IGNORECASE)
_COPY_SUFFIX_RE = re.compile(r"(?:\s*\(\d+\)|[-_ ]?副本(?:\s*\d+)?|[-_ ]?copy(?:\s*\d+)?)$", re.IGNORECASE)
_CODE_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Za-z]{1,8}[-_/]?\d{2,}(?:[-_/][A-Za-z0-9]{1,8})*)(?![A-Za-z0-9])"
)
_VERSION_TOKEN_RE = re.compile(r"(?i)(?<![A-Za-z0-9])v\d+(?:\.\d+){0,3}(?![A-Za-z0-9])")
_CN_VERSION_RE = re.compile(r"第[一二三四五六七八九十\d]+版")


def split_name(name: str) -> tuple[str, str]:
    """Split into stem and extension, preserving compound suffixes (.tar.gz etc.)."""
    lower = name.lower()
    for cs in _FILE_COMPOUND_SUFFIXES:
        if lower.endswith(cs) and len(name) > len(cs):
            return name[: -len(cs)], name[-len(cs) :]
    if "." in name:
        stem, ext = name.rsplit(".", 1)
        if stem and ext:
            return stem, "." + ext
    return name, ""


def sanitize_component(text: str, *, max_len: int = 120, fallback: str = "file") -> str:
    """NFC + illegal/control char replacement + trailing dot/space strip + reserved names + length."""
    t = unicodedata.normalize("NFC", str(text or ""))
    chars: list[str] = []
    for ch in t:
        if ch in ILLEGAL_CHARS or ord(ch) < 32 or ord(ch) == 127:
            chars.append("_")
        else:
            chars.append(ch)
    t = _WS.sub(" ", "".join(chars)).strip()
    t = _UNDERSCORES.sub("_", t)
    t = t.strip(" ._")
    if not t:
        t = fallback
    head = t.split(".")[0].strip().upper()
    if head in _WINDOWS_RESERVED:
        t = "_" + t
    if len(t) > max_len:
        t = t[:max_len].rstrip(" .")
        if not t:
            t = fallback
    return t


def fit_filename(stem: str, extension: str, max_len: int) -> str:
    """Truncate the stem so stem+extension fits max_len characters; extension is preserved."""
    if max_len <= len(extension) + 1:
        max_len = len(extension) + 8
    allowed = max_len - len(extension)
    s = stem
    if len(s) > allowed:
        s = s[:allowed].rstrip(" ._")
    if not s:
        s = "file"
    return s + extension


def format_date(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    m = _DATE_RE.search(value.strip())
    if not m:
        return None
    try:
        return _dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return None


def _norm(text: Any) -> str:
    t = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return _PUNCT_RE.sub("", t)


def _remove_ci(text: str, needle: str) -> str:
    if not needle:
        return text
    return re.sub(re.escape(needle), " ", text, flags=re.IGNORECASE)


# document_type values that are pure containers/placeholders and carry no
# information as a filename prefix.  Distinct from _GENERIC_WORDS, which also
# lists real business types (合同/报告/发票) that must stay in the name.
_GENERIC_DOCUMENT_TYPES = {
    "图片", "图像", "照片", "截图", "屏幕截图", "视频", "音频",
    "其他", "其它", "未知", "待定", "杂项", "临时", "临时文件", "归档",
    "文件", "文档", "资料", "附件", "正文", "内容", "副本", "拷贝",
    "新建", "未命名", "无标题", "通用", "材料",
}


# Trailing words that are modifiers/adjectives rather than a noun: if removing
# a type word leaves one of these at the end, the noun head was chopped off.
_TRAILING_MODIFIERS = (
    "普通", "电子", "专用", "增值", "增值税", "一般", "普通电子", "普通发票",
    "卷票", "定额", "通用", "正式", "标准", "年度", "季度", "月度", "综合",
)


def _strip_leaves_incomplete(title: str, document_type: str) -> bool:
    """True when removing ``document_type`` from ``title`` would leave a broken remainder.

    Two observed shapes:
    - the type word is the trailing head noun -> remainder ends in a bare modifier
      ("北京增值税电子普通发票" -> "北京增值税电子普通");
    - the type word occurs more than once and stripping empties the brackets
      ("电子发票（普通发票）—…" -> "电子 (普通 )—…").
    """
    dn = _norm(document_type)
    if not dn:
        return False
    stripped = _remove_ci(title, document_type)
    if stripped == title:
        return False
    remainder = _strip_edge_punct(stripped).strip()
    rn = _norm(remainder)
    if not rn:
        return True
    # brackets left behind by the removal whose content is empty or only a bare
    # modifier ("电子 (普通 )" came from "电子发票(普通发票)")
    for m in re.finditer(r"\(([^()]*)\)", stripped):
        inner = _norm(m.group(1))
        if not inner or any(inner in _norm(x) for x in _TRAILING_MODIFIERS):
            return True
    tn = _norm(title)
    if tn.endswith(dn) and tn.count(dn) == 1:
        return any(rn.endswith(_norm(m)) for m in _TRAILING_MODIFIERS)
    return False


def _is_generic_document_type(value: str) -> bool:
    """True when a document_type is a contentless container/placeholder word."""
    t = unicodedata.normalize("NFKC", str(value or "")).strip()
    if not t:
        return True
    return _norm(t) in {_norm(w) for w in _GENERIC_DOCUMENT_TYPES}


def is_generic_stem(stem: str) -> bool:
    """True for meaningless / camera / copy / anonymised names that carry no business meaning."""
    raw = unicodedata.normalize("NFKC", str(stem or "")).strip()
    if not raw:
        return True
    t = _COPY_SUFFIX_RE.sub("", raw).strip(" ._-()（）")
    if not t:
        return True
    low = t.casefold()
    core = _norm(t)
    if not core:
        return True
    if re.fullmatch(r"[\d\s._-]+", t):
        return True
    if _HEX_RE.match(core) or re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", low):
        return True
    if _GENERIC_NAME_RE.match(t):
        return True
    if _RANDOM_ID_RE.match(t) and len(t) <= 8:
        return True
    if "微信图片" in t or "screenshot" in low or "屏幕截图" in t:
        return True
    return False


def extract_key_tokens(
    profile: dict[str, Any] | None,
    original_stem: str = "",
    title: str = "",
) -> list[str]:
    """Business-critical tokens that a suggested name must not lose.

    Explicit profile identifiers / models / version are always included.  Code
    patterns are only mined from a meaningful original stem or title, never
    from generic anonymous names like d0002.
    """
    tokens: list[str] = []

    def add(value: Any) -> None:
        if not isinstance(value, str):
            return
        raw = value.strip()
        if not raw:
            return
        safe = sanitize_component(raw, max_len=48, fallback="")
        if not safe:
            return
        ns = _norm(safe)
        if len(ns) < 3:
            return
        if any(_norm(x) == ns for x in tokens):
            return
        tokens.append(safe)

    p = profile or {}
    ids = p.get("identifiers") or {}
    add(ids.get("contract_number"))
    add(ids.get("document_number"))
    ents = p.get("entities") or {}
    model_tokens = [m for m in (ents.get("models") or []) if isinstance(m, str) and m.strip()]
    for m in model_tokens:
        add(m)
    # ``entities.products`` is normally a portfolio/listing (e.g. a bid response
    # covering 7 systems) rather than a single unique identifier.  Treating every
    # product as a mandatory key token bloats the name (observed: 7 products +
    # number forced into a 120-char cap, pushing the subject/date out).  Keep a
    # single representative product token, and only when there is no explicit
    # model identifier to carry the identity.
    if not model_tokens:
        for prod in ents.get("products") or []:
            s = str(prod or "")
            if re.search(r"\d", s) and re.search(r"[A-Za-z]", s):
                add(s)
                break
    add(p.get("version"))

    sources: list[str] = []
    if original_stem and not is_generic_stem(original_stem):
        sources.append(original_stem)
    if title and not is_generic_stem(str(title)):
        sources.append(str(title))
    for source in sources:
        for m in _CODE_TOKEN_RE.finditer(source):
            add(m.group(1))
        for m in _VERSION_TOKEN_RE.finditer(source):
            add(m.group(0))
        for m in _CN_VERSION_RE.finditer(source):
            add(m.group(0))
    # Remove tokens that are only a date representation.
    return [t for t in tokens if not _DATE_RE.fullmatch(t.strip())]


def derive_subject(
    title: str | None,
    document_type: str | None,
    date: str | None,
    organizations: list[str] | None = None,
) -> str | None:
    """Extract the subject from a title by removing embedded type/date/org."""
    if not isinstance(title, str) or not title.strip():
        return None
    t = unicodedata.normalize("NFKC", title).strip()
    # A title that carries a file extension (e.g. "…10.41.47.png") must not leak it
    # into the subject, or the final name ends up with a doubled ".png.png".
    _stem, _ext = split_name(t)
    if _ext and _ext.lower() in _KNOWN_TITLE_EXTENSIONS:
        t = _stem
    t = _DATE_ANY_RE.sub(" ", t)
    if isinstance(document_type, str) and document_type.strip():
        dt_clean = document_type.strip()
        # Stripping a type word is only safe when the remainder still reads as a
        # noun phrase.  When the type word is the trailing head noun of the title
        # ("北京增值税电子普通发票" -> "北京增值税电子普通"), the remainder ends in a
        # bare modifier and is incomplete, so the title is kept intact instead.
        if _strip_leaves_incomplete(t, dt_clean):
            pass
        else:
            t = _remove_ci(t, dt_clean)
    for org in organizations or []:
        if isinstance(org, str) and len(org.strip()) >= 3:
            t = _remove_ci(t, org.strip())
    t = _strip_edge_punct(t)
    t = _WS.sub(" ", t).strip()
    t = t.strip(" ._-")
    if not t:
        return None
    tn = _norm(t)
    if len(tn) < 2:
        return None
    if _norm(document_type) and tn == _norm(document_type):
        return None
    if tn in {_norm(w) for w in _GENERIC_WORDS}:
        return None
    if date and tn == _norm(date):
        return None
    return t


def field_values(profile: dict[str, Any] | None, original_name: str) -> dict[str, str | None]:
    """Extract whitelist field values from the profile; missing values stay None."""
    stem, _ext = split_name(original_name)
    values: dict[str, str | None] = {
        "date": None,
        "document_type": None,
        "title": None,
        "subject": None,
        "organization": None,
        "document_number": None,
        "contract_number": None,
        "project": None,
        "product_model": None,
        "version": None,
        "original_name": stem,
    }
    if not profile:
        return values
    dates = profile.get("dates") or {}
    # Prefer the signing date for contracts, then the issue date. Never mtime.
    values["date"] = format_date(dates.get("signed_date")) or format_date(dates.get("issue_date"))
    dt = profile.get("document_type")
    values["document_type"] = dt.strip() if isinstance(dt, str) and dt.strip() else None
    title = profile.get("title")
    values["title"] = title.strip() if isinstance(title, str) and title.strip() else None
    ents = profile.get("entities") or {}
    orgs = [o.strip() for o in (ents.get("organizations") or []) if isinstance(o, str) and o.strip()]
    values["organization"] = orgs[0] if orgs else None
    ids = profile.get("identifiers") or {}
    num = ids.get("contract_number") or ids.get("document_number")
    values["document_number"] = num.strip() if isinstance(num, str) and num.strip() else None
    cnum = ids.get("contract_number")
    values["contract_number"] = cnum.strip() if isinstance(cnum, str) and cnum.strip() else None
    projects = ents.get("projects") or []
    prj = projects[0].strip() if projects and isinstance(projects[0], str) and projects[0].strip() else None
    values["project"] = prj
    models = ents.get("models") or []
    products = ents.get("products") or []
    pm = (models[0] if models else None) or (products[0] if products else None)
    values["product_model"] = pm.strip() if isinstance(pm, str) and pm.strip() else None
    ver = profile.get("version")
    values["version"] = ver.strip() if isinstance(ver, str) and ver.strip() else None
    values["subject"] = derive_subject(values["title"], values["document_type"], values["date"], orgs)
    return values


def has_sufficient_content_evidence(profile: dict[str, Any] | None) -> bool:
    """Renaming requires evidence from content/OCR/user confirmation, never metadata alone."""
    if not profile:
        return False
    basis = str(profile.get("basis") or "")
    if basis == "METADATA":
        return False
    for ev in profile.get("evidence") or []:
        if isinstance(ev, dict) and str(ev.get("source") or "") in ("TEXT_SEGMENT", "OCR", "USER_CONFIRMATION"):
            return True
    return False


def _folder_segments(folder: str | None) -> list[str]:
    return [s for s in str(folder or "").replace("\\", "/").split("/") if s.strip()]


def _dedupe_parts(
    parts: list[tuple[str, str]],
    folder_segments: list[str],
    removed: list[dict[str, Any]],
) -> list[tuple[str, str, str]]:
    """Remove redundant fields: folder duplicates first, then cross-field duplicates."""
    result: list[tuple[str, str, str]] = []
    folder_norms = [(fs, _norm(fs)) for fs in folder_segments]
    for field, raw in parts:
        val = sanitize_component(str(raw or ""), max_len=120, fallback="")
        if not val:
            continue
        nv = _norm(val)
        if not nv:
            continue
        is_key = field in KEY_FIELDS
        if not is_key:
            hit = next((fs for fs, nf in folder_norms if nf and (nv == nf or (len(nv) >= 2 and nv in nf))), None)
            if hit is not None:
                removed.append({"field": field, "value": val, "reason": "folder_duplicate", "against": hit})
                continue
        skip = False
        kept: list[tuple[str, str, str]] = []
        for rf, rv, rn in result:
            r_is_key = rf in KEY_FIELDS
            if nv == rn:
                if is_key and not r_is_key:
                    removed.append({"field": rf, "value": rv, "reason": "semantic_duplicate", "against": val})
                    continue
                removed.append({"field": field, "value": val, "reason": "semantic_duplicate", "against": rv})
                skip = True
                break
            if len(nv) >= 2 and nv in rn:
                if is_key and not r_is_key:
                    # Key field (version/number/model) is embedded in a longer title/subject:
                    # keep the key field and strip only the duplicate substring from the text.
                    trimmed = _remove_ci(rv, val).strip(" ._-·,，、|_｜:：")
                    if trimmed and _norm(trimmed) != rn:
                        removed.append({"field": rf, "value": rv, "reason": "semantic_duplicate_trimmed", "against": val})
                        kept.append((rf, trimmed, _norm(trimmed)))
                    else:
                        removed.append({"field": rf, "value": rv, "reason": "semantic_duplicate", "against": val})
                    continue
                removed.append({"field": field, "value": val, "reason": "semantic_duplicate", "against": rv})
                skip = True
                break
            if len(rn) >= 2 and rn in nv:
                if r_is_key or is_key:
                    removed.append({"field": field, "value": val, "reason": "semantic_duplicate", "against": rv})
                    skip = True
                    break
                # existing shorter non-key value is subsumed by the longer new value
                removed.append({"field": rf, "value": rv, "reason": "semantic_duplicate", "against": val})
                continue
            kept.append((rf, rv, rn))
        if skip:
            continue
        result = kept + [(field, val, nv)]
    return result


# A document often lists many device models (a contract naming 18 models, a bid
# covering 7 systems).  Only a bounded number of explicit model tokens may be
# treated as mandatory "critical" identifiers, otherwise every model is forced
# into the filename and the 120-char cap evicts the subject/date.
MAX_CRITICAL_MODEL_TOKENS = 1


def _critical_key_tokens(profile: dict[str, Any] | None, key_tokens: list[str]) -> list[str]:
    """Business-critical identifiers: project/contract numbers, models, versions."""
    p = profile or {}
    ids = p.get("identifiers") or {}
    ents = p.get("entities") or {}
    models = [m for m in (ents.get("models") or []) if isinstance(m, str) and m.strip()]
    raw = [
        ids.get("project_number"),
        ids.get("contract_number"),
        ids.get("document_number"),
        p.get("version"),
        *models[:MAX_CRITICAL_MODEL_TOKENS],
    ]
    out: list[str] = []
    for val in raw:
        if val and str(val) not in out:
            out.append(str(val))
    for tok in key_tokens:
        if (
            _CODE_TOKEN_RE.fullmatch(tok)
            or _VERSION_TOKEN_RE.fullmatch(tok)
            or _CN_VERSION_RE.fullmatch(tok)
        ) and tok not in out:
            out.append(tok)
    return out


# Upper bound on how many key tokens may be appended after the template parts.
# Keeps a multi-item product listing (e.g. a bid covering 7 systems) from
# turning a short subject into a 120-char concatenation.
MAX_APPENDED_KEY_TOKENS = 2


def _append_missing_tokens(parts: list[tuple[str, str, str]], key_tokens: list[str]) -> list[str]:
    added: list[str] = []
    stem_norm = _norm("".join(v for _, v, _ in parts))
    for tok in key_tokens:
        if len(added) >= MAX_APPENDED_KEY_TOKENS:
            break
        nt = _norm(tok)
        if nt and nt not in stem_norm:
            safe = sanitize_component(tok, max_len=48, fallback="")
            if safe:
                parts.append(("key_token", safe, _norm(safe)))
                stem_norm += _norm(safe)
                added.append(safe)
    return added


def _render_within_limit(
    parts: list[tuple[str, str, str]],
    separator: str,
    allowed_stem: int,
    removed: list[dict[str, Any]],
) -> list[tuple[str, str, str]]:
    """Shorten/fit the stem without dropping key fields or the extension."""
    parts = list(parts)
    while parts:
        joined = separator.join(v for _, v, _ in parts)
        if len(joined) <= allowed_stem:
            break
        overflow = len(joined) - allowed_stem
        text_idx = [i for i, (f, _v, _n) in enumerate(parts) if f in ("subject", "title")]
        if text_idx:
            i = max(text_idx, key=lambda idx: len(parts[idx][1]))
            f, v, n = parts[i]
            new_len = len(v) - overflow
            if new_len >= 2:
                trimmed = v[:new_len].rstrip(" ._-·,，、")
                if trimmed:
                    parts[i] = (f, trimmed, _norm(trimmed))
                    continue
            removed.append({"field": f, "value": v, "reason": "length_trim"})
            parts.pop(i)
            continue
        droppable = [
            i for i, (f, _v, _n) in enumerate(parts) if f not in KEY_FIELDS and f not in ("document_type", "key_token")
        ]
        if droppable:
            i = droppable[-1]
            removed.append({"field": parts[i][0], "value": parts[i][1], "reason": "length_trim"})
            parts.pop(i)
            continue
        break
    return parts


def evaluate_name_quality(
    name: str,
    *,
    original_name: str | None = None,
    profile: dict[str, Any] | None = None,
    folder: str = "",
    key_tokens: list[str] | None = None,
    max_len: int = 120,
) -> dict[str, Any]:
    """Deterministic quality report for a filename (0-100, no opaque confidence).

    Metrics map directly to the V1.1 acceptance gates: legality, extension
    preservation, semantic duplicate count, folder duplication, key-token
    retention and human readability.
    """
    raw = str(name or "")
    orig_stem = split_name(original_name or raw)[0]
    orig_ext = split_name(original_name or raw)[1]
    stem, ext = split_name(raw)
    illegal = any(ch in ILLEGAL_CHARS or ord(ch) < 32 or ord(ch) == 127 for ch in raw)
    extension_preserved = (original_name is None) or (ext.casefold() == orig_ext.casefold()) or (orig_ext == "" and ext == "")
    # Split on field separators only: spaces inside titles/models ("ChatGPT 3.5", "GPT Image 2")
    # belong to one semantic unit, not separate duplicated fields.
    parts = [p for p in re.split(r"[_·\u00b7]+", stem) if p.strip()]
    norm_parts = [_norm(p) for p in parts]

    def _semantic_unit(norm: str) -> bool:
        return len(norm) >= 2 and bool(re.search(r"[\w\u4e00-\u9fff]", norm, re.UNICODE))

    def _is_semantic_duplicate(a: str, b: str) -> bool:
        if not (_semantic_unit(a) and _semantic_unit(b)):
            return False
        if a == b:
            return True
        short, long = (a, b) if len(a) <= len(b) else (b, a)
        if len(short) < 2:
            return False
        # Repeated identical words within one segment (e.g. 合同/合同:合同 -> 合同合同合同)
        if long.count(short) >= 2:
            return True
        if len(short) < 4 or len(short) / len(long) < 0.6:
            return False
        # Identifier prefix + numeric/suffix model (e.g. GPT / GPT-4o) are distinct key tokens.
        if long.startswith(short) and re.match(r"^(?:\d|[a-z]*\d)", long[len(short):], re.IGNORECASE):
            return False
        return short in long

    duplicates: list[list[str]] = []
    for i in range(len(parts)):
        for j in range(i + 1, len(parts)):
            if _is_semantic_duplicate(norm_parts[i], norm_parts[j]):
                duplicates.append([parts[i], parts[j]])
    folder_dups: list[list[str]] = []
    for p, np in zip(parts, norm_parts):
        for fs in _folder_segments(folder):
            nf = _norm(fs)
            if nf and np and (np == nf or (len(np) >= 2 and np in nf)):
                folder_dups.append([p, fs])
                break
    tokens = key_tokens if key_tokens is not None else extract_key_tokens(profile or {}, orig_stem, str((profile or {}).get("title") or ""))
    stem_norm = _norm(stem)
    missing_tokens = [t for t in tokens if _norm(t) and _norm(t) not in stem_norm]
    doc_type = str((profile or {}).get("document_type") or "")
    has_doc_type = _doc_type_present(doc_type, stem_norm)
    generic = is_generic_stem(stem)
    meaningful = [
        p for p in parts
        if len(_norm(p)) >= 2 and not is_generic_stem(p) and not re.fullmatch(r"[\d.\-_]+", p)
    ]
    issues: list[str] = []
    score = 100
    if not raw.strip():
        score = 0
        issues.append("EMPTY")
    if illegal:
        score -= 100
        issues.append("ILLEGAL_CHARACTERS")
    if not extension_preserved:
        score -= 100
        issues.append("EXTENSION_CHANGED")
    if len(raw) > max_len:
        score -= 20
        issues.append("TOO_LONG")
    if generic:
        score -= 55
        issues.append("GENERIC_NAME")
    if duplicates:
        score -= 25 * len(duplicates)
        issues.append("SEMANTIC_DUPLICATE")
    if folder_dups:
        score -= 15 * len(folder_dups)
        issues.append("FOLDER_DUPLICATE")
    if len(_norm(stem)) < 2:
        score -= 30
        issues.append("TOO_SHORT")
    if missing_tokens:
        score -= 20 * len(missing_tokens)
        issues.append("KEY_TOKEN_MISSING")
    if doc_type and not has_doc_type:
        score -= 10
        issues.append("DOCUMENT_TYPE_MISSING")
    if len(parts) > 6:
        score -= 10
        issues.append("TOO_MANY_SEGMENTS")
    longest_segment = max((len(p) for p in parts), default=0)
    if longest_segment > MAX_SEGMENT_LEN:
        score -= 15
        issues.append("SEGMENT_TOO_LONG")
    if not meaningful:
        score -= 25
        issues.append("NOT_READABLE")
    if re.search(r"_{2,}", stem) or stem != stem.strip(" ._"):
        score -= 10
        issues.append("FORMATTING")
    score = max(0, min(100, score))
    readable = (
        bool(meaningful)
        and not generic
        and not illegal
        and len(parts) <= 6
        and longest_segment <= MAX_SEGMENT_LEN
        and len(_norm(stem)) >= 4
        and len(raw) <= max_len
    )
    return {
        "score": score,
        "legal": not illegal,
        "extension_preserved": extension_preserved,
        "semantic_duplicate_count": len(duplicates),
        "duplicates": duplicates,
        "folder_duplicate": len(folder_dups),
        "folder_duplicates": folder_dups,
        "key_tokens_preserved": not missing_tokens,
        "key_tokens_missing": missing_tokens,
        "has_document_type": has_doc_type,
        "generic": generic,
        "readable": readable,
        "meaningful_segments": len(meaningful),
        "length": len(raw),
        "longest_segment": longest_segment,
        "issues": issues,
    }


def assess_original_name(
    original_name: str,
    profile: dict[str, Any] | None,
    *,
    folder: str = "",
    max_len: int = 120,
) -> dict[str, Any]:
    """Judge whether the original filename is already standard enough to keep."""
    stem, _ext = split_name(original_name)
    key_tokens = extract_key_tokens(profile, stem, str((profile or {}).get("title") or ""))
    q = evaluate_name_quality(original_name, original_name=original_name, profile=profile, folder=folder, key_tokens=key_tokens, max_len=max_len)
    doc_type = str((profile or {}).get("document_type") or "")
    dates = (profile or {}).get("dates") or {}
    date = format_date(dates.get("signed_date")) or format_date(dates.get("issue_date"))
    stem_norm = _norm(stem)
    has_type = _doc_type_present(doc_type, stem_norm)
    has_date = bool(date and _norm(date) in stem_norm)
    has_date_like = bool(_DATE_ANY_RE.search(stem))
    standard = (
        not q["generic"]
        and q["readable"]
        and q["legal"]
        and q["semantic_duplicate_count"] == 0
        and q["folder_duplicate"] == 0
        and not q["key_tokens_missing"]
        and q["length"] <= max_len
        and (has_type if doc_type else q["meaningful_segments"] >= 1)
    )
    return {
        **q,
        "standard": standard,
        "has_document_type": has_type,
        "has_date": has_date or has_date_like,
        "key_tokens": key_tokens,
    }


def _doc_type_core(doc_type: str) -> str:
    n = _norm(doc_type)
    for prefix in _DOC_TYPE_PREFIXES:
        pn = _norm(prefix)
        if pn and n.startswith(pn) and len(n) > len(pn) + 1:
            n = n[len(pn):]
            break
    return n


def _doc_type_present(doc_type: str | None, stem_norm: str) -> bool:
    """True when the document type (or its core word) already appears in the stem."""
    if not doc_type or not stem_norm:
        return False
    n = _norm(doc_type)
    if not n:
        return False
    if n in stem_norm:
        return True
    core = _doc_type_core(doc_type)
    return len(core) >= 2 and core in stem_norm


def _field_evidence(profile: dict[str, Any] | None, fields: list[str]) -> dict[str, list[dict[str, Any]]]:
    if not profile:
        return {}
    evs = [e for e in (profile.get("evidence") or []) if isinstance(e, dict)]
    aliases = {
        "subject": ("title", "subject"),
        "title": ("title", "subject"),
        "document_type": ("document_type",),
        "date": ("dates.issue_date", "dates.signed_date", "dates.expiry_date", "date"),
        "organization": ("entities.organizations", "organization"),
        "document_number": ("identifiers.document_number", "identifiers.contract_number", "document_number"),
        "contract_number": ("identifiers.contract_number", "identifiers.document_number", "contract_number"),
        "product_model": ("entities.models", "entities.products", "product_model"),
        "version": ("version",),
        "project": ("entities.projects", "project"),
    }
    out: dict[str, list[dict[str, Any]]] = {}
    wanted = list(dict.fromkeys(fields))
    for f in wanted:
        names = aliases.get(f, (f,))
        hits = []
        for ev in evs:
            ef = str(ev.get("field") or "")
            if ef in names or any(ef.startswith(n + ".") or n.startswith(ef + ".") for n in names):
                hits.append(
                    {
                        "field": ef,
                        "source": ev.get("source"),
                        "source_ref": ev.get("source_ref"),
                        "quote": ev.get("quote"),
                        "locator": ev.get("locator"),
                    }
                )
        if hits:
            out[f] = hits[:3]
    return out


def _evidence_sources(profile: dict[str, Any] | None) -> list[str]:
    if not profile:
        return []
    return list(dict.fromkeys(str(e.get("source")) for e in (profile.get("evidence") or []) if isinstance(e, dict) and e.get("source")))


def suggest_base_name(
    *,
    original_name: str,
    profile: dict[str, Any] | None,
    policy: dict[str, Any],
    file_rec: dict[str, Any] | None = None,
    folder: str = "",
) -> dict[str, Any]:
    """Render one candidate filename (no collision handling yet)."""
    file_rec = file_rec or {"original_name": original_name, "detected_type": None}
    templates = policy.get("templates") or {}
    limits = policy.get("limits") or {}
    max_len = int(limits.get("max_component_length", 120))
    template_key = select_template_key(policy, profile, file_rec)
    template = list(templates.get(template_key) or ["original_name"])
    values = field_values(profile, original_name)
    orig_stem, extension = split_name(original_name)
    key_tokens = extract_key_tokens(profile, orig_stem, str((profile or {}).get("title") or ""))
    removed: list[dict[str, Any]] = []
    reason_codes: list[str] = []

    why_sources = _evidence_sources(profile)
    fields_ev = _field_evidence(profile, template)

    def original_result(code: str, text: str, *, fallback: bool = False) -> dict[str, Any]:
        stem_safe = sanitize_component(orig_stem, max_len=max_len, fallback=(orig_stem or "file"))
        final = fit_filename(stem_safe, extension, max_len)
        stem_final = final[: len(final) - len(extension)] if extension else final
        q = evaluate_name_quality(final, original_name=original_name, profile=profile, folder=folder, key_tokens=key_tokens, max_len=max_len)
        return {
            "template": template_key if template_key != "original" else "original",
            "template_fields": template,
            "fields_used": ["original_name"],
            "field_values": values,
            "parts": [stem_final],
            "stem": stem_final,
            "extension": extension,
            "name": final,
            "base_name": final,
            "fallback": fallback,
            "kept_original": True,
            "strategy": "keep_original",
            "reason_codes": [code, *reason_codes],
            "reason_text": text,
            "field_evidence": fields_ev,
            "evidence_sources": why_sources,
            "quality": q,
            "original_quality": q,
            "dedup_removed": removed,
            "key_tokens": key_tokens,
            "key_tokens_added": [],
            "subject": values.get("subject"),
            "evidence_sufficient": has_sufficient_content_evidence(profile),
        }

    # 1) No profile / metadata-only / code/archive/unknown -> keep original name.
    if not profile:
        return original_result("KEEP_ORIGINAL_NO_PROFILE", "缺少语义画像，按原名保留。", fallback=True)
    if template_key == "original":
        return original_result("KEEP_ORIGINAL_ORIGINAL_TEMPLATE", "文件类型按原名保留（模板 original）。")
    if not has_sufficient_content_evidence(profile):
        return original_result("KEEP_ORIGINAL_EVIDENCE_INSUFFICIENT", "证据不足（仅元数据或缺少正文/OCR 证据），保留原文件名。")

    # 2) Render template parts with semantic + folder deduplication.
    parts: list[tuple[str, str]] = []
    missing_fields: list[str] = []
    for f in template:
        if f == "original_name":
            continue
        v = values.get(f)
        if f == "document_type" and v and _is_generic_document_type(v):
            # A generic type word ("图片", "其他", "文档"...) carries no information;
            # it must not become a fixed prefix on every name (observed: 45/72
            # screenshot names prefixed "图片_").  Treat it as absent instead.
            missing_fields.append(f)
            continue
        if v:
            parts.append((f, v))
        else:
            missing_fields.append(f)
    if missing_fields:
        reason_codes.append("MISSING_FIELDS_OMITTED")
    if not parts:
        return original_result("KEEP_ORIGINAL_NO_FIELDS", "画像缺少可用命名字段，保留原文件名。", fallback=True)

    folder_segments = _folder_segments(folder)
    deduped = _dedupe_parts(parts, folder_segments, removed)
    if not deduped:
        return original_result("KEEP_ORIGINAL_ALL_DEDUPED", "模板字段均与目录或彼此重复，保留原文件名。", fallback=True)
    critical_tokens = _critical_key_tokens(profile, key_tokens)
    added_tokens = _append_missing_tokens(deduped, key_tokens)

    separator = policy.get("separator", "_")
    allowed_stem = max(1, max_len - len(extension))
    fitted = _render_within_limit(deduped, separator, allowed_stem, removed)
    # If length fitting dropped a critical identifier, prepend it so trimming sacrifices
    # ordinary subject words instead of a version / contract number / product model.
    fitted_norm = _norm(separator.join(v for _, v, _ in fitted))
    missing_critical = [t for t in critical_tokens if _norm(t) and _norm(t) not in fitted_norm]
    if missing_critical:
        front = [("key_token", t, _norm(t)) for t in missing_critical]
        fitted = _render_within_limit(front + fitted, separator, allowed_stem, removed)
        added_tokens = list(dict.fromkeys([*added_tokens, *missing_critical]))
    raw_stem = separator.join(v for _, v, _ in fitted)
    stem = sanitize_component(raw_stem, max_len=allowed_stem, fallback=(values["original_name"] or "file"))
    final = fit_filename(stem, extension, max_len)
    stem_final = final[: len(final) - len(extension)] if extension else final
    used_fields = list(dict.fromkeys([f for f, _, _ in fitted if f != "key_token"]))
    if added_tokens:
        used_fields.append("key_token")

    original_assessment = assess_original_name(original_name, profile, folder=folder, max_len=max_len)
    suggested_q = evaluate_name_quality(final, original_name=original_name, profile=profile, folder=folder, key_tokens=key_tokens, max_len=max_len)

    if removed:
        for r in removed:
            reason_codes.append(f"DEDUP_{r['reason'].upper()}:{r['field']}")
        uniq = []
        for r in removed:
            txt = f"{r['field']}=「{r['value']}」"
            if txt not in uniq:
                uniq.append(txt)
        reason_codes = list(dict.fromkeys(reason_codes))
        reason_text_dedup = "去除重复字段：" + "、".join(uniq)
    else:
        reason_text_dedup = ""
    reason_parts: list[str] = []
    if reason_text_dedup:
        reason_parts.append(reason_text_dedup)
    if added_tokens:
        reason_codes.append("KEY_TOKENS_PRESERVED")
        reason_parts.append("保留关键信息：" + "、".join(added_tokens))

    # 3) Original-name preference: already standard and not worse than suggestion.
    if (
        original_assessment["standard"]
        and original_assessment["score"] >= suggested_q["score"]
        and not suggested_q["key_tokens_missing"]
    ):
        txt = "原名已足够规范（语义清晰、无重复、关键信息完整），按原名优先策略保留。"
        if reason_parts:
            txt += " " + "；".join(reason_parts) + "。"
        res = original_result("KEEP_ORIGINAL_ALREADY_STANDARD", txt)
        res["template"] = template_key
        res["template_fields"] = template
        res["original_quality"] = original_assessment
        res["suggested_candidate"] = final
        res["suggested_template"] = template_key
        res["suggested_quality"] = suggested_q
        return res

    if not original_assessment["standard"]:
        if original_assessment["generic"]:
            reason_codes.append("GENERIC_ORIGINAL_REPLACED")
            reason_parts.append("原文件名为无意义名称，使用语义字段重命名")
        else:
            reason_codes.append("ORIGINAL_IMPROVED")
            reason_parts.append("原名缺少类型/关键信息或存在重复，使用更规范的语义命名")

    primary = "; ".join(reason_parts) if reason_parts else "按模板字段生成规范名称"
    reason_text = f"按模板「{template_key}」生成：{primary}。"
    if used_fields:
        reason_text += " 采用字段：" + "、".join(used_fields) + "。"
    if not reason_codes:
        reason_codes.append("TEMPLATE_RENDERED")

    return {
        "template": template_key,
        "template_fields": template,
        "fields_used": used_fields,
        "field_values": values,
        "parts": [v for _, v, _ in fitted],
        "stem": stem_final,
        "extension": extension,
        "name": final,
        "base_name": final,
        "fallback": False,
        "kept_original": False,
        "strategy": "suggested",
        "reason_codes": list(dict.fromkeys(reason_codes)),
        "reason_text": reason_text,
        "field_evidence": _field_evidence(profile, [*used_fields, "subject", "document_type"]),
        "evidence_sources": why_sources,
        "quality": suggested_q,
        "original_quality": original_assessment,
        "dedup_removed": removed,
        "key_tokens": key_tokens,
        "key_tokens_added": added_tokens,
        "subject": values.get("subject"),
        "evidence_sufficient": True,
    }


def collision_key(name: str) -> str:
    return unicodedata.normalize("NFKC", name).casefold()


def _sanitize_user_override(name: str, original_name: str, max_len: int) -> tuple[str, str]:
    """User name override: preserve the original extension if none was supplied."""
    raw = unicodedata.normalize("NFC", str(name or "").strip())
    if not raw:
        return sanitize_component(split_name(original_name)[0], max_len=max_len), split_name(original_name)[1]
    if "/" in raw or "\\" in raw:
        raw = raw.replace("/", "_").replace("\\", "_")
    stem_raw, ext_raw = split_name(raw)
    orig_stem, orig_ext = split_name(original_name)
    if not ext_raw:
        ext = orig_ext
        stem = sanitize_component(raw, max_len=max_len)
    else:
        ext = "".join("_" if ch in ILLEGAL_CHARS or ord(ch) < 32 else ch for ch in ext_raw)
        stem = sanitize_component(stem_raw, max_len=max_len)
    final = fit_filename(stem, ext, max_len)
    stem_final = final[: len(final) - len(ext)] if ext else final
    return stem_final, ext


def resolve_names(
    entries: list[dict[str, Any]],
    *,
    policy: dict[str, Any],
    max_component_length: int | None = None,
    max_path_length: int | None = None,
) -> list[dict[str, Any]]:
    """Compute final names with deterministic, preview-stable collision handling.

    Each entry: {file_id, relative_path, original_name, profile, folder, override_name?}
    Sorted groups use (relative_path, file_id); first keeps its name, later ones get _02...
    User overrides are never silently renamed: collisions involving overrides are conflicts.
    """
    limits = policy.get("limits") or {}
    comp_limit = int(max_component_length or limits.get("max_component_length", 120))
    path_limit = int(max_path_length or limits.get("max_path_length", 240))
    out: list[dict[str, Any]] = []
    for e in entries:
        folder = str(e.get("folder") or "")
        allowed = comp_limit
        if folder:
            allowed = max(12, min(comp_limit, path_limit - len(folder) - 1))
        override = e.get("override_name")
        profile = e.get("profile")
        if override:
            stem, ext = _sanitize_user_override(str(override), e["original_name"], allowed)
            name = fit_filename(stem, ext, allowed)
            q = evaluate_name_quality(name, original_name=e["original_name"], profile=profile, folder=folder, max_len=allowed)
            res = {
                "template": "user_override",
                "template_fields": [],
                "fields_used": [],
                "field_values": {},
                "parts": [override],
                "stem": stem,
                "extension": ext,
                "name": name,
                "base_name": name,
                "fallback": False,
                "kept_original": False,
                "strategy": "user_override",
                "reason_codes": ["USER_OVERRIDE"],
                "reason_text": "用户手动命名优先于自动建议。",
                "field_evidence": {},
                "evidence_sources": [],
                "quality": q,
                "original_quality": q,
                "dedup_removed": [],
                "key_tokens": [],
                "key_tokens_added": [],
                "subject": None,
                "evidence_sufficient": has_sufficient_content_evidence(profile),
                "override": True,
            }
        else:
            res = suggest_base_name(
                original_name=e["original_name"],
                profile=profile,
                policy=policy,
                file_rec=e.get("file_rec"),
                folder=folder,
            )
            # respect the path budget (long folder -> shorter allowed name)
            if len(res["name"]) > allowed:
                stem2, ext2 = res["stem"], res["extension"]
                fitted = fit_filename(stem2, ext2, allowed)
                res["stem"] = fitted[: len(fitted) - len(ext2)] if ext2 else fitted
                res["name"] = fitted
                res["reason_codes"] = list(dict.fromkeys([*res["reason_codes"], "LENGTH_FIT"]))
            res["base_name"] = res["name"]
            res["override"] = False
        res["file_id"] = e["file_id"]
        res["relative_path"] = e["relative_path"]
        res["folder"] = folder
        res["collision"] = False
        res["renamed"] = False
        res["conflict"] = False
        res["conflict_reason"] = None
        res["collision_group_size"] = 1
        res["_allowed"] = allowed
        res["_original_name"] = e["original_name"]
        res["_profile"] = profile
        out.append(res)

    groups: dict[str, list[dict[str, Any]]] = {}
    for r in out:
        groups.setdefault(collision_key(r["name"]), []).append(r)

    used: set[str] = set(groups.keys())
    for key, group in groups.items():
        if len(group) <= 1:
            continue
        for r in group:
            r["collision"] = True
            r["collision_group_size"] = len(group)
        if any(r["override"] for r in group):
            for r in group:
                r["conflict"] = True
                r["conflict_reason"] = "NAME_CONFLICT_USER_OVERRIDE"
            continue
        group.sort(key=lambda r: (r["relative_path"], r["file_id"]))
        for idx, r in enumerate(group):
            if idx == 0:
                continue
            stem, ext = r["stem"], r["extension"]
            n = 2
            while True:
                candidate = fit_filename(f"{stem}_{n:02d}", ext, r["_allowed"])
                ck = collision_key(candidate)
                if ck not in used:
                    used.add(ck)
                    r["name"] = candidate
                    r["stem"] = candidate[: len(candidate) - len(ext)] if ext else candidate
                    r["renamed"] = True
                    break
                n += 1
    for r in out:
        r["quality"] = evaluate_name_quality(
            r["name"],
            original_name=r["_original_name"],
            profile=r["_profile"],
            folder=r["folder"],
            key_tokens=r.get("key_tokens"),
            max_len=r["_allowed"],
        )
        for hidden in ("_allowed", "_original_name", "_profile"):
            r.pop(hidden, None)
    return out


def category_paths(taxonomy: dict[str, Any], *, max_component_len: int = 60) -> dict[str, str]:
    """Map category_id -> sanitized folder path ('Parents/Child')."""
    by_id = {c["category_id"]: c for c in taxonomy.get("categories", [])}
    paths: dict[str, str] = {}

    def build(cid: str, trail: set[str]) -> str:
        if cid in paths:
            return paths[cid]
        node = by_id[cid]
        name = sanitize_component(str(node.get("name", "")), max_len=max_component_len, fallback=cid)
        parent = node.get("parent_id")
        if parent and parent in by_id and parent not in trail:
            p = build(parent, trail | {cid})
            path = f"{p}/{name}"
        else:
            path = name
        paths[cid] = path
        return path

    for cid in by_id:
        build(cid, set())
    return paths


def compute_task_names(
    *,
    files: list[dict[str, Any]],
    profiles: dict[str, dict[str, Any] | None],
    decisions: list[dict[str, Any]],
    taxonomy: dict[str, Any],
    policy: dict[str, Any],
) -> dict[str, dict[str, Any]]:
    """Name preview for all decisions that have a category (used by classify & plan)."""
    files_by_id = {f["id"]: f for f in files}
    paths = category_paths(taxonomy)
    entries: list[dict[str, Any]] = []
    for d in decisions:
        cid = d.get("category_id")
        if not cid or cid not in paths:
            continue
        if d.get("review_state") == "SKIPPED":
            continue
        f = files_by_id.get(d["file_id"])
        if f is None:
            continue
        prof_row = profiles.get(d["file_id"])
        override = (d.get("server_fields") or {}).get("name_override")
        entries.append(
            {
                "file_id": f["id"],
                "relative_path": f["relative_path"],
                "original_name": f["original_name"],
                "profile": prof_row["profile"] if prof_row else None,
                "file_rec": f,
                "folder": paths[cid],
                "override_name": override,
            }
        )
    resolved = resolve_names(entries, policy=policy)
    return {r["file_id"]: r for r in resolved}
