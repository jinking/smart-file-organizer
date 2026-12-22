"""Deterministic naming engine (P2, T-12).

The model only provides structured profile fields; templates are field lists
from a whitelist and are rendered by plain string joining. Missing fields are
omitted, never fabricated. Filesystem mtime is never used as a date.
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
_WS = re.compile(r"\s+")
_UNDERSCORES = re.compile(r"_{2,}")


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
        s = s[:allowed].rstrip(" .")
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


def field_values(profile: dict[str, Any] | None, original_name: str) -> dict[str, str | None]:
    """Extract whitelist field values from the profile; missing values stay None."""
    stem, _ext = split_name(original_name)
    values: dict[str, str | None] = {
        "date": None,
        "document_type": None,
        "title": None,
        "organization": None,
        "document_number": None,
        "product_model": None,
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
    orgs = ents.get("organizations") or []
    values["organization"] = orgs[0].strip() if orgs and isinstance(orgs[0], str) and orgs[0].strip() else None
    ids = profile.get("identifiers") or {}
    num = ids.get("contract_number") or ids.get("document_number")
    values["document_number"] = num.strip() if isinstance(num, str) and num.strip() else None
    models = ents.get("models") or []
    products = ents.get("products") or []
    pm = (models[0] if models else None) or (products[0] if products else None)
    values["product_model"] = pm.strip() if isinstance(pm, str) and pm.strip() else None
    return values


def suggest_base_name(
    *,
    original_name: str,
    profile: dict[str, Any] | None,
    policy: dict[str, Any],
    file_rec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render one candidate filename (no collision handling yet)."""
    file_rec = file_rec or {"original_name": original_name, "detected_type": None}
    templates = policy.get("templates") or {}
    template_key = select_template_key(policy, profile, file_rec)
    template = list(templates.get(template_key) or ["original_name"])
    values = field_values(profile, original_name)
    parts: list[str] = []
    fields_used: list[str] = []
    for f in template:
        v = values.get(f)
        if v:
            parts.append(v)
            fields_used.append(f)
    fallback = False
    if not parts:
        fallback = True
        parts = [values["original_name"] or original_name]
        fields_used = ["original_name"]
        template_key = "original" if "original" in templates else template_key
    separator = policy.get("separator", "_")
    limits = policy.get("limits") or {}
    max_len = int(limits.get("max_component_length", 120))
    _stem, extension = split_name(original_name)
    raw_stem = separator.join(parts)
    stem = sanitize_component(raw_stem, max_len=max_len, fallback=(values["original_name"] or "file"))
    # fit within component limit including extension
    final = fit_filename(stem, extension, max_len)
    stem_final = final[: len(final) - len(extension)] if extension else final
    return {
        "template": template_key,
        "template_fields": template,
        "fields_used": fields_used,
        "field_values": values,
        "parts": parts,
        "stem": stem_final,
        "extension": extension,
        "name": final,
        "fallback": fallback,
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
        if override:
            stem, ext = _sanitize_user_override(str(override), e["original_name"], allowed)
            name = fit_filename(stem, ext, allowed)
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
                "override": True,
            }
        else:
            res = suggest_base_name(
                original_name=e["original_name"],
                profile=e.get("profile"),
                policy=policy,
                file_rec=e.get("file_rec"),
            )
            # respect the path budget (long folder -> shorter allowed name)
            if len(res["name"]) > allowed:
                stem2, ext2 = res["stem"], res["extension"]
                fitted = fit_filename(stem2, ext2, allowed)
                res["stem"] = fitted[: len(fitted) - len(ext2)] if ext2 else fitted
                res["name"] = fitted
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
        # first member keeps its base name; others get stable suffixes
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
        r.pop("_allowed", None)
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
