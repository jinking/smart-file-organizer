"""P0 environment and dependency verification.

Runs real libraries against synthetic Chinese fixtures and writes evidence to
artifacts/acceptance/p0_<run_id>/.

Usage:
  .venv/bin/python scripts/p0_verify.py [--run-id ID] [--skip-cloud-ocr]
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata as imd
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import load_config  # noqa: E402
from backend.ocr_cloud import OCRCloudError, PaddleOCRCloudClient  # noqa: E402
from backend.security import safe_fs  # noqa: E402
from backend.security.safe_fs import (  # noqa: E402
    PathSafetyError,
    TargetExistsError,
    create_exclusive_file_beneath,
    open_file_beneath,
    preflight_target,
    publish_no_overwrite,
)

FIXTURES = ROOT / "benchmarks" / "synthetic" / "p0"
KEY_PACKAGES = [
    "magika",
    "onnxruntime",
    "markitdown",
    "openai",
    "pydantic",
    "jsonschema",
    "pillow",
    "reportlab",
    "python-docx",
    "openpyxl",
    "python-pptx",
    "xlrd",
    "requests",
    "cryptography",
    "pytest",
]


def pkg_license(name: str) -> str:
    try:
        meta = imd.metadata(name)
    except imd.PackageNotFoundError:
        return "NOT_INSTALLED"
    lic = meta.get("License-Expression") or meta.get("License")
    if lic and len(lic) < 120:
        return lic.strip()
    classifiers = meta.get_all("Classifier") or []
    for c in classifiers:
        if c.startswith("License ::"):
            return c.split("::")[-1].strip()
    return (lic or "UNKNOWN").strip()[:120]


def check_magika() -> dict:
    from magika import Magika

    m = Magika()
    items = []
    for f in sorted(FIXTURES.iterdir()):
        if not f.is_file() or f.name == "fixtures_manifest.json":
            continue
        r = m.identify_path(str(f))
        items.append(
            {
                "file": f.name,
                "label": r.output.label,
                "mime_type": r.output.mime_type,
                "group": r.output.group,
                "score": round(float(r.score), 4),
                "size": f.stat().st_size,
            }
        )
    ok = len(items) >= 10 and all(i["label"] for i in items)
    return {"status": "PASS" if ok else "FAIL", "count": len(items), "items": items}


def check_markitdown() -> dict:
    from markitdown import MarkItDown

    md_conv = MarkItDown()
    targets = [
        "normal_zh.pdf",
        "contract_zh.docx",
        "budget_zh.xlsx",
        "report_zh.pptx",
        "legacy_zh.xls",
        "legacy_zh.doc",
        "legacy_zh.ppt",
        "mixed_zh.pdf",
        "scanned_zh.pdf",
        "archive.zip",
        "sample.exe",
    ]
    items = []
    for name in targets:
        path = FIXTURES / name
        if not path.exists():
            items.append({"file": name, "status": "NOT_RUN", "reason": "fixture missing"})
            continue
        t0 = time.monotonic()
        try:
            res = md_conv.convert(str(path))
            text = res.text_content or ""
            items.append(
                {
                    "file": name,
                    "status": "OK",
                    "text_len": len(text),
                    "has_chinese": any("\u4e00" <= ch <= "\u9fff" for ch in text),
                    "snippet": text[:160],
                    "elapsed_s": round(time.monotonic() - t0, 3),
                }
            )
        except Exception as exc:
            items.append(
                {
                    "file": name,
                    "status": "UNSUPPORTED_OR_FAILED",
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:200],
                    "elapsed_s": round(time.monotonic() - t0, 3),
                }
            )
    by = {i["file"]: i for i in items}
    required_ok = ["normal_zh.pdf", "contract_zh.docx", "budget_zh.xlsx", "report_zh.pptx", "legacy_zh.xls"]
    passed = all(by.get(n, {}).get("status") == "OK" and by[n].get("has_chinese") for n in required_ok)
    # Archives must never be routed through MarkItDown in the product; this probe
    # documents why (it lists internal entries), so the extractor must bypass it.
    archive_lists_inner = by.get("archive.zip", {}).get("text_len", 0) > 0
    return {
        "status": "PASS" if passed else "FAIL",
        "items": items,
        "notes": {
            "legacy_doc_ppt": "MarkItDown has no converter -> METADATA_ONLY route",
            "legacy_xls": "works via markitdown[xls] (xlrd)",
            "scanned_pdf": "text_len=0 -> OCR fallback required",
            "zip_warning": f"MarkItDown would list inner entries (len={by.get('archive.zip', {}).get('text_len')}); product must never pass archives to MarkItDown",
            "zip_lists_inner": archive_lists_inner,
        },
    }


def check_ocr_cloud() -> dict:
    cfg = load_config()
    client = PaddleOCRCloudClient(cfg)
    if not client.available:
        return {"status": "NOT_RUN", "reason": "PADDLEOCR_API_TOKEN not configured"}
    items = []
    targets = [
        ("scanned_zh.pdf", "医疗设备采购合同", "HT-2026-001"),
        ("mixed_zh.pdf", "检测报告", "XH-9000"),
        ("scan_zh.png", "医疗设备采购合同", "HT-2026-001"),
    ]
    for name, must1, must2 in targets:
        path = FIXTURES / name
        if not path.exists():
            continue
        try:
            res = client.recognize_file(path)
            joined = "\n".join(res.pages)
            items.append(
                {
                    "file": name,
                    "status": "OK",
                    "model": res.model,
                    "job_id": res.job_id,
                    "pages": res.raw_page_count,
                    "text": joined[:1000],
                    "has_expected": must1 in joined and must2 in joined,
                    "elapsed_s": res.elapsed_s,
                }
            )
        except OCRCloudError as exc:
            items.append({"file": name, "status": "FAILED", "error": str(exc), "code": exc.code})
    ok = bool(items) and all(i["status"] == "OK" and i["has_expected"] for i in items)
    return {
        "status": "PASS" if ok else "FAIL",
        "endpoint": cfg.ocr_cloud.base_url,
        "model": cfg.ocr_cloud.model,
        "consent_note": "Synthetic fixtures only; user explicitly instructed to use this API (PaddleOCR-VL) for scanned PDF / image OCR.",
        "token_logged": False,
        "items": items,
    }


def check_safe_fs() -> dict:
    checks = []

    def record(name: str, fn):
        try:
            detail = fn()
            checks.append({"name": name, "status": "PASS", "detail": detail})
        except Exception as exc:
            checks.append({"name": name, "status": "FAIL", "error": f"{type(exc).__name__}: {exc}"})

    with tempfile.TemporaryDirectory(prefix="sfo_p0_safe_") as td:
        base = Path(td)

        def t_normalize():
            for bad in ["../x", "/etc/passwd", "a/../b", "a//b", "C:x", "a\\b"]:
                try:
                    safe_fs.normalize_relpath(bad)
                except PathSafetyError:
                    continue
                raise AssertionError(f"accepted {bad}")
            return "traversal/absolute/backslash rejected"

        record("normalize_relpath", t_normalize)

        def t_symlink():
            src = base / "src"
            src.mkdir()
            (base / "outside.txt").write_text("secret")
            (src / "link.txt").symlink_to(base / "outside.txt")
            try:
                open_file_beneath(src, "link.txt")
            except PathSafetyError:
                return "symlink file rejected"
            raise AssertionError("symlink was followed")

        record("open_file_beneath_symlink", t_symlink)

        def t_publish():
            target = base / "target"
            target.mkdir()
            tmp = base / "tmp"
            tmp.mkdir()
            (tmp / "t1").write_bytes(b"new")
            (target / "exists.txt").write_bytes(b"old")
            fd = os.open(tmp, os.O_RDONLY)
            try:
                try:
                    publish_no_overwrite(fd, "t1", target, "exists.txt")
                    raise AssertionError("overwrote existing")
                except TargetExistsError:
                    pass
                assert (target / "exists.txt").read_bytes() == b"old"
                publish_no_overwrite(fd, "t1", target, "分类/新文件.txt")
                assert (target / "分类/新文件.txt").read_bytes() == b"new"
            finally:
                os.close(fd)
            return "linkat no-overwrite publish + EEXIST refusal verified"

        record("publish_no_overwrite", t_publish)

        def t_preflight():
            src = base / "source"
            src.mkdir()
            (src / "a.txt").write_text("a")
            out = base / "organized"
            pf = preflight_target(src, out)
            assert not out.exists()
            out.mkdir()
            try:
                preflight_target(src, out)
                raise AssertionError("existing target accepted")
            except TargetExistsError:
                pass
            try:
                preflight_target(src, src / "nested")
                raise AssertionError("nested target accepted")
            except PathSafetyError:
                pass
            return {"target_parent": pf.target_parent, "target_created": out.exists(), "free_bytes": pf.free_bytes}

        record("preflight_target", t_preflight)

    ok = all(c["status"] == "PASS" for c in checks)
    return {
        "status": "PASS" if ok else "FAIL",
        "platform_note": "Python os lacks dir_fd for open/link/mkdir on macOS; ctypes libc *at syscalls used instead",
        "checks": checks,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--skip-cloud-ocr", action="store_true")
    args = ap.parse_args()

    run_id = args.run_id or datetime.now(timezone.utc).strftime("p0_%Y%m%d_%H%M%S")
    out_dir = ROOT / "artifacts" / "acceptance" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)

    if not FIXTURES.exists() or not (FIXTURES / "fixtures_manifest.json").exists():
        subprocess.run([sys.executable, str(ROOT / "scripts" / "make_synthetic_fixtures.py"), str(FIXTURES)], check=True)

    checks: dict[str, dict] = {}
    for name, fn in [("magika", check_magika), ("markitdown", check_markitdown)]:
        try:
            checks[name] = fn()
        except Exception:
            checks[name] = {"status": "FAIL", "traceback": traceback.format_exc()[-2000:]}

    if args.skip_cloud_ocr:
        checks["ocr_cloud_pdf"] = {"status": "NOT_RUN", "reason": "skipped by flag"}
    else:
        try:
            checks["ocr_cloud_pdf"] = check_ocr_cloud()
        except Exception:
            checks["ocr_cloud_pdf"] = {"status": "FAIL", "traceback": traceback.format_exc()[-2000:]}

    try:
        checks["safe_fs"] = check_safe_fs()
    except Exception:
        checks["safe_fs"] = {"status": "FAIL", "traceback": traceback.format_exc()[-2000:]}

    lock_path = ROOT / "uv.lock"
    lock_sha = hashlib.sha256(lock_path.read_bytes()).hexdigest() if lock_path.exists() else None
    packages = []
    for name in KEY_PACKAGES:
        try:
            ver = imd.version(name)
        except imd.PackageNotFoundError:
            ver = None
        packages.append({"name": name, "version": ver, "license": pkg_license(name)})

    report = {
        "run_id": run_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "python": {"version": platform.python_version(), "executable": sys.executable},
        "platform": {"system": platform.system(), "release": platform.release(), "machine": platform.machine()},
        "lock_sha256": lock_sha,
        "packages": packages,
        "checks": checks,
        "summary": {
            s: sum(1 for c in checks.values() if c.get("status") == s) for s in ("PASS", "FAIL", "NOT_RUN")
        },
    }
    (out_dir / "p0_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "dependency_licenses.json").write_text(
        json.dumps(packages, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    lines = [
        f"# P0 Environment Report ({run_id})",
        "",
        f"- Generated: {report['generated_at']}",
        f"- Python: {report['python']['version']} ({report['python']['executable']})",
        f"- Platform: {report['platform']['system']} {report['platform']['release']} {report['platform']['machine']}",
        f"- uv.lock SHA-256: {lock_sha}",
        "",
        "## Check Summary",
        "",
    ]
    for name, c in checks.items():
        lines.append(f"- **{name}**: {c.get('status')}")
    lines += ["", "## Packages", "", "| Package | Version | License |", "|---|---|---|"]
    for p in packages:
        lines.append(f"| {p['name']} | {p['version']} | {p['license']} |")
    lines += ["", "## Notes", ""]
    md_info = checks.get("markitdown", {})
    if md_info.get("notes"):
        for k, v in md_info["notes"].items():
            lines.append(f"- markitdown.{k}: {v}")
    cloud = checks.get("ocr_cloud_pdf", {})
    if cloud.get("status") == "PASS":
        for it in cloud["items"]:
            lines.append(f"- cloud OCR `{it['file']}`: {it['elapsed_s']}s pages={it['pages']} model={it['model']} -> {it['text'][:160]!r}")
    lines += ["", "## Pending parameters (not yet validated performance)", ""]
    lines += [
        "- PDF sufficient-text threshold: 100 valid chars / 5% garbled ratio (initial, needs dev-set calibration)",
        "- OCR page budget: first 3 pages + last page (initial)",
        "- Model input budget: 2500 tokens target (initial)",
        "- Clustering: cosine + average linkage threshold TBD on development set",
    ]
    (out_dir / "environment_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")

    print(json.dumps({"run_id": run_id, "out_dir": str(out_dir), "summary": report["summary"],
                      "statuses": {k: v.get("status") for k, v in checks.items()}}, ensure_ascii=False, indent=2))
    return 0 if report["summary"].get("FAIL", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
