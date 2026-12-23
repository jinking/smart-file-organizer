"""P5 evaluation: Q-01..Q-10 on the locked real dev/blind dataset.

Reads the anonymized locked manifest, the per-split SQLite store and (when
present) the execution-stage evidence written by scripts/p5_review_execute.py.
Writes p5_metrics.json + p5_error_analysis.json + p5_metrics.md under the run
directory. No model calls, no writes to dataset/targets.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sqlite3
import statistics
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.p5_common import CATEGORY_EQUIV, TYPE_EQUIV  # noqa: E402

CONTENT_LABELS = {
    "招投标文件", "合同协议", "教学与考试资料", "研究报告", "学习笔记与教程", "代码与技术文档", "图片素材",
}
METADATA_LABELS = {"压缩包", "电子书"}

KEY_FIELDS = [
    "title", "document_type", "domain", "version",
    "dates.issue_date", "dates.signed_date", "dates.expiry_date",
    "identifiers.contract_number", "identifiers.document_number",
]


def norm_text(s: str) -> str:
    return re.sub(r"\s+", "", str(s or ""))


def canon_category(name: str) -> str | None:
    n = name or ""
    for label, tokens in CATEGORY_EQUIV:
        if any(tok in n for tok in tokens):
            return label
    return None


def canon_type(doc_type: str) -> str | None:
    t = doc_type or ""
    for label, tokens in TYPE_EQUIV:
        if any(tok in t for tok in tokens):
            return label
    return None


def pct(num: int | None, den: int | None) -> float | None:
    if not den:
        return None
    return round(100.0 * num / den, 2)


def load_split(run_dir: Path, split: str, manifest: dict) -> dict:
    data_dir = run_dir / "tmp" / f"appdata_{split}"
    db_path = data_dir / "organizer.sqlite"
    state_path = run_dir / f"p5_{split}_state.json"
    out: dict[str, Any] = {"split": split, "db_path": str(db_path), "has_db": db_path.exists()}
    if not db_path.exists():
        return out
    if state_path.exists():
        out["state"] = json.loads(state_path.read_text(encoding="utf-8"))
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row

    tasks = [dict(r) for r in conn.execute("select * from tasks")]
    task = tasks[0] if tasks else None
    out["task"] = task
    files = {r["id"]: dict(r) for r in conn.execute("select * from files")}
    extractions = {r["file_id"]: dict(r) for r in conn.execute("select * from extractions")}
    profiles = {r["file_id"]: dict(r) for r in conn.execute("select * from profiles")}
    decisions = {r["file_id"]: dict(r) for r in conn.execute("select * from decisions")}
    reviews = [dict(r) for r in conn.execute("select * from reviews order by timestamp")]
    # Pre-review decision snapshot (before the proxy reviewer batch-confirmed /
    # skipped items). Q-04/Q-06 are defined "before human correction", so they
    # must read the state the classifier proposed, not the post-review state.
    pre_review: dict[str, dict[str, Any]] = {}
    for rv in reviews:
        if rv.get("action") not in ("CONFIRM", "SKIP", "SET_CATEGORY"):
            continue
        sid = rv.get("subject_id")
        if not sid or sid in pre_review:
            continue
        try:
            before = json.loads(rv.get("before_json") or "{}")
        except Exception:
            before = {}
        pre_review[sid] = {
            "review_state": before.get("review_state"),
            "category_id": before.get("category_id"),
            "source": before.get("source"),
        }
    latest_tax_row = conn.execute("select * from taxonomies order by version desc limit 1").fetchone()
    taxonomy = json.loads(latest_tax_row["taxonomy_json"]) if latest_tax_row else {"categories": []}
    tax_row = dict(latest_tax_row) if latest_tax_row else None
    tax_categories = {c["category_id"]: c for c in taxonomy.get("categories", [])}
    llm_calls = [dict(r) for r in conn.execute("select * from llm_calls")]

    # manifest files joined with db state (flat dataset: relative_path == file_id)
    by_name = {f["relative_path"]: f for f in files.values()}
    records: list[dict[str, Any]] = []
    content_den = 0
    for mf in manifest["files"]:
        if mf["split"] != split:
            continue
        fid = mf["file_id"]
        f = by_name.get(fid) or {}
        ex = extractions.get(f.get("id", ""), {}) if f else {}
        pr = profiles.get(f.get("id", ""), {}) if f else {}
        de = decisions.get(f.get("id", ""), {}) if f else {}
        segments = json.loads(ex.get("segments_json") or "[]") if ex else []
        seg_text = "\n".join(s.get("text", "") for s in segments)
        pjson = json.loads(pr.get("profile_json") or "{}") if pr else {}
        review_reasons = json.loads(de.get("review_reasons_json") or "[]") if de else []
        cat = tax_categories.get(de.get("category_id")) if de else None
        cat_name = cat.get("name") if cat else None
        pre = pre_review.get(f.get("id", ""), {}) if f else {}
        pre_state = pre.get("review_state") or (de.get("review_state") if de else None)
        pre_cat_id = pre.get("category_id") if pre.get("category_id") is not None else (de.get("category_id") if de else None)
        pre_cat = tax_categories.get(pre_cat_id)
        pre_cat_name = pre_cat.get("name") if pre_cat else None
        rec = {
            "file_id": fid,
            "split": split,
            "ext": mf["ext"],
            "size": mf["size"],
            "sha256": mf["sha256"],
            "expected_label": mf["label"],
            "content_class": "content" if mf["label"] in CONTENT_LABELS else (
                "metadata" if mf["label"] in METADATA_LABELS else "other"
            ),
            "db_status": f.get("status") if f else None,
            "error": f.get("error") if f else None,
            "extraction_method": ex.get("extraction_method") if ex else None,
            "extraction_status": ex.get("extraction_status") if ex else None,
            "extraction_chars": len(seg_text.strip()),
            "extraction_warnings": json.loads(ex.get("warnings_json") or "[]") if ex else [],
            "profile_basis": pr.get("basis") if pr else None,
            "profile_needs_review": bool(pr.get("needs_review")) if pr else None,
            "profile_document_type": pjson.get("document_type") if pjson else None,
            "profile_present": bool(pr),
            "decision_category_id": de.get("category_id") if de else None,
            "decision_category_name": cat_name,
            "decision_review_state": de.get("review_state") if de else None,
            "decision_source": de.get("source") if de else None,
            "decision_review_reasons": review_reasons,
            "decision_review_state_pre": pre_state,
            "decision_category_id_pre": pre_cat_id,
            "decision_category_name_pre": pre_cat_name,
            "decision_source_pre": pre.get("source") or (de.get("source") if de else None),
        }
        records.append(rec)
        if rec["content_class"] == "content":
            content_den += 1
    out.update({
        "records": records,
        "files": files,
        "extractions": extractions,
        "profiles": profiles,
        "decisions": decisions,
        "reviews": reviews,
        "taxonomy": taxonomy,
        "taxonomy_row": tax_row,
        "llm_calls": llm_calls,
    })
    conn.close()
    return out


def evidence_metrics(split_data: dict) -> dict:
    total_claims = valid_claims = 0
    invalid_samples: list[dict] = []
    files_with_invalid = 0
    for fid, pr in split_data["profiles"].items():
        p = json.loads(pr["profile_json"])
        ex = split_data["extractions"].get(fid, {})
        segments = {s["segment_id"]: s.get("text", "") for s in json.loads(ex.get("segments_json") or "[]")}
        metadata = json.loads(ex.get("metadata_json") or "{}")
        evs = p.get("evidence") or []
        file_bad = 0
        for field in KEY_FIELDS:
            if "." in field:
                a, b = field.split(".", 1)
                val = (p.get(a) or {}).get(b) if isinstance(p.get(a), dict) else None
            else:
                val = p.get(field)
            if val in (None, "", [], {}):
                continue
            total_claims += 1
            ok = False
            for ev in evs:
                if not isinstance(ev, dict):
                    continue
                if ev.get("field") != field:
                    continue
                if ev.get("source") == "TEXT_SEGMENT":
                    seg = segments.get(ev.get("source_ref"))
                    q = norm_text(ev.get("quote"))
                    if seg is not None and q and q in norm_text(seg):
                        ok = True
                        break
                elif ev.get("source") == "METADATA":
                    ref = ev.get("source_ref")
                    if ref in ("original_name", "detected_type", "detected_mime") or (isinstance(metadata, dict) and ref in metadata):
                        ok = True
                        break
            if ok:
                valid_claims += 1
            else:
                file_bad += 1
                if len(invalid_samples) < 12:
                    invalid_samples.append({"file_id": fid, "field": field, "value_len": len(str(val))})
        if file_bad:
            files_with_invalid += 1
    return {
        "claims_total": total_claims,
        "claims_traceable": valid_claims,
        "ratio_pct": pct(valid_claims, total_claims),
        "files_with_untraceable_claim": files_with_invalid,
        "samples": invalid_samples,
    }


def build_split_metrics(split_data: dict, manifest: dict, exec_data: dict | None) -> dict:
    split = split_data["split"]
    records = split_data["records"]
    n = len(records)
    manifest_ids = {r["file_id"] for r in records}
    db_scanned = {r["relative_path"] for r in split_data["files"].values() if r["relative_path"] in manifest_ids}
    # Q-01 scan coverage: db has every manifest file with same sha256 and no extra file record
    extra_db = sorted(set(r["relative_path"] for r in split_data["files"].values()) - manifest_ids)
    sha_by_path = {r["relative_path"]: (r.get("sha256") or "") for r in split_data["files"].values()}
    sha_ok = sum(1 for r in records if sha_by_path.get(r["file_id"]) == r["sha256"])
    q01 = {
        "denominator": n,
        "scanned": len(db_scanned),
        "sha_matched": sha_ok,
        "extra_db_files": extra_db,
        "pct": pct(len(db_scanned), n) if n else None,
        "pass": n > 0 and len(db_scanned) == n and sha_ok == n and not extra_db,
    }

    content = [r for r in records if r["content_class"] == "content"]
    meta = [r for r in records if r["content_class"] == "metadata"]

    # Q-02 effective content extraction (docs/04_TEST_ACCEPTANCE.md Q-02):
    # "足以支持语义理解且经审核的提取结果 / 已声明支持的内容可解析文件（失败计入分母）".
    # SUCCESS and PARTIAL (known truncation/sampling, e.g. OCR page budget) both count as
    # effective when >=80 chars were extracted and the file was profiled (PROFILED).
    # Strict SUCCESS-only count is reported separately.
    def q02_effective(r: dict) -> bool:
        return (
            r["extraction_status"] in ("SUCCESS", "PARTIAL")
            and r["extraction_chars"] >= 80
            and r["db_status"] == "PROFILED"
        )

    q02_good = [r for r in content if q02_effective(r)]
    q02_strict = [r for r in content if r["extraction_status"] == "SUCCESS" and r["extraction_chars"] >= 80 and r["db_status"] == "PROFILED"]
    q02_partial_counted = [r for r in q02_good if r["extraction_status"] == "PARTIAL"]
    q02_partial_short = [r for r in content if r["extraction_status"] == "PARTIAL" and r["extraction_chars"] < 80]
    q02_failed = [r for r in content if r["extraction_status"] in ("FAILED", "UNKNOWN", "METADATA_ONLY", None)]
    q02_low = [r for r in content if r["extraction_status"] == "SUCCESS" and r["extraction_chars"] < 80]
    q02 = {
        "denominator": len(content),
        "numerator": len(q02_good),
        "pct": pct(len(q02_good), len(content)),
        "method": "extraction_status in (SUCCESS, PARTIAL) and chars>=80 and status=PROFILED",
        "strict_success_numerator": len(q02_strict),
        "strict_success_pct": pct(len(q02_strict), len(content)),
        "partial_counted": len(q02_partial_counted),
        "partial_but_short": len(q02_partial_short),
        "failed_or_metadata_only": len(q02_failed),
        "success_but_short": len(q02_low),
        "pass": pct(len(q02_good), len(content)) is not None and pct(len(q02_good), len(content)) >= 95.0,
    }

    # Q-03 document_type accuracy (content-parseable only)
    def type_correct(r: dict) -> bool:
        if not r["profile_present"]:
            return False
        ct = canon_type(r["profile_document_type"] or "")
        return ct == r["expected_label"]

    # A metadata class has no fine document type; evaluate separately with label semantics.
    def type_correct_meta(r: dict) -> bool:
        if not r["profile_present"]:
            return False
        ct = canon_type(r["profile_document_type"] or "")
        return ct == r["expected_label"]

    q03_good = [r for r in content if type_correct(r)]
    q03 = {
        "denominator": len(content),
        "numerator": len(q03_good),
        "pct": pct(len(q03_good), len(content)),
        "pass": pct(len(q03_good), len(content)) is not None and pct(len(q03_good), len(content)) >= 95.0,
    }

    # Q-04 pre-review category accuracy
    def cat_correct(r: dict) -> bool:
        mapped = canon_category(r["decision_category_name_pre"] or "")
        return r["decision_review_state_pre"] == "PROPOSED" and mapped == r["expected_label"]

    def cat_correct_meta(r: dict) -> bool:
        mapped = canon_category(r["decision_category_name_pre"] or "")
        return r["decision_review_state_pre"] == "PROPOSED" and mapped == r["expected_label"]

    q04_good = [r for r in content if cat_correct(r)]
    meta_good = [r for r in meta if cat_correct_meta(r)]
    proposed_content = [r for r in content if r["decision_review_state_pre"] == "PROPOSED"]
    q04 = {
        "denominator_content": len(content),
        "numerator_content": len(q04_good),
        "pct_content": pct(len(q04_good), len(content)),
        "pass": pct(len(q04_good), len(content)) is not None and pct(len(q04_good), len(content)) >= 90.0,
        "metadata_denominator": len(meta),
        "metadata_numerator": len(meta_good),
        "metadata_pct": pct(len(meta_good), len(meta)),
        "overall_denominator": len(content) + len(meta),
        "overall_numerator": len(q04_good) + len(meta_good),
        "overall_pct": pct(len(q04_good) + len(meta_good), len(content) + len(meta)),
        "abstain_or_needs_review_content": sum(1 for r in content if r["decision_review_state_pre"] == "NEEDS_REVIEW"),
        "auto_covered_content": len(proposed_content),
        "accuracy_among_proposed_pct": pct(len(q04_good), len(proposed_content)),
        "pre_review_source": "reviews.before_json (first CONFIRM/SKIP/SET_CATEGORY per file)",
    }

    # Q-05 traceability
    q05 = evidence_metrics(split_data)
    q05["pass"] = q05["claims_total"] > 0 and q05["claims_traceable"] == q05["claims_total"]

    # Q-06 per-item review ratio (content-parseable)
    need_review = [r for r in content if r["decision_review_state_pre"] == "NEEDS_REVIEW"]
    skipped_content = [r for r in content if r["decision_review_state_pre"] == "SKIPPED"]
    meta_need = [r for r in meta if r["decision_review_state_pre"] == "NEEDS_REVIEW"]
    q06 = {
        "denominator": len(content),
        "numerator": len(need_review),
        "pct": pct(len(need_review), len(content)),
        "pass": pct(len(need_review), len(content)) is not None and pct(len(need_review), len(content)) <= 20.0,
        "skipped_content": len(skipped_content),
        "metadata_need_review": len(meta_need),
        "metadata_denominator": len(meta),
        "review_reason_counts": dict(collections.Counter(
            rr for r in need_review for rr in (r["decision_review_reasons"] or []) if isinstance(rr, str)
        ).most_common(10)),
    }

    # tokens / latency / calls
    calls = split_data["llm_calls"]
    lat = sorted(c["latency_s"] for c in calls if c.get("latency_s") is not None)
    by_kind = collections.Counter(c["kind"] for c in calls)
    tokens = {
        "calls": len(calls),
        "failed_calls": sum(1 for c in calls if c.get("error")),
        "cached_calls": sum(1 for c in calls if c.get("cached")),
        "by_kind": dict(by_kind),
        "prompt_tokens": sum(c.get("prompt_tokens") or 0 for c in calls),
        "completion_tokens": sum(c.get("completion_tokens") or 0 for c in calls),
        "total_tokens": sum(c.get("total_tokens") or 0 for c in calls),
        "tokens_per_file_total": round(sum(c.get("total_tokens") or 0 for c in calls) / max(1, n), 1),
        "tokens_per_profiled_file": round(
            sum((c.get("total_tokens") or 0) for c in calls if c["kind"] == "document_profile") / max(1, len(split_data["profiles"])), 1
        ),
        "latency_p50_s": round(statistics.median(lat), 2) if lat else None,
        "latency_p95_s": round(lat[int(0.95 * (len(lat) - 1))], 2) if lat else None,
        "latency_total_s": round(sum(lat), 1),
    }
    st = split_data.get("state") or {}
    wall = None
    wall_note = None
    if st.get("started_at") and st.get("finished_at"):
        from datetime import datetime

        try:
            t0 = datetime.fromisoformat(st["started_at"]); t1 = datetime.fromisoformat(st["finished_at"])
            span = (t1 - t0).total_seconds()
            if span <= 6 * 3600:
                wall = round(span, 1)
            else:
                wall_note = f"end-to-end span {round(span)}s includes pauses/resumes and re-runs; not reported as wall clock"
        except Exception:
            wall = st.get("analysis", {}).get("elapsed_s")
    prof_lat = [c["latency_s"] for c in calls if c["kind"] == "document_profile" and c.get("latency_s") is not None and not c.get("error")]
    prof_comp = [c.get("completion_tokens") or 0 for c in calls if c["kind"] == "document_profile" and not c.get("error")]
    tokens["latency_sum_s"] = round(sum(lat), 1) if lat else None
    tokens["profile_latency_avg_s"] = round(statistics.mean(prof_lat), 1) if prof_lat else None
    tokens["profile_completion_tokens_avg"] = round(statistics.mean(prof_comp), 0) if prof_comp else None

    # post-execution metrics if evidence exists
    q07 = q08 = q09 = q10 = None
    if exec_data:
        q07 = exec_data.get("q07")
        q08 = exec_data.get("q08")
        q09 = exec_data.get("q09")
        q10 = exec_data.get("q10")

    # per-file error analysis
    errors: list[dict] = []
    for r in records:
        issues: list[dict] = []
        if r["db_status"] in ("ERROR", "SKIPPED", None):
            issues.append({"code": "FILE_NOT_PROFILED", "detail": f"status={r['db_status']} error={str(r['error'])[:120]}"})
        if r["content_class"] == "content":
            if not q02_effective(r):
                issues.append({
                    "code": "EXTRACTION_NOT_EFFECTIVE",
                    "detail": f"{r['extraction_method']}/{r['extraction_status']} chars={r['extraction_chars']} warnings={r['extraction_warnings'][:3]}",
                })
            if not type_correct(r):
                issues.append({"code": "DOCUMENT_TYPE_MISMATCH", "detail": f"expected={r['expected_label']} got={r['profile_document_type']}"})
            if not cat_correct(r):
                if r["decision_review_state_pre"] == "NEEDS_REVIEW":
                    code = "CATEGORY_NEEDS_REVIEW"
                elif r["decision_review_state_pre"] == "SKIPPED":
                    code = "CATEGORY_SKIPPED"
                else:
                    code = "CATEGORY_MISMATCH"
                issues.append({
                    "code": code,
                    "detail": f"expected={r['expected_label']} category={r['decision_category_name_pre']} mapped={canon_category(r['decision_category_name_pre'] or '')} state={r['decision_review_state_pre']} source={r['decision_source_pre']}",
                })
        elif r["content_class"] == "metadata":
            if not cat_correct_meta(r):
                issues.append({
                    "code": "METADATA_CATEGORY_MISMATCH",
                    "detail": f"expected={r['expected_label']} category={r['decision_category_name_pre']} mapped={canon_category(r['decision_category_name_pre'] or '')} state={r['decision_review_state_pre']}",
                })
        if issues:
            errors.append({
                "file_id": r["file_id"], "ext": r["ext"], "expected_label": r["expected_label"],
                "issues": issues,
            })

    # category / taxonomy audit
    cats = split_data["taxonomy"].get("categories", [])
    tax_names = [c.get("name") for c in cats]
    cat_by_id = {c.get("category_id"): c for c in cats}

    def _depth(c: dict) -> int:
        d, p, seen = 1, c.get("parent_id"), set()
        while p and p in cat_by_id and p not in seen:
            seen.add(p); d += 1; p = cat_by_id[p].get("parent_id")
        return d

    depths = {c.get("category_id"): _depth(c) for c in cats}
    names_lower = [re.sub(r"\s+", "", (x or "")).lower() for x in tax_names]
    tax_audit = {
        "version": split_data["taxonomy_row"]["version"] if split_data["taxonomy_row"] else None,
        "primary_dimension": split_data["taxonomy"].get("primary_dimension"),
        "rationale": split_data["taxonomy"].get("rationale"),
        "category_count": len(cats),
        "max_depth": max((depths.get(c.get("category_id"), 1) for c in cats), default=0),
        "duplicate_names": sorted({n for n in tax_names if tax_names.count(n) > 1}),
        "categories": [
            {
                "category_id": c.get("category_id"), "name": c.get("name"), "parent_id": c.get("parent_id"),
                "depth": depths.get(c.get("category_id"), 1),
                "mapped_label": canon_category(c.get("name") or ""),
                "definition": (c.get("definition") or "")[:160],
            }
            for c in cats
        ],
        "files_without_category": sum(1 for r in content if not r["decision_category_id_pre"]),
        "category_usage": {},
    }
    usage = collections.Counter(r["decision_category_name_pre"] or "(none)" for r in records)
    tax_audit["category_usage"] = dict(usage.most_common())

    return {
        "split": split,
        "task_id": (split_data.get("task") or {}).get("id"),
        "task_state": (split_data.get("task") or {}).get("state"),
        "dataset": {
            "total": n, "content_parseable": len(content), "metadata_only": len(meta),
            "by_ext": dict(sorted(collections.Counter(r["ext"] for r in records).items())),
            "by_label": dict(sorted(collections.Counter(r["expected_label"] for r in records).items())),
        },
        "q01": q01, "q02": q02, "q03": q03, "q04": q04, "q05": q05, "q06": q06,
        "q07": q07, "q08": q08, "q09": q09, "q10": q10,
        "tokens_latency": tokens,
        "wall_clock_s": wall,
        "wall_clock_note": wall_note,
        "taxonomy_audit": tax_audit,
        "errors": errors,
        "error_counts": dict(collections.Counter(i["code"] for e in errors for i in e["issues"]).most_common()),
    }


def render_md(result: dict) -> str:
    lines: list[str] = []
    add = lines.append
    add("# P5 真实开发集与盲测验收：指标明细\n")
    add(f"运行：`{result['run_id']}`　数据集摘要：`{result['dataset_digest'][:16]}…`　模型：`{result['model']}`　OCR：`{result['ocr']}`\n")
    add("> 本条命令由 `scripts/p5_evaluate.py` 自动生成。盲测（blind）为主指标；dev 仅作对照。标签在任何模型调用前锁定（`p5_labels_locked.json`）。\n")
    for split in ("blind", "dev"):
        m = result["splits"].get(split)
        if not m:
            add(f"\n## {split}: 无数据\n")
            continue
        add(f"\n## {split.upper()}（{m['dataset']['total']} 份，内容可解析 {m['dataset']['content_parseable']}，元数据类 {m['dataset']['metadata_only']}）\n")
        add("| 指标 | 分子/分母 | 结果 | 目标 | 判定 |")
        add("|---|---|---|---|---|")

        def row(qid, name, num, den, p, target, ok):
            res = "N/A" if p is None else f"{p}%"
            verdict = "PASS" if ok else "FAIL"
            add(f"| {qid} {name} | {num}/{den} | {res} | {target} | {verdict} |")

        q = m["q01"]; row("Q-01", "扫描覆盖率", q["scanned"], q["denominator"], q["pct"], "100%", bool(q["pass"]))
        q = m["q02"]; row("Q-02", "有效内容提取率", q["numerator"], q["denominator"], q["pct"], "≥95%", bool(q["pass"]))
        add(f"| Q-02 仅 SUCCESS 口径（另报） | {q.get('strict_success_numerator')}/{q['denominator']} | {q.get('strict_success_pct')}% | — | — |")
        add(f"  - Q-02 分解：PARTIAL（文本≥80 且已画像）{q.get('partial_counted', 0)} 份；失败/仅元数据 {q['failed_or_metadata_only']} 份；文本过短 {q['success_but_short'] + q.get('partial_but_short', 0)} 份")
        q = m["q03"]; row("Q-03", "文件类型识别准确率", q["numerator"], q["denominator"], q["pct"], "≥95%", bool(q["pass"]))
        q = m["q04"]; row("Q-04", "归类准确率(人工修正前, 内容类)", q["numerator_content"], q["denominator_content"], q["pct_content"], "≥90%", bool(q["pass"]))
        add(f"| Q-04 元数据类另报 | {q['metadata_numerator']}/{q['metadata_denominator']} | {q['metadata_pct']}% | — | — |")
        add(f"| Q-04 总体另报 | {q['overall_numerator']}/{q['overall_denominator']} | {q['overall_pct']}% | — | — |")
        q = m["q05"]; row("Q-05", "已确认关键字段可追溯率", q["claims_traceable"], q["claims_total"], q["ratio_pct"], "100%", bool(q["pass"]))
        q = m["q06"]; row("Q-06", "人工审核比例(内容类 NEEDS_REVIEW)", q["numerator"], q["denominator"], q["pct"], "≤20%", bool(q["pass"]))
        for qid, name, target, ok_key in (("Q-07", "命名规则通过率", "100%", "pass"), ("Q-08", "原始文件保留率", "100%", "pass"), ("Q-09", "输出完整性", "100%", "pass"), ("Q-10", "未授权写入/源变更/覆盖", "0", "pass")):
            q = m.get({"Q-07": "q07", "Q-08": "q08", "Q-09": "q09", "Q-10": "q10"}[qid])
            if not q:
                add(f"| {qid} {name} | 未执行 | — | {target} | NOT_RUN |")
            elif qid == "Q-10":
                add(f"| {qid} {name} | 违规 {q.get('violations')} 次 | {'PASS' if q.get(ok_key) else 'FAIL'} | {target} | {'PASS' if q.get(ok_key) else 'FAIL'} |")
            else:
                add(f"| {qid} {name} | {q.get('numerator')}/{q.get('denominator')} | {q.get('pct')}% | {target} | {'PASS' if q.get(ok_key) else 'FAIL'} |")
        tl = m["tokens_latency"]
        add(f"\n- LLM 调用 {tl['calls']} 次（失败 {tl['failed_calls']}，缓存 {tl['cached_calls']}），按类型 {tl['by_kind']}；tokens: prompt {tl['prompt_tokens']} / completion {tl['completion_tokens']} / total {tl['total_tokens']}；每文件均值 {tl['tokens_per_file_total']}（仅画像 {tl['tokens_per_profiled_file']}）；调用延迟 P50 {tl['latency_p50_s']}s / P95 {tl['latency_p95_s']}s；总墙钟 {m['wall_clock_s']}s")
        add(f"- 错误分类统计：{m['error_counts'] or '无'}")
        ta = m["taxonomy_audit"]
        add(f"- 分类体系：{ta['category_count']} 类，主维度「{ta['primary_dimension']}」，最大深度 {ta['max_depth']}，重名 {ta['duplicate_names'] or '无'}，无类文件 {ta['files_without_category']}")
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default="p5_20261222")
    ap.add_argument("--out-root", default=str(ROOT / "artifacts" / "acceptance"))
    args = ap.parse_args()
    run_dir = Path(args.out_root) / args.run_id
    manifest = json.loads((run_dir / "p5_labels_locked.json").read_text(encoding="utf-8"))

    result: dict[str, Any] = {
        "run_id": args.run_id,
        "dataset_digest": manifest["labels_digest"],
        "goal": manifest["goal"],
        "model": "MiniMax-M3.1-Flash",
        "ocr": "PaddleOCR-VL-1.8",
        "splits": {},
    }
    error_analysis: dict[str, Any] = {}
    for split in ("blind", "dev"):
        sd = load_split(run_dir, split, manifest)
        if not sd.get("has_db"):
            result["splits"][split] = None
            continue
        exec_path = run_dir / f"p5_{split}_execution.json"
        exec_data = json.loads(exec_path.read_text(encoding="utf-8")) if exec_path.exists() else None
        metrics = build_split_metrics(sd, manifest, exec_data)
        result["splits"][split] = metrics
        error_analysis[split] = {"errors": metrics["errors"], "error_counts": metrics["error_counts"]}

    (run_dir / "p5_metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    (run_dir / "p5_error_analysis.json").write_text(json.dumps(error_analysis, ensure_ascii=False, indent=1), encoding="utf-8")
    (run_dir / "p5_metrics.md").write_text(render_md(result), encoding="utf-8")
    for split in ("blind", "dev"):
        m = result["splits"].get(split)
        if m:
            print(split, "Q-01", m["q01"]["pct"], "Q-02", m["q02"]["pct"], "Q-03", m["q03"]["pct"], "Q-04", m["q04"]["pct_content"],
                  "Q-05", m["q05"]["ratio_pct"], "Q-06", m["q06"]["pct"], "errors", m["error_counts"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
