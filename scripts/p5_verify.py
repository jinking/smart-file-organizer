"""P5 acceptance verifier: re-checks locked dataset, metrics, execution evidence,
privacy (no source filenames in committed artifacts) and emits p5_verify.json.

Usage:
    .venv/bin/python scripts/p5_verify.py --run-id p5_20261222
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]


def check(checks: list[dict], name: str, ok: bool, detail: Any) -> None:
    checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default="p5_20261222")
    ap.add_argument("--out-root", default=str(ROOT / "artifacts" / "acceptance"))
    args = ap.parse_args()
    run_dir = Path(args.out_root) / args.run_id
    checks: list[dict] = []

    manifest = json.loads((run_dir / "p5_labels_locked.json").read_text(encoding="utf-8"))
    digest_ok = hashlib.sha256(
        json.dumps(manifest["files"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest() == manifest["labels_digest"]
    check(checks, "labels_digest_self_consistent", digest_ok, {"labels_digest": manifest["labels_digest"]})
    check(
        checks,
        "dataset_scale",
        manifest["counts"]["total"] >= 200 and manifest["counts"]["by_split"].get("blind", 0) >= 100,
        manifest["counts"],
    )

    metrics = json.loads((run_dir / "p5_metrics.json").read_text(encoding="utf-8"))
    report = json.loads((run_dir / "p5_report.json").read_text(encoding="utf-8"))
    blind = metrics["splits"].get("blind")
    dev = metrics["splits"].get("dev")
    check(checks, "blind_metrics_present", bool(blind), {"task_id": (blind or {}).get("task_id")})
    check(checks, "dev_metrics_present", bool(dev), {"task_id": (dev or {}).get("task_id")})

    # locked digest recorded by both runs equals manifest digest
    for sp in ("dev", "blind"):
        st = json.loads((run_dir / f"p5_{sp}_state.json").read_text(encoding="utf-8"))
        check(
            checks,
            f"{sp}_run_used_locked_labels",
            st.get("labels_digest") == manifest["labels_digest"] and st.get("source_unchanged") is True,
            {"labels_digest": st.get("labels_digest"), "source_unchanged": st.get("source_unchanged")},
        )

    # real model evidence
    for sp in ("blind", "dev"):
        m = metrics["splits"].get(sp) or {}
        tl = m.get("tokens_latency") or {}
        check(
            checks,
            f"{sp}_real_model_calls",
            tl.get("calls", 0) > 0 and tl.get("by_kind", {}).get("document_profile", 0) > 0 and tl.get("by_kind", {}).get("taxonomy", 0) > 0,
            {"calls": tl.get("calls"), "by_kind": tl.get("by_kind"), "total_tokens": tl.get("total_tokens")},
        )
        ex_path = run_dir / f"p5_{sp}_execution.json"
        ex = json.loads(ex_path.read_text(encoding="utf-8")) if ex_path.exists() else None
        check(
            checks,
            f"{sp}_isolated_execution_completed",
            bool(ex) and ex["report"]["state"] == "COMPLETED" and ex["report"]["counts"]["closed"] is True
            and ex["q10"]["violations"] == 0 and ex["preconfirm"]["target_existed_before_approval"] is False
            and not ex["preconfirm"]["source_changed"],
            {
                "state": (ex or {}).get("report", {}).get("state"),
                "outcome": (ex or {}).get("report", {}).get("outcome"),
                "counts": (ex or {}).get("report", {}).get("counts"),
                "approval_channel": (ex or {}).get("report", {}).get("approval", {}).get("channel"),
                "q10": (ex or {}).get("q10"),
            },
        )
        if ex:
            src_ok = ex["q08"]["pass"] and ex["q09"]["pass"] and ex["q07"]["pass"]
            check(checks, f"{sp}_copy_hashes_and_source_retention", bool(src_ok), {"q07": ex["q07"]["pct"], "q08": ex["q08"]["pct"], "q09": ex["q09"]["pct"]})

    # verdict recomputation
    if blind:
        safety_keys = ("q01", "q07", "q08", "q09", "q10")
        quality_keys = ("q02", "q03", "q04", "q05", "q06")
        safety_ok = all(bool(blind.get(k, {}).get("pass")) for k in safety_keys) and (not dev or all(bool(dev.get(k, {}).get("pass")) for k in safety_keys))
        quality_ok = all(bool(blind.get(k, {}).get("pass")) for k in quality_keys)
        expect = "FAIL" if not safety_ok else ("PASS" if quality_ok else "CONDITIONAL")
        check(checks, "verdict_matches_gates", report["verdict"] == expect, {"verdict": report["verdict"], "expected": expect})
        check(checks, "safety_gates_all_pass", safety_ok, {k: bool(blind.get(k, {}).get("pass")) for k in safety_keys})
    else:
        check(checks, "verdict_not_run", report["verdict"] == "NOT_RUN", {"verdict": report["verdict"]})

    # privacy: source filenames from private mapping must not appear in committed p5 artifact files
    mapping_path = run_dir / "tmp" / "private_mapping.json"
    if mapping_path.exists():
        mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
        # Exclude this verify report itself (it must not echo the leaked names
        # it detects, otherwise the scan becomes self-referential).
        committed = [p for p in run_dir.iterdir() if p.is_file() and p.name != "p5_verify.json"]
        blob = "\n".join(p.read_text(encoding="utf-8", errors="ignore") for p in committed)
        leaks = []
        for row in mapping:
            src = row["source_relative_path"]
            stem = Path(src).stem
            for tok in {src, stem}:
                # The repo directory name itself is not private (it appears in every
                # absolute path in logs); skip it as a false positive.
                if tok == ROOT.name:
                    continue
                if len(tok) >= 8 and tok in blob:
                    leaks.append(hashlib.sha256(tok.encode("utf-8")).hexdigest()[:12])
                    break
        check(
            checks,
            "no_source_filenames_in_committed_artifacts",
            not leaks,
            {"leaks_count": len(leaks), "leak_token_sha256_12": leaks[:10], "checked": len(mapping), "scanned_files": len(committed)},
        )

    # secrets scan of p5 artifacts
    secret_re = re.compile(r"(sk-[A-Za-z0-9_-]{16,}|Bearer\s+[A-Za-z0-9._-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")
    hits = []
    for p in run_dir.iterdir():
        if p.is_file() and p.suffix in (".json", ".md", ".txt", ".csv"):
            if secret_re.search(p.read_text(encoding="utf-8", errors="ignore")):
                hits.append(p.name)
    check(checks, "no_secrets_in_p5_artifacts", not hits, {"files": hits})

    out = {"run_id": args.run_id, "checks": checks, "summary": {c["name"]: c["status"] for c in checks}}
    (run_dir / "p5_verify.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    failed = [c["name"] for c in checks if c["status"] != "PASS"]
    print(json.dumps({"passed": len(checks) - len(failed), "total": len(checks), "failed": failed}, ensure_ascii=False))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
