"""Environment diagnostics for the CLI (no secrets are ever printed)."""
from __future__ import annotations

import importlib.metadata as md
import json
import os
import platform
import shutil
import sys
from pathlib import Path

from backend.config import AppConfig, load_config, load_credential
from backend.security import safe_fs

KEY_PACKAGES = [
    "magika",
    "onnxruntime",
    "markitdown",
    "openai",
    "pydantic",
    "jsonschema",
    "pillow",
    "reportlab",
    "pytest",
]


def collect_env_report(cfg: AppConfig | None = None) -> dict:
    cfg = cfg or load_config()
    packages: dict[str, str | None] = {}
    for name in KEY_PACKAGES:
        try:
            packages[name] = md.version(name)
        except md.PackageNotFoundError:
            packages[name] = None

    token = load_credential(cfg.ocr_cloud.token_env, cfg.credentials_path)
    llm_key = load_credential(cfg.llm.api_key_env, cfg.credentials_path)

    safe_fs_ok = True
    safe_fs_error = None
    try:
        safe_fs._libc()
    except Exception as exc:  # pragma: no cover - platform probe
        safe_fs_ok = False
        safe_fs_error = str(exc)

    return {
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "implementation": platform.python_implementation(),
        },
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "machine": platform.machine(),
        },
        "packages": packages,
        "soffice": shutil.which("soffice"),
        "ocr_cloud_token_present": bool(token),
        "ocr_cloud_token_source": cfg.ocr_cloud.token_env if token else None,
        "llm": {
            "provider": cfg.llm.provider,
            "model": cfg.llm.model,
            "base_url": cfg.llm.base_url,
            "api_key_env": cfg.llm.api_key_env,
            "api_key_present": bool(llm_key),
            "api_key_source": cfg.llm.api_key_env if llm_key else None,
            "input_token_budget": cfg.llm.input_token_budget,
            "timeout_s": cfg.llm.timeout_s,
        },
        "safe_fs_syscalls": safe_fs_ok,
        "safe_fs_error": safe_fs_error,
        "config": {
            "data_dir": str(cfg.data_dir),
            "data_dir_exists": cfg.data_dir.exists(),
            "ocr_provider": cfg.extraction.ocr_provider,
        },
    }


def main_doctor(as_json: bool = False) -> int:
    report = collect_env_report()
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("smart-file-organizer environment")
        print(f"python: {report['python']['version']} ({report['python']['executable']})")
        print(f"platform: {report['platform']['system']} {report['platform']['release']} {report['platform']['machine']}")
        print("packages:")
        for name, version in report["packages"].items():
            print(f"  {name}: {version or 'MISSING'}")
        print(f"soffice: {report['soffice'] or 'not found'}")
        print(f"ocr cloud token present: {report['ocr_cloud_token_present']}")
        llm = report["llm"]
        print(
            f"llm: provider={llm['provider']} model={llm['model']} base_url={llm['base_url']} "
            f"api_key_present={llm['api_key_present']}"
        )
        print(f"safe_fs syscalls: {'ok' if report['safe_fs_syscalls'] else report['safe_fs_error']}")
        print(f"ocr provider: {report['config']['ocr_provider']}")
        print(f"data dir: {report['config']['data_dir']} (exists={report['config']['data_dir_exists']})")
    missing = [k for k, v in report["packages"].items() if v is None]
    return 1 if (missing or not report["safe_fs_syscalls"]) else 0
