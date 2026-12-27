"""Global Taxonomy generation (P02), validation, editing and confirmation.

Model output is a draft: taxonomy_id/version are always overwritten with
server values, the JSON Schema is validated locally, and business rules
(acyclic tree, unique siblings, real representative file ids, depth/count
limits) are checked separately. Confirming a taxonomy is NOT execution
authorization.
"""
from __future__ import annotations

import copy
import hashlib
import json
import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Any

import jsonschema

from backend.classification.clustering import ClusterInput, cluster_file_features
from backend.classification.errors import ClassificationError
from backend.classification.features import build_features
from backend.classification.normalize import NormalizedLabels, normalize_profile_labels
from backend.config import AppConfig
from backend.domain.models import new_id, utc_now
from backend.llm.provider import LLMError, LLMProvider, build_llm_provider
from backend.profiling.privacy import redact_text
from backend.profiling.prompts import load_prompt

ROOT = Path(__file__).resolve().parents[2]
TAXONOMY_SCHEMA_PATH = ROOT / "specs" / "taxonomy.schema.json"
TAXONOMY_TASK = "taxonomy"
TAXONOMY_PROMPT = "P02_taxonomy"
REMOTE_LLM_SCOPE = "remote_llm"


@lru_cache(maxsize=4)
def load_taxonomy_schema() -> dict[str, Any]:
    return json.loads(TAXONOMY_SCHEMA_PATH.read_text(encoding="utf-8"))


@lru_cache(maxsize=4)
def taxonomy_schema_version() -> str:
    return hashlib.sha256(TAXONOMY_SCHEMA_PATH.read_bytes()).hexdigest()[:12]


def augment_taxonomy_schema(schema: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(schema)

    def visit(node: Any, key: str | None = None) -> None:
        if isinstance(node, dict):
            t = node.get("type")
            types = t if isinstance(t, list) else [t] if t else []
            if "string" in types and "enum" not in node and "maxLength" not in node:
                node["maxLength"] = 1000
            if "array" in types and "maxItems" not in node:
                node["maxItems"] = 60
            if key == "representative_file_ids" and "maxItems" not in node:
                node["maxItems"] = 60
            for k, v in node.items():
                visit(v, k)
        elif isinstance(node, list):
            for item in node:
                visit(item, key)

    visit(out)
    return out


def name_key(name: str) -> str:
    t = unicodedata.normalize("NFKC", name or "")
    t = " ".join(t.split())
    return t.casefold()


def validate_taxonomy_schema(taxonomy: dict[str, Any]) -> list[str]:
    validator = jsonschema.Draft202012Validator(load_taxonomy_schema())
    errors = sorted(validator.iter_errors(taxonomy), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.message}" for e in errors]


def validate_taxonomy_business(
    taxonomy: dict[str, Any],
    *,
    file_ids: set[str],
    max_depth: int = 3,
    max_categories: int = 40,
    allow_empty: bool = True,
) -> list[str]:
    errors: list[str] = []
    cats = taxonomy.get("categories")
    if not isinstance(cats, list):
        return ["categories must be an array"]
    if not cats and not allow_empty and file_ids:
        errors.append("categories must not be empty for a non-empty collection")
    if len(cats) > max_categories:
        errors.append(f"too many categories: {len(cats)} > {max_categories}")

    ids: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    for c in cats:
        if not isinstance(c, dict):
            errors.append("category must be an object")
            continue
        cid = c.get("category_id")
        if not isinstance(cid, str) or not cid.strip():
            errors.append("category_id must be a non-empty string")
            continue
        if cid in by_id:
            errors.append(f"duplicate category_id: {cid}")
        by_id[cid] = c
        ids.append(cid)
        for key in ("name", "definition"):
            if not isinstance(c.get(key), str) or not c.get(key, "").strip():
                errors.append(f"{cid}: {key} must be non-empty")
        if isinstance(c.get("name"), str) and len(c["name"]) > 60:
            errors.append(f"{cid}: category name exceeds 60 characters (folder component limit)")
        if not isinstance(c.get("include_rules"), list) or not isinstance(c.get("exclude_rules"), list):
            errors.append(f"{cid}: include_rules/exclude_rules must be arrays")
        reps = c.get("representative_file_ids")
        if not isinstance(reps, list):
            errors.append(f"{cid}: representative_file_ids must be an array")
        else:
            for rid in reps:
                if rid not in file_ids:
                    errors.append(f"{cid}: representative file_id does not exist in task: {rid}")

    # parent existence + cycles + depth
    depth_cache: dict[str, int] = {}

    def depth_of(cid: str, trail: set[str]) -> int:
        if cid in depth_cache:
            return depth_cache[cid]
        if cid in trail:
            raise ValueError(f"cycle detected at {cid}")
        node = by_id.get(cid)
        if node is None:
            return 0
        parent = node.get("parent_id")
        if parent is None:
            d = 1
        else:
            if parent not in by_id:
                raise KeyError(parent)
            if parent == cid:
                raise ValueError(f"category {cid} is its own parent")
            d = depth_of(parent, trail | {cid}) + 1
        depth_cache[cid] = d
        return d

    for cid in ids:
        node = by_id[cid]
        parent = node.get("parent_id")
        if parent is not None:
            if not isinstance(parent, str) or parent not in by_id:
                errors.append(f"{cid}: parent_id does not exist: {parent}")
                continue
        try:
            d = depth_of(cid, set())
            if d > max_depth:
                errors.append(f"{cid}: depth {d} exceeds max_taxonomy_depth={max_depth}")
        except KeyError as exc:
            errors.append(f"{cid}: parent_id does not exist: {exc.args[0]}")
        except ValueError as exc:
            errors.append(str(exc))

    # unique sibling names (Unicode/width/case insensitive)
    seen_siblings: dict[tuple[str | None, str], str] = {}
    for cid in ids:
        node = by_id[cid]
        parent = node.get("parent_id")
        if parent is not None and parent not in by_id:
            continue
        key = (parent, name_key(str(node.get("name", ""))))
        if key in seen_siblings:
            errors.append(
                f"duplicate sibling name: {node.get('name')!r} ({cid}) collides with {seen_siblings[key]}"
            )
        else:
            seen_siblings[key] = cid

    unresolved = taxonomy.get("unresolved_file_ids")
    if not isinstance(unresolved, list):
        errors.append("unresolved_file_ids must be an array")
    else:
        unknown = sorted({u for u in unresolved if u not in file_ids})
        if unknown:
            errors.append(f"unresolved_file_ids contains unknown ids: {unknown[:5]}")
        if len(set(unresolved)) != len(unresolved):
            errors.append("unresolved_file_ids contains duplicates")

    # dedupe preserving order
    return list(dict.fromkeys(errors))


def _redact_truncate(value: Any, max_chars: int) -> Any:
    if not isinstance(value, str):
        return value
    red, _ = redact_text(value)
    if len(red) > max_chars:
        return red[:max_chars] + "…"
    return red


def minimal_profile(
    file_rec: dict[str, Any],
    prof_row: dict[str, Any] | None,
    *,
    max_chars: int = 180,
) -> dict[str, Any]:
    """Compacted, redacted profile sent to P02 so the model can design the tree."""
    base = {
        "file_id": file_rec["id"],
        "relative_path": _redact_truncate(file_rec["relative_path"], 300),
        "original_name": _redact_truncate(file_rec["original_name"], 200),
    }
    if not prof_row:
        return base
    d = prof_row.get("profile") or {}
    ents = d.get("entities") or {}
    base.update(
        {
            "document_type": _redact_truncate(d.get("document_type"), max_chars),
            "title": _redact_truncate(d.get("title"), max_chars),
            "summary": _redact_truncate(d.get("summary"), max_chars),
            "domain": _redact_truncate(d.get("domain"), max_chars),
            "business_purpose": _redact_truncate(d.get("business_purpose"), max_chars),
            "topics": [_redact_truncate(t, 60) for t in (d.get("topics") or [])][:8],
            "keywords": [_redact_truncate(t, 60) for t in (d.get("keywords") or [])][:10],
            "entities": {
                "organizations": [_redact_truncate(t, 80) for t in (ents.get("organizations") or [])][:5],
                "products": [_redact_truncate(t, 80) for t in (ents.get("products") or [])][:5],
                "models": [_redact_truncate(t, 80) for t in (ents.get("models") or [])][:5],
            },
            "basis": d.get("basis"),
            "needs_review": bool(d.get("needs_review")),
        }
    )
    return base


def build_collection_context(store: Any, cfg: AppConfig, task_id: str) -> dict[str, Any]:
    """Files, profiles, normalized labels, features and candidate clusters for a task."""
    files = store.list_files(task_id)
    profiles: dict[str, dict[str, Any] | None] = {}
    labels: dict[str, NormalizedLabels] = {}
    features: dict[str, dict[str, float]] = {}
    items: list[ClusterInput] = []
    unavailable: list[str] = []
    for f in files:
        prof = store.get_profile(f["id"])
        profiles[f["id"]] = prof
        if prof is None:
            unavailable.append(f["id"])
            continue
        labels[f["id"]] = normalize_profile_labels(prof["profile"])
        feats = build_features(f, prof["profile"], normalized=labels[f["id"]])
        features[f["id"]] = feats
        items.append(ClusterInput(file_id=f["id"], relative_path=f["relative_path"], features=feats))
    clusters = cluster_file_features(
        items,
        threshold=cfg.classification.clustering_threshold,
        max_items=cfg.classification.max_clustering_items,
        label_hints_by_file={fid: (labels[fid].document_type or "") for fid in labels},
    )
    return {
        "files": files,
        "profiles": profiles,
        "labels": labels,
        "features": features,
        "clusters": clusters,
        "unavailable_file_ids": unavailable,
        "profiled_file_ids": [f["id"] for f in files if profiles.get(f["id"]) is not None],
    }


def server_normalize_taxonomy(data: dict[str, Any], *, taxonomy_id: str, version: int) -> tuple[dict[str, Any], list[str]]:
    corrections: list[str] = []
    out = copy.deepcopy(data)
    if out.get("taxonomy_id") != taxonomy_id:
        corrections.append("TAXONOMY_ID_OVERRIDDEN")
        out["taxonomy_id"] = taxonomy_id
    if out.get("version") != version:
        corrections.append("TAXONOMY_VERSION_OVERRIDDEN")
        out["version"] = version
    return out, corrections


def _call_taxonomy_llm(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    provider: LLMProvider,
    system_prompt: str,
    payload: dict[str, Any],
    prompt_version: str,
) -> dict[str, Any]:
    schema = augment_taxonomy_schema(load_taxonomy_schema())
    try:
        resp = provider.generate_structured(
            task=TAXONOMY_TASK,
            system_prompt=system_prompt,
            payload=payload,
            response_schema=schema,
            timeout_s=cfg.llm.timeout_s,
        )
    except LLMError as exc:
        store.log_llm_call(
            task_id=task_id,
            file_id=None,
            kind=TAXONOMY_TASK,
            model=cfg.llm.model,
            prompt_version=prompt_version,
            error=f"{exc.code}:{str(exc)[:200]}",
        )
        raise ClassificationError(
            "TAXONOMY_MODEL_FAILED", f"{exc.code}: {str(exc)[:300]}", details={"llm_code": exc.code}
        ) from exc
    usage = resp.usage or {}
    store.log_llm_call(
        task_id=task_id,
        file_id=None,
        kind=TAXONOMY_TASK,
        model=resp.model or cfg.llm.model,
        prompt_version=prompt_version,
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        total_tokens=usage.get("total_tokens"),
        latency_s=resp.latency_s,
        attempts=resp.attempts,
        repaired=resp.repaired,
    )
    return {"data": resp.data, "model": resp.model or cfg.llm.model, "usage": usage, "latency_s": resp.latency_s}


def build_taxonomy_payload(
    *,
    taxonomy_id: str,
    version: int,
    user_goal: str,
    context: dict[str, Any],
    cfg: AppConfig,
) -> tuple[dict[str, Any], int]:
    files_by_id = {f["id"]: f for f in context["files"]}
    clusters = context["clusters"]
    max_chars = cfg.classification.summary_preview_chars
    max_profiles = cfg.classification.max_payload_profiles

    representative_ids: list[str] = []
    for c in clusters["clusters"]:
        for fid in c["representative_file_ids"]:
            if fid not in representative_ids:
                representative_ids.append(fid)

    def _minimal(fid: str) -> dict[str, Any]:
        return minimal_profile(files_by_id[fid], context["profiles"].get(fid), max_chars=max_chars)

    representative_profiles = {fid: _minimal(fid) for fid in representative_ids[:max_profiles]}

    isolated_ids: list[str] = [x["file_id"] for x in clusters["isolated"]] + [
        x["file_id"] for x in clusters["unclustered"]
    ]
    isolated_profiles = [_minimal(fid) for fid in isolated_ids[:max_profiles]]

    red = _redact_truncate(user_goal or "", 500) if user_goal else ""
    payload = {
        "taxonomy_id": taxonomy_id,
        "version": version,
        "user_goal": red,
        "collection_counts": {
            "files_total": len(context["files"]),
            "profiles": len(context["profiled_file_ids"]),
            "unavailable": len(context["unavailable_file_ids"]),
            "clusters": len(clusters["clusters"]),
            "isolated": len(clusters["isolated"]),
            "unclustered": len(clusters["unclustered"]),
        },
        "cluster_summaries": [
            {
                "cluster_id": c["cluster_id"],
                "size": c["size"],
                "label_hints": c["label_hints"],
                "mean_distance": c["mean_distance"],
                "representative_file_ids": c["representative_file_ids"],
                "member_file_ids": c["member_file_ids"][:60],
            }
            for c in clusters["clusters"]
        ],
        "representative_profiles": representative_profiles,
        "isolated_profiles": isolated_profiles,
        "unavailable_file_ids": context["unavailable_file_ids"],
        "constraints": {
            "max_depth": cfg.classification.max_taxonomy_depth,
            "max_categories": cfg.classification.max_taxonomy_categories,
            "primary_dimension_examples": ["资料用途", "主题", "项目", "主体", "文档类型"],
            "goal_categories_first": "若 user_goal 明确列出目标类别，一级类别必须与其一致",
            "note": "taxonomy draft only; do not output filesystem paths",
        },
    }
    return payload, len(representative_ids) + len(isolated_ids)


def _input_digest(payload: dict[str, Any], *, prompt_version: str, model: str, schema_ver: str, cfg: AppConfig) -> str:
    body = {
        "payload": payload,
        "prompt_version": prompt_version,
        "model": model,
        "schema_version": schema_ver,
        "clustering": {
            "method": "structured-cosine-average-v1",
            "threshold": cfg.classification.clustering_threshold,
        },
    }
    canonical = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _taxonomy_cache_digest(payload: dict[str, Any], *, prompt_version: str, model: str, schema_ver: str, cfg: AppConfig) -> str:
    """Stable cache key for a P02 draft: the payload minus volatile identity fields.

    ``taxonomy_id`` / ``version`` change on every generation by design (a new
    immutable version), so they must not take part in the cache identity;
    everything that shapes the draft (clusters, representative profiles,
    goal, constraints, prompt/schema/model) does.
    """
    stable = {k: v for k, v in payload.items() if k not in ("taxonomy_id", "version")}
    return _input_digest(stable, prompt_version=prompt_version, model=model, schema_ver=schema_ver, cfg=cfg)


def generate_taxonomy(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    *,
    provider: LLMProvider | None = None,
    user_goal: str | None = None,
    actor: str = "system",
) -> dict[str, Any]:
    task = store.get_task(task_id)
    if task is None:
        raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {task_id}")
    if task["state"] != "REVIEW_READY":
        raise ClassificationError(
            "ANALYSIS_NOT_COMPLETE",
            f"task state is {task['state']}; analysis must reach REVIEW_READY before taxonomy generation",
        )

    context = build_collection_context(store, cfg, task_id)
    file_ids = {f["id"] for f in context["files"]}
    latest = store.latest_taxonomy(task_id)
    version = (latest["version"] + 1) if latest else 1
    taxonomy_id = new_id()
    goal = task.get("goal") or "" if user_goal is None else user_goal

    if not context["profiled_file_ids"]:
        taxonomy = {
            "taxonomy_id": taxonomy_id,
            "version": version,
            "primary_dimension": "none",
            "rationale": "当前任务没有可用的语义画像（空集合或全部对象不可解析），未生成分类类别。",
            "categories": [],
            "unresolved_file_ids": sorted(file_ids),
        }
        errors = validate_taxonomy_schema(taxonomy) + validate_taxonomy_business(
            taxonomy,
            file_ids=file_ids,
            max_depth=cfg.classification.max_taxonomy_depth,
            max_categories=cfg.classification.max_taxonomy_categories,
        )
        if errors:  # pragma: no cover - deterministic structure
            raise ClassificationError("TAXONOMY_INVALID", "; ".join(errors), details={"errors": errors})
        store.supersede_taxonomies(task_id)
        record = store.save_taxonomy(
            taxonomy_id=taxonomy_id,
            task_id=task_id,
            version=version,
            status="DRAFT",
            taxonomy=taxonomy,
            input_digest=hashlib.sha256(
                json.dumps({"files": sorted(file_ids), "version": version}, sort_keys=True).encode()
            ).hexdigest(),
            validation={
                "errors": [],
                "warnings": ["NO_PROFILES_DETERMINISTIC_TAXONOMY"],
                "clustering": context["clusters"],
                "redactions": 0,
            },
            model="deterministic",
            prompt_version="",
            schema_version=taxonomy_schema_version(),
        )
        new_rev = store.bump_task_revision(task_id, phase="REVIEW")
        return {"taxonomy": record, "revision": new_rev, "clusters": context["clusters"], "corrections": []}

    if not store.has_consent(task_id, [REMOTE_LLM_SCOPE]):
        raise ClassificationError(
            "REMOTE_CONSENT_REQUIRED", "taxonomy generation sends profile data to the remote model; consent is required"
        )
    prov = provider if provider is not None else build_llm_provider(cfg)
    if not getattr(prov, "available", True):
        raise ClassificationError("LLM_API_KEY_MISSING", "LLM API key is not configured")

    prompt = load_prompt(TAXONOMY_PROMPT)
    schema_ver = taxonomy_schema_version()
    payload, profile_count = build_taxonomy_payload(
        taxonomy_id=taxonomy_id, version=version, user_goal=goal, context=context, cfg=cfg
    )
    digest = _input_digest(payload, prompt_version=prompt.version, model=cfg.llm.model, schema_ver=schema_ver, cfg=cfg)
    cache_digest = _taxonomy_cache_digest(payload, prompt_version=prompt.version, model=cfg.llm.model, schema_ver=schema_ver, cfg=cfg)

    done: dict[str, Any] | None = None
    corrections: list[str] = []
    all_errors: list[str] = []
    system_prompt = prompt.text
    cache_hit = False
    cached = store.get_taxonomy_cache(cache_digest)
    if cached is not None:
        normalized, corr = server_normalize_taxonomy(
            cached["taxonomy"], taxonomy_id=taxonomy_id, version=version
        )
        cached_errors = validate_taxonomy_schema(normalized) + validate_taxonomy_business(
            normalized,
            file_ids=file_ids,
            max_depth=cfg.classification.max_taxonomy_depth,
            max_categories=cfg.classification.max_taxonomy_categories,
        )
        if not cached_errors:
            done = {"taxonomy": normalized, "model": cached["model"] or cfg.llm.model}
            corrections.extend(corr)
            cache_hit = True
        else:
            # Stale/incompatible cache entry: ignore it and ask the model again.
            cached = None
    if done is None:
        for attempt in range(2):
            out = _call_taxonomy_llm(store, cfg, task_id, prov, system_prompt, payload, prompt.version)
            data = out["data"]
            normalized, corr = server_normalize_taxonomy(data, taxonomy_id=taxonomy_id, version=version)
            if attempt == 0:
                corrections.extend(corr)
                errors = validate_taxonomy_schema(normalized) + validate_taxonomy_business(
                    normalized,
                    file_ids=file_ids,
                    max_depth=cfg.classification.max_taxonomy_depth,
                    max_categories=cfg.classification.max_taxonomy_categories,
                )
                if not errors:
                    done = {"taxonomy": normalized, "model": out["model"]}
                    break
                all_errors = errors
                system_prompt = (
                    prompt.text
                    + "\n\n上一轮输出未通过服务端校验，必须修正以下问题后重新输出完整 JSON：\n- "
                    + "\n- ".join(all_errors[:10])
                )
            else:
                errors = validate_taxonomy_schema(normalized) + validate_taxonomy_business(
                    normalized,
                    file_ids=file_ids,
                    max_depth=cfg.classification.max_taxonomy_depth,
                    max_categories=cfg.classification.max_taxonomy_categories,
                )
                if not errors:
                    done = {"taxonomy": normalized, "model": out["model"]}
                else:
                    all_errors = errors

    if done is None:
        raise ClassificationError(
            "TAXONOMY_INVALID",
            "taxonomy output failed server validation after one repair: " + "; ".join(all_errors[:5]),
            details={"errors": all_errors},
        )

    taxonomy = done["taxonomy"]
    store.supersede_taxonomies(task_id)
    record = store.save_taxonomy(
        taxonomy_id=taxonomy_id,
        task_id=task_id,
        version=version,
        status="DRAFT",
        taxonomy=taxonomy,
        input_digest=digest,
        validation={
            "errors": [],
            "warnings": corrections,
            "clustering": context["clusters"],
            "profiles_sent": profile_count,
            "user_goal_sent": bool(goal),
            "cache_hit": cache_hit,
        },
        model=done["model"],
        prompt_version=prompt.version,
        schema_version=schema_ver,
    )
    if not cache_hit:
        try:
            store.put_taxonomy_cache(
                cache_digest,
                taxonomy,
                model=done["model"],
                prompt_version=prompt.version,
                schema_version=schema_ver,
            )
        except Exception:  # pragma: no cover - cache write must never fail generation
            pass
    new_rev = store.bump_task_revision(task_id, phase="REVIEW")
    return {"taxonomy": record, "revision": new_rev, "clusters": context["clusters"], "corrections": corrections}


def edit_taxonomy(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    *,
    expected_revision: int,
    primary_dimension: str | None = None,
    rationale: str | None = None,
    categories: list[dict[str, Any]] | None = None,
    unresolved_file_ids: list[str] | None = None,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Create a new immutable taxonomy version from user edits (merge/split/rename)."""
    task = store.get_task(task_id)
    if task is None:
        raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {task_id}")
    if int(task["revision"]) != int(expected_revision):
        raise ClassificationError(
            "REVISION_CONFLICT", f"expected revision {expected_revision}, current is {task['revision']}"
        )
    latest = store.latest_taxonomy(task_id)
    if latest is None:
        raise ClassificationError("TAXONOMY_NOT_FOUND", "generate a taxonomy before editing it")
    base = copy.deepcopy(latest["taxonomy"])
    if primary_dimension is not None:
        base["primary_dimension"] = primary_dimension
    if rationale is not None:
        base["rationale"] = rationale
    if categories is not None:
        base["categories"] = copy.deepcopy(categories)
    if unresolved_file_ids is not None:
        base["unresolved_file_ids"] = list(unresolved_file_ids)

    new_id_value = new_id()
    new_version = latest["version"] + 1
    base["taxonomy_id"] = new_id_value
    base["version"] = new_version
    files = store.list_files(task_id)
    file_ids = {f["id"] for f in files}
    errors = validate_taxonomy_schema(base) + validate_taxonomy_business(
        base,
        file_ids=file_ids,
        max_depth=cfg.classification.max_taxonomy_depth,
        max_categories=cfg.classification.max_taxonomy_categories,
    )
    if errors:
        raise ClassificationError("TAXONOMY_INVALID", "; ".join(errors[:5]), details={"errors": errors})

    store.supersede_taxonomies(task_id)
    record = store.save_taxonomy(
        taxonomy_id=new_id_value,
        task_id=task_id,
        version=new_version,
        status="DRAFT",
        taxonomy=base,
        input_digest=hashlib.sha256(
            json.dumps(base, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest(),
        validation={
            "errors": [],
            "warnings": ["USER_EDITED"],
            "edited_from_version": latest["version"],
            "clustering": (latest["validation"] or {}).get("clustering", {}),
        },
        model="user",
        prompt_version="",
        schema_version=taxonomy_schema_version(),
    )
    store.mark_relations_dirty(task_id)
    new_rev = store.bump_task_revision(task_id, phase="REVIEW")
    store.add_review(
        task_id=task_id,
        taxonomy_id=new_id_value,
        subject_id=new_id_value,
        action="TAXONOMY_EDIT",
        before={"version": latest["version"], "category_ids": [c["category_id"] for c in latest["taxonomy"].get("categories", [])]},
        after={"version": new_version, "category_ids": [c["category_id"] for c in base.get("categories", [])]},
        actor=actor,
        revision=new_rev,
    )
    return {"taxonomy": record, "revision": new_rev}


def confirm_taxonomy(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    *,
    expected_revision: int,
    version: int,
    actor: str = "local-user",
) -> dict[str, Any]:
    """Freeze a taxonomy version. Confirmation is not execution authorization."""
    task = store.get_task(task_id)
    if task is None:
        raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {task_id}")
    if int(task["revision"]) != int(expected_revision):
        raise ClassificationError(
            "REVISION_CONFLICT", f"expected revision {expected_revision}, current is {task['revision']}"
        )
    row = store.get_taxonomy_version(task_id, version)
    if row is None:
        raise ClassificationError("TAXONOMY_NOT_FOUND", f"taxonomy version {version} not found")
    latest = store.latest_taxonomy(task_id)
    if row["status"] == "SUPERSEDED" or latest is None or latest["version"] != row["version"]:
        raise ClassificationError("TAXONOMY_STALE", f"taxonomy version {version} is not the latest version")
    file_ids = {f["id"] for f in store.list_files(task_id)}
    errors = validate_taxonomy_schema(row["taxonomy"]) + validate_taxonomy_business(
        row["taxonomy"],
        file_ids=file_ids,
        max_depth=cfg.classification.max_taxonomy_depth,
        max_categories=cfg.classification.max_taxonomy_categories,
    )
    if errors:
        raise ClassificationError("TAXONOMY_INVALID", "; ".join(errors[:5]), details={"errors": errors})
    if row["status"] == "CONFIRMED":
        return {"taxonomy": row, "revision": int(task["revision"]), "already_confirmed": True}
    store.supersede_taxonomies(task_id, keep_version=version)
    store.confirm_taxonomy_row(row["id"])
    store.mark_relations_dirty(task_id)
    new_rev = store.bump_task_revision(task_id, phase="REVIEW")
    store.add_review(
        task_id=task_id,
        taxonomy_id=row["id"],
        subject_id=row["id"],
        action="TAXONOMY_CONFIRM",
        before={"version": version, "status": "DRAFT"},
        after={"version": version, "status": "CONFIRMED"},
        actor=actor,
        revision=new_rev,
    )
    updated = store.get_taxonomy(row["id"])
    return {"taxonomy": updated, "revision": new_rev, "already_confirmed": False}
