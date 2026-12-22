"""P1 acceptance verification: real scan -> extract -> MiniMax profile -> cache checks.

Writes artifacts/acceptance/<run_id>/p1_report.{json,md}, files.json, profiles.json.
Uses only synthetic fixtures. Never writes to the source dataset.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.config import load_config  # noqa: E402
from backend.pipeline.analyze import analyze_task, create_task, task_summary  # noqa: E402
from backend.profiling.prompts import list_prompts  # noqa: E402
from backend.profiling.profiler import schema_version  # noqa: E402
from backend.storage import Store  # noqa: E402
from tests.p1.util import FIXTURES, snapshot_tree, write_file  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build_dataset(dataset: Path) -> None:
    if dataset.exists():
        shutil.rmtree(dataset)
    dataset.mkdir(parents=True)
    mapping = {
        "contract_zh.docx": "合同/设备采购合同.docx",
        "normal_zh.pdf": "合同/设备采购合同.pdf",
        "scanned_zh.pdf": "扫描件/扫描合同.pdf",
        "scan_zh.png": "扫描件/扫描图片.png",
        "notes_zh.txt": "笔记/会议纪要.txt",
        "archive.zip": "归档/资料.zip",
        "legacy_zh.doc": "旧版/legacy.doc",
    }
    for src_name, rel in mapping.items():
        dest = dataset / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(FIXTURES / src_name, dest)
    real = (FIXTURES / "contract_zh.docx").read_bytes()
    write_file(dataset, "坏件/broken.docx", real[: len(real) // 2])
    write_file(dataset, "未知/blob.xyz", bytes([0x80, 0x81, 0xFF, 0xFE, 0x00, 0x90, 0x8D] * 40))
    os.symlink(dataset / "笔记" / "会议纪要.txt", dataset / "链接.txt")
    write_file(dataset, "Demo.app/Contents/info.txt", "bundle inner")


def _file_rows(store: Store, task_id: str) -> list[dict]:
    rows = []
    for f in store.list_files(task_id):
        ex = store.get_extraction(f["id"])
        prof = store.get_profile(f["id"])
        row = {
            "id": f["id"],
            "relative_path": f["relative_path"],
            "kind": f["kind"],
            "status": f["status"],
            "detected_type": f["detected_type"],
            "size": f["size"],
            "sha256": f["sha256"],
            "skip_reason": f["skip_reason"],
            "error": f["error"],
            "extraction": None,
            "profile": None,
        }
        if ex:
            row["extraction"] = {
                "method": ex["extraction_method"],
                "status": ex["extraction_status"],
                "segments": len(ex["segments"]),
                "warnings": ex["warnings"],
                "extractor_version": ex["extractor_version"],
            }
        if prof:
            d = prof["profile"]
            meta = prof["request_meta"]
            row["profile"] = {
                "model": prof["model"],
                "prompt_version": prof["prompt_version"],
                "cache_key": prof["cache_key"],
                "cache_hit": bool(meta.get("cache_hit")),
                "document_type": d.get("document_type"),
                "title": d.get("title"),
                "basis": d.get("basis"),
                "needs_review": d.get("needs_review"),
                "review_reasons": d.get("review_reasons"),
                "evidence_count": len(d.get("evidence", [])),
                "evidence_validation": meta.get("evidence_validation"),
                "usage": meta.get("usage"),
                "latency_s": meta.get("latency_s"),
                "attempts": meta.get("attempts"),
                "repaired": meta.get("repaired"),
                "sampling": meta.get("sampling"),
                "contract_number": d.get("identifiers", {}).get("contract_number"),
            }
        rows.append(row)
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default="p1_20261222")
    ap.add_argument("--skip-live", action="store_true", help="local-only smoke without remote calls")
    args = ap.parse_args()

    out_dir = ROOT / "artifacts" / "acceptance" / args.run_id
    tmp_dir = out_dir / "tmp"
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    data_dir = tmp_dir / "data"
    if data_dir.exists():
        shutil.rmtree(data_dir)
    dataset = tmp_dir / "dataset"
    _build_dataset(dataset)

    cfg = load_config()
    cfg.data_dir = data_dir
    store = Store(cfg.db_path)

    report: dict = {
        "run_id": args.run_id,
        "stage": "P1",
        "model": cfg.llm.model,
        "base_url": cfg.llm.base_url,
        "prompt_versions": {p.name: p.version for p in list_prompts()},
        "schema_version": schema_version(),
        "lock_sha256": _sha(ROOT / "uv.lock") if (ROOT / "uv.lock").exists() else None,
        "git_commit": subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True
        ).stdout.strip() or None,
        "checks": {},
    }

    before = snapshot_tree(dataset)
    siblings_before = sorted(p.name for p in tmp_dir.iterdir())

    # ---------------- task A: real analysis ----------------
    task_a = create_task(store, cfg, dataset, goal="整理医疗设备采购资料", consent_remote=False)
    res_a = analyze_task(store, cfg, task_a["id"], consent_remote=not args.skip_live)
    rows_a = _file_rows(store, task_a["id"])
    after_a = snapshot_tree(dataset)
    siblings_after = sorted(p.name for p in tmp_dir.iterdir())
    report["checks"]["source_unchanged"] = {
        "status": "PASS" if before == after_a else "FAIL",
        "files": len(before["files"]),
        "dirs": len(before["dirs"]),
    }
    report["checks"]["no_target_or_extra_siblings"] = {
        "status": "PASS" if siblings_before == siblings_after else "FAIL",
        "siblings": siblings_after,
    }
    report["task_a"] = {
        "task_id": task_a["id"],
        "result": res_a.to_dict(),
        "summary": task_summary(store, task_a["id"]),
        "files": rows_a,
    }

    # ---------------- task B: same source -> cache hits ----------------
    task_b = create_task(store, cfg, dataset, goal="整理医疗设备采购资料", consent_remote=False)
    res_b = analyze_task(store, cfg, task_b["id"], consent_remote=not args.skip_live)
    stats_b = store.llm_call_stats(task_b["id"])
    expected_profiles = res_a.counts["profiles"]
    report["checks"]["cache_hit_same_source"] = {
        "status": "PASS" if (stats_b["real_calls"] == 0 and stats_b["cached_calls"] == expected_profiles) else "FAIL",
        "task_b_real_calls": stats_b["real_calls"],
        "task_b_cached_calls": stats_b["cached_calls"],
        "expected_profiles": expected_profiles,
        "task_b_state": res_b.state,
    }

    # ---------------- task C: same content, different path -> cache miss ----------------
    dataset_c = tmp_dir / "dataset_changed_path"
    if dataset_c.exists():
        shutil.rmtree(dataset_c)
    dest = dataset_c / "其他目录" / "会议纪要.txt"
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURES / "notes_zh.txt", dest)
    task_c = create_task(store, cfg, dataset_c, consent_remote=False)
    res_c = analyze_task(store, cfg, task_c["id"], consent_remote=not args.skip_live)
    stats_c = store.llm_call_stats(task_c["id"])
    rows_c = _file_rows(store, task_c["id"])
    note_a = next(r for r in rows_a if r["relative_path"] == "笔记/会议纪要.txt")
    note_c = next(r for r in rows_c if r["relative_path"] == "其他目录/会议纪要.txt")
    key_a = note_a["profile"]["cache_key"] if note_a["profile"] else None
    key_c = note_c["profile"]["cache_key"] if note_c["profile"] else None
    report["checks"]["cache_miss_changed_path"] = {
        "status": "PASS" if (stats_c["real_calls"] == 1 and stats_c["cached_calls"] == 0 and key_a != key_c) else "FAIL",
        "task_c_real_calls": stats_c["real_calls"],
        "task_c_cached_calls": stats_c["cached_calls"],
        "cache_key_task_a": key_a,
        "cache_key_task_c": key_c,
        "state": res_c.state,
    }

    # ---------------- aggregate checks ----------------
    by_rel = {r["relative_path"]: r for r in rows_a}
    checks = report["checks"]
    checks["scan_coverage"] = {
        "status": "PASS" if res_a.counts["files_total"] == 11 and by_rel["链接.txt"]["status"] == "EXCLUDED"
        and by_rel["Demo.app"]["status"] == "SKIPPED" else "FAIL",
        "files_total": res_a.counts["files_total"],
        "by_kind": res_a.counts["by_kind"],
        "by_status": res_a.counts["by_status"],
    }
    checks["extraction_routes"] = {
        "status": "PASS"
        if by_rel["合同/设备采购合同.docx"]["extraction"]["method"] == "markitdown"
        and by_rel["扫描件/扫描合同.pdf"]["extraction"]["method"] == "paddleocr"
        and by_rel["扫描件/扫描图片.png"]["extraction"]["method"] == "paddleocr"
        and by_rel["归档/资料.zip"]["extraction"]["method"] == "metadata"
        and by_rel["坏件/broken.docx"]["extraction"]["status"] == "FAILED"
        else "FAIL",
        "methods": {r["relative_path"]: (r["extraction"] or {}).get("method") for r in rows_a if r["extraction"]},
    }
    checks["profile_contract"] = {
        "status": "PASS"
        if res_a.state == "REVIEW_READY"
        and res_a.counts["profiles"] == 8
        and all(
            r["profile"]["cache_key"] and r["profile"]["prompt_version"].startswith("P01_profile@")
            for r in rows_a
            if r["profile"]
        )
        else "FAIL",
        "profiles": res_a.counts["profiles"],
        "needs_review": res_a.counts["profiles_needs_review"],
        "llm": res_a.counts["llm"],
    }
    checks["contract_number_extracted"] = {
        "status": "PASS"
        if (by_rel["合同/设备采购合同.docx"]["profile"] or {}).get("contract_number") == "HT-2026-001"
        and (by_rel["扫描件/扫描合同.pdf"]["profile"] or {}).get("contract_number") == "HT-2026-001"
        else "FAIL",
        "docx": (by_rel["合同/设备采购合同.docx"]["profile"] or {}).get("contract_number"),
        "scanned_pdf": (by_rel["扫描件/扫描合同.pdf"]["profile"] or {}).get("contract_number"),
    }

    report["status"] = "PASS" if all(c["status"] == "PASS" for c in checks.values()) else "FAIL"
    report["summary"] = {k: v["status"] for k, v in checks.items()}

    (out_dir / "p1_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "files.json").write_text(json.dumps(rows_a, ensure_ascii=False, indent=2), encoding="utf-8")
    profiles = []
    for r in rows_a:
        prof = store.get_profile(r["id"]) if r["id"] else None
        if prof:
            profiles.append({"file_id": r["id"], "relative_path": r["relative_path"], "profile": prof})
    (out_dir / "profiles.json").write_text(json.dumps(profiles, ensure_ascii=False, indent=2), encoding="utf-8")

    lines = [
        f"# P1 验收报告（{args.run_id}）",
        "",
        f"- 结论：**{report['status']}**",
        f"- 模型：{cfg.llm.model} @ {cfg.llm.base_url}",
        f"- 提示词版本：" + "，".join(f"{p.name}={p.version}" for p in list_prompts()),
        f"- Schema 版本：{report['schema_version']}；uv.lock SHA-256：{report['lock_sha256']}",
        f"- git commit：{report['git_commit']}",
        "",
        "## 检查项",
        "",
        "| 检查 | 结果 | 说明 |",
        "|---|---|---|",
    ]
    for k, v in checks.items():
        detail = {kk: vv for kk, vv in v.items() if kk != "status"}
        lines.append(f"| {k} | {v['status']} | `{json.dumps(detail, ensure_ascii=False)[:260]}` |")
    lines += [
        "",
        "## 逐文件结果（任务 A）",
        "",
        "| 路径 | 文件状态 | 解析 | 画像 | 标题 | 合同号 | 待审 |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows_a:
        ex = r["extraction"] or {}
        pr = r["profile"] or {}
        lines.append(
            f"| {r['relative_path']} | {r['status']} | {ex.get('method','-')}/{ex.get('status','-')} | "
            f"{'有' if pr else '-'} | {pr.get('title') or '-'} | {pr.get('contract_number') or '-'} | "
            f"{pr.get('needs_review','-')} |"
        )
    lines += [
        "",
        "## 缓存与 LLM 统计",
        "",
        f"- 任务 A：{json.dumps(res_a.counts['llm'], ensure_ascii=False)}",
        f"- 任务 B（同源）：real={stats_b['real_calls']} cached={stats_b['cached_calls']}",
        f"- 任务 C（同内容不同路径）：real={stats_c['real_calls']} cached={stats_c['cached_calls']}",
        "",
    ]
    (out_dir / "p1_report.md").write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps({"status": report["status"], "summary": report["summary"], "out_dir": str(out_dir)}, ensure_ascii=False, indent=2))
    store.close()
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
