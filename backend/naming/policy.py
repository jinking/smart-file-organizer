"""Naming policies (P2): field whitelist templates only, never expressions."""
from __future__ import annotations

import copy
import re
import unicodedata
from typing import Any

from backend.classification.errors import ClassificationError
from backend.config import AppConfig
from backend.domain.models import new_id

ALLOWED_FIELDS = (
    "date",
    "document_type",
    "title",
    "subject",
    "organization",
    "document_number",
    "contract_number",
    "project",
    "product_model",
    "version",
    "original_name",
)

# V1.1 templates are deterministic field lists.  Redundant fields (a document
# type already present in the subject, a date already in the title, an
# organisation already in the folder path, ...) are removed at render time by
# backend.naming.naming, never by the model.  Key fields (numbers, models,
# versions, project) are never dropped by deduplication or length fitting.
DEFAULT_TEMPLATES: dict[str, list[str]] = {
    "document": ["document_type", "subject", "date"],
    "contract": ["document_type", "organization", "subject", "contract_number", "date"],
    "test_report": ["document_type", "product_model", "subject", "date"],
    "qualification": ["organization", "document_type", "subject"],
    "meeting_minutes": ["document_type", "subject", "date"],
    "teaching": ["document_type", "subject", "version", "date"],
    "original": ["original_name"],
}

DEFAULT_SEPARATOR = "_"
DEFAULT_FALLBACK_RULES = {"when_missing_field": "omit", "when_no_fields": "original_name"}

_CODE_TYPES = {
    "python", "javascript", "typescript", "java", "c", "cpp", "csharp", "c_sharp", "go", "rust",
    "ruby", "php", "bash", "shell", "powershell", "perl", "lua", "kotlin", "swift", "scala",
    "r", "matlab", "sql", "html", "css", "json", "yaml", "xml", "toml", "ini", "dockerfile",
}
_ARCHIVE_EXEC_TYPES = {
    "zip", "rar", "7z", "7zip", "tar", "gzip", "bzip2", "xz", "zstd", "cab", "ar",
    "elf", "pebin", "macho", "dex", "msil", "exe", "dll", "so", "wasm",
}


def default_policy_dict(cfg: AppConfig | None = None) -> dict[str, Any]:
    limits = {"max_component_length": 120, "max_path_length": 240}
    if cfg is not None:
        limits = {
            "max_component_length": int(cfg.naming.max_component_length),
            "max_path_length": int(cfg.naming.max_path_length),
        }
    return {
        "templates": copy.deepcopy(DEFAULT_TEMPLATES),
        "separator": DEFAULT_SEPARATOR,
        "fallback_rules": copy.deepcopy(DEFAULT_FALLBACK_RULES),
        "limits": limits,
    }


def validate_policy_payload(payload: dict[str, Any]) -> list[str]:
    """Validate a user supplied naming policy. Templates are field lists, not strings."""
    errors: list[str] = []
    if not isinstance(payload, dict):
        return ["policy must be an object"]
    templates = payload.get("templates")
    if not isinstance(templates, dict) or not templates:
        errors.append("templates must be a non-empty object")
    else:
        for key, fields in templates.items():
            if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", key):
                errors.append(f"invalid template key: {key!r}")
            if not isinstance(fields, list) or not fields or len(fields) > 8:
                errors.append(f"template {key}: fields must be a list of 1..8 field names")
                continue
            for f in fields:
                if not isinstance(f, str) or f not in ALLOWED_FIELDS:
                    errors.append(f"template {key}: field not in whitelist: {f!r}")
    sep = payload.get("separator", DEFAULT_SEPARATOR)
    if sep not in ("_", "-", " "):
        errors.append("separator must be one of '_', '-', ' '")
    limits = payload.get("limits", {})
    if not isinstance(limits, dict):
        errors.append("limits must be an object")
    else:
        for k, lo, hi in (("max_component_length", 20, 240), ("max_path_length", 40, 1024)):
            if k in limits:
                v = limits[k]
                if not isinstance(v, int) or isinstance(v, bool) or not (lo <= v <= hi):
                    errors.append(f"limits.{k} must be an integer in [{lo}, {hi}]")
        if "max_component_length" in limits and "max_path_length" in limits:
            if limits["max_component_length"] + 10 > limits["max_path_length"]:
                errors.append("max_component_length must leave room within max_path_length")
    rules = payload.get("fallback_rules")
    if rules is not None:
        if not isinstance(rules, dict):
            errors.append("fallback_rules must be an object")
        else:
            if rules.get("when_no_fields", "original_name") != "original_name":
                errors.append("fallback_rules.when_no_fields must be 'original_name'")
            if rules.get("when_missing_field", "omit") != "omit":
                errors.append("fallback_rules.when_missing_field must be 'omit'")
    return errors


def ensure_naming_policy(store: Any, cfg: AppConfig, task_id: str) -> dict[str, Any]:
    """Return the latest policy, creating the default version 1 if none exists (no revision bump)."""
    latest = store.latest_naming_policy(task_id)
    if latest is not None:
        return latest
    payload = default_policy_dict(cfg)
    return store.save_naming_policy(
        {
            "id": new_id(),
            "task_id": task_id,
            "version": 1,
            "templates": payload["templates"],
            "separator": payload["separator"],
            "fallback_rules": payload["fallback_rules"],
            "limits": payload["limits"],
        }
    )


def set_naming_policy(
    store: Any,
    cfg: AppConfig,
    task_id: str,
    *,
    expected_revision: int,
    payload: dict[str, Any],
    actor: str = "local-user",
) -> dict[str, Any]:
    task = store.get_task(task_id)
    if task is None:
        raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {task_id}")
    if int(task["revision"]) != int(expected_revision):
        raise ClassificationError(
            "REVISION_CONFLICT", f"expected revision {expected_revision}, current is {task['revision']}"
        )
    merged = default_policy_dict(cfg)
    merged.update({k: v for k, v in payload.items() if k in ("templates", "separator", "fallback_rules", "limits")})
    errors = validate_policy_payload(merged)
    if errors:
        raise ClassificationError("INVALID_NAMING_POLICY", "; ".join(errors), details={"errors": errors})
    latest = ensure_naming_policy(store, cfg, task_id)
    version = latest["version"] + 1
    saved = store.save_naming_policy(
        {
            "id": new_id(),
            "task_id": task_id,
            "version": version,
            "templates": merged["templates"],
            "separator": merged["separator"],
            "fallback_rules": merged["fallback_rules"],
            "limits": merged["limits"],
        }
    )
    new_rev = store.bump_task_revision(task_id, phase="REVIEW")
    store.add_review(
        task_id=task_id,
        taxonomy_id=None,
        subject_id=saved["id"],
        action="NAMING_POLICY_SET",
        before={"version": latest["version"], "templates": latest["templates"]},
        after={"version": version, "templates": merged["templates"]},
        actor=actor,
        revision=new_rev,
    )
    return {"policy": saved, "revision": new_rev}


def select_template_key(policy: dict[str, Any], profile: dict[str, Any] | None, file_rec: dict[str, Any]) -> str:
    """Deterministic template selection; never uses the LLM to pick a template."""
    templates = policy.get("templates") or {}

    def pick(key: str) -> str:
        if key in templates:
            return key
        if "document" in templates:
            return "document"
        return next(iter(templates))

    if not profile:
        return pick("original")
    if str(profile.get("basis") or "") == "METADATA":
        return pick("original")
    detected = str(file_rec.get("detected_type") or "").lower()
    if detected in _CODE_TYPES or detected in _ARCHIVE_EXEC_TYPES:
        return pick("original")
    dt = unicodedata.normalize("NFKC", str(profile.get("document_type") or ""))
    if any(k in dt for k in ("合同", "协议")):
        return pick("contract")
    if any(k in dt for k in ("检测报告", "检验报告", "测试报告", "质检报告", "检测单", "检验单")):
        return pick("test_report")
    if any(k in dt for k in ("资质", "许可证", "执照", "资格证书", "认证证书")):
        return pick("qualification")
    if any(k in dt for k in ("会议纪要", "会议记录", "纪要")):
        return pick("meeting_minutes")
    if any(
        k in dt
        for k in (
            "试卷", "试题", "习题", "真题", "练习题", "讲义", "学案", "教案", "教材",
            "课程标准", "知识地图", "教程", "学习笔记", "课件", "复习资料", "学习资料",
        )
    ):
        return pick("teaching")
    return pick("document")
