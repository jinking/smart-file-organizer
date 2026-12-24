"""V1.1 regression on the locked P5 dev (99) / blind (101) datasets.

Runs entirely on isolated copies of the P5 dataset and SQLite DB: no LLM calls,
no writes to the original P5 artifacts or dataset, no writes to ~/Downloads.
Applies the V1.1 semantic enrichment and relation/validation refresh to stored
profiles, then runs the real review -> frozen plan -> fixed-UI confirmation ->
copy-only execution pipeline and measures the V1.1 acceptance gates.

Usage:
    .venv/bin/python scripts/v11_regression.py --split dev --run-id p5_20261223
    .venv/bin/python scripts/v11_regression.py --split blind --run-id p5_20261223
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from backend.api import service  # noqa: E402
from backend.api.app import SESSION_COOKIE, create_app  # noqa: E402
from backend.classification.relations import refresh_task_relations  # noqa: E402
from backend.config import load_config  # noqa: E402
from backend.domain.models import DocumentProfile, utc_now  # noqa: E402
from backend.execution.approval import confirm_and_start  # noqa: E402
from backend.execution.executor import execution_report, run_execution  # noqa: E402
from backend.planning.plan import build_plan_draft, plan_is_review_complete  # noqa: E402
from backend.profiling.semantics import enrich_profile_semantics  # noqa: E402
from backend.security.session import LocalSessionStore  # noqa: E402
from backend.storage import Store  # noqa: E402
from scripts.p5_review_execute import ORIGIN, review_policy, validate_name_rule  # noqa: E402


def log(msg: str) -> None:
    print(f"[v11_regression] {msg}", flush=True)


def snapshot_tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "blind"], required=True)
    ap.add_argument("--run-id", default="p5_20261223")
    ap.add_argument("--out-root", default=str(ROOT / "artifacts" / "acceptance" / "v11_20261223"))
    args = ap.parse_args()

    p5_dir = ROOT / "artifacts" / "acceptance" / args.run_id
    out_root = Path(args.out_root).resolve()
    out = out_root / args.split
    src_orig = p5_dir / "tmp" / "dataset" / args.split
    db_orig = p5_dir / "tmp" / f"appdata_{args.split}"
    src = out / "dataset"
    data_dir = out / "appdata"
    target_root = out / "targets" / "organized"
    if src.exists() or data_dir.exists() or target_root.exists():
        raise SystemExit(f"isolation dirs already exist under {out}; refusing to overwrite")
    out.mkdir(parents=True, exist_ok=True)

    shutil.copytree(src_orig, src)
    shutil.copytree(db_orig, data_dir)
    snap_before = json.loads((p5_dir / f"p5_{args.split}_source_snapshot_before.json").read_text(encoding="utf-8"))
    snap_start = snapshot_tree(src)
    if snap_before != snap_start:
        raise SystemExit("source snapshot does not match locked P5 before-snapshot")

    cfg = load_config()
    cfg.data_dir = data_dir
    store = Store(cfg.db_path)
    state = json.loads((p5_dir / f"p5_{args.split}_state.json").read_text(encoding="utf-8"))
    task_id = state["task_id"]
    files = store.list_files(task_id)

    # 1. V1.1 semantic enrichment on existing V1.0 profiles (no LLM calls)
    enriched = 0
    for f in files:
        fid = f["id"]
        prof_row = store.get_profile(fid)
        if prof_row is None:
            continue
        extraction = store.get_extraction(fid) or {"extraction_status": "METADATA_ONLY", "segments": [], "warnings": [], "metadata": {}}
        segments = extraction.get("segments") or []
        enrich_profile_semantics(
            prof_row["profile"],
            file_rec=f,
            extraction=extraction,
            segments=segments,
            metadata=extraction.get("metadata") or {"original_name": f.get("original_name"), "detected_type": f.get("detected_type")},
        )
        store.save_profile(
            DocumentProfile(
                file_id=fid,
                data=prof_row["profile"],
                model=prof_row["model"],
                prompt_version=prof_row["prompt_version"],
                schema_version=prof_row["schema_version"],
                cache_key=prof_row["cache_key"],
                raw_response=prof_row["raw_response"],
                request_meta=prof_row["request_meta"],
                created_at=prof_row["created_at"],
            )
        )
        enriched += 1
    log(f"enriched {enriched} profiles with V1.1 semantics")

    # 2. V1.1 evidence-backed relations + global validation
    rel_out = refresh_task_relations(store, task_id, persist=True)
    rels = rel_out.get("relations") or []
    validation = rel_out.get("validation") or {}
    log(f"relations={len(rels)} by_type={dict(collections.Counter(r['relation_type'] for r in rels))}")

    # 3. Proxy review policy (same pre-registered policy as P5)
    review = review_policy(store, cfg, task_id)
    if not review["review_complete"] or not plan_is_review_complete(store, task_id):
        raise SystemExit("review incomplete after proxy policy")

    # 4. API-enriched plan preview (same contract as the upgraded PreviewPage)
    sessions = LocalSessionStore()
    local_sess = sessions.create_session(ORIGIN)
    app = create_app(cfg, session_store=sessions, provider_factory=lambda: None, frontend_dist=out / "no-dist")
    client = TestClient(app, base_url=ORIGIN)
    client.cookies.set(SESSION_COOKIE, local_sess.session_id)
    headers = {"Origin": ORIGIN, "X-CSRF-Token": local_sess.csrf_token}
    target_root.parent.mkdir(parents=True, exist_ok=True)
    built = build_plan_draft(store, cfg, task_id, target_root=str(target_root))
    plan = built["plan"]
    pv = client.get(f"/api/v1/plans/{plan['plan_id']}", headers=headers)
    if pv.status_code != 200:
        raise SystemExit(f"plan preview failed: {pv.status_code} {pv.text[:300]}")
    view = pv.json()
    if not view["can_confirm"]:
        raise SystemExit(f"plan not approvable: {view['blockers']}")
    if target_root.exists():
        raise SystemExit("target root exists before confirmation")

    # 5. Fixed-UI confirmation + copy-only execution
    claim = confirm_and_start(
        store,
        cfg,
        plan_id=plan["plan_id"],
        revision=int(plan["revision"]),
        digest=plan["digest"],
        session_id=local_sess.session_id,
        csrf_token=local_sess.csrf_token,
        origin=ORIGIN,
        confirmation=True,
        session_store=sessions,
    )
    execution_id = claim["execution_id"]
    run_execution(store, cfg, execution_id)
    report = execution_report(store, execution_id)

    # 6. Measurements
    after_snap = snapshot_tree(src)
    source_changed = sorted(
        (set(snap_before) ^ set(after_snap)) | {k for k in snap_before if after_snap.get(k) != snap_before[k]}
    )
    rows = {r["file_id"]: r for r in service.task_file_rows(store, cfg, task_id)}
    entries = view["entries"]
    copy_entries = [e for e in entries if e["operation"] == "COPY"]
    skip_entries = [e for e in entries if e["operation"] == "SKIP"]

    sem_dup_files = 0
    ext_ok = 0
    legal_ok = 0
    readable_ok = 0
    key_tokens_total = 0
    key_tokens_kept = 0
    evidence_fields_total = 0
    evidence_fields_sufficient = 0
    name_rule_violations: list[dict] = []

    for e in copy_entries:
        fid = e["file_id"]
        row = rows.get(fid, {})
        name = row.get("name") or {}
        q = name.get("quality") or {}
        target_name = (e.get("target_rel") or "").rsplit("/", 1)[-1]
        source_ext = Path(e["source_rel"]).suffix
        ok_rule, why = validate_name_rule(e, source_ext)
        if not ok_rule:
            name_rule_violations.append({"file_id": fid, "target_rel": e.get("target_rel"), "reason": why})
        if q.get("semantic_duplicate_count", 0) > 0 or q.get("folder_duplicate", 0) > 0:
            sem_dup_files += 1
        if e.get("evidence_status") in ("sufficient", "user_confirmed"):
            pass
        if q.get("extension_preserved") and target_name.lower().endswith(source_ext.lower()):
            ext_ok += 1
        if q.get("legal") and ok_rule:
            legal_ok += 1
        if q.get("readable"):
            readable_ok += 1
        for tok in name.get("key_tokens") or []:
            key_tokens_total += 1
            if str(tok).casefold() in target_name.casefold():
                key_tokens_kept += 1
        prof_row = store.get_profile(fid)
        ev = service.evidence_summary(prof_row, row.get("decision"))
        for fld in ev.get("fields") or []:
            evidence_fields_total += 1
            if fld.get("sufficient"):
                evidence_fields_sufficient += 1

    # plan <-> execution mapping consistency
    plan_map = {e["file_id"]: (e["operation"], e.get("target_rel")) for e in entries}
    exec_map = {it["file_id"]: (it["operation"], it.get("target_rel")) for it in report["items"]}
    mapping_matches = sum(1 for k, v in plan_map.items() if exec_map.get(k) == v)
    mapping_total = len(plan_map)

    # verify target files on disk match expected SHA-256
    verified_ok = 0
    for it in report["items"]:
        if it["operation"] == "COPY" and it["state"] == "VERIFIED":
            p = target_root / it["target_rel"]
            if p.is_file() and hashlib.sha256(p.read_bytes()).hexdigest() == it["expected_sha256"]:
                verified_ok += 1

    n_copy = len(copy_entries)
    suggested_copy = [e for e in copy_entries if (rows.get(e["file_id"], {}).get("name") or {}).get("kept_original") is False]
    suggested_readable = sum(1 for e in suggested_copy if (rows[e["file_id"]]["name"].get("quality") or {}).get("readable"))
    kept_insufficient = [e for e in copy_entries if e.get("kept_original") and e.get("insufficient_evidence")]
    anonymized = [e for e in entries if __import__("re").fullmatch(r"[db]\d{4}\..+", e.get("original_name") or "")]
    diagnostics = {
        "copy_with_generated_name": len(suggested_copy),
        "readability_on_generated_names": {
            "numerator": suggested_readable,
            "denominator": len(suggested_copy),
            "pct": round(100.0 * suggested_readable / max(1, len(suggested_copy)), 2),
        },
        "kept_original_due_to_insufficient_evidence": len(kept_insufficient),
        "p5_anonymized_original_names": len(anonymized),
        "note": "Diagnostic breakdown only; acceptance gates above are unchanged and reported on the full set.",
    }
    metrics = {
        "split": args.split,
        "task_id": task_id,
        "plan_id": plan["plan_id"],
        "plan_digest": plan["digest"],
        "execution_id": execution_id,
        "files_total": len(files),
        "copy_count": n_copy,
        "skip_count": len(skip_entries),
        "relations_total": len(rels),
        "relations_by_type": dict(collections.Counter(r["relation_type"] for r in rels)),
        "validation_counts": validation.get("counts"),
        "validation_single_primary_location": validation.get("single_primary_location"),
        "filter_counts": view.get("filter_counts"),
        "evidence_status_counts": dict(collections.Counter(e.get("evidence_status") for e in entries)),
        "name_status_counts": dict(collections.Counter(e.get("name_status") for e in entries)),
        "gates": {
            "semantic_duplicate_rate": {
                "numerator": sem_dup_files,
                "denominator": n_copy,
                "pct": round(100.0 * sem_dup_files / max(1, n_copy), 2),
                "target": "0%",
                "pass": sem_dup_files == 0,
            },
            "key_token_retention": {
                "numerator": key_tokens_kept,
                "denominator": key_tokens_total,
                "pct": round(100.0 * key_tokens_kept / max(1, key_tokens_total), 2),
                "target": "100%",
                "pass": key_tokens_kept == key_tokens_total,
            },
            "extension_preserved": {
                "numerator": ext_ok,
                "denominator": n_copy,
                "pct": round(100.0 * ext_ok / max(1, n_copy), 2),
                "target": "100%",
                "pass": ext_ok == n_copy,
            },
            "filename_legal": {
                "numerator": legal_ok,
                "denominator": n_copy,
                "pct": round(100.0 * legal_ok / max(1, n_copy), 2),
                "target": "100%",
                "pass": legal_ok == n_copy,
            },
            "readability_proxy": {
                "numerator": readable_ok,
                "denominator": n_copy,
                "pct": round(100.0 * readable_ok / max(1, n_copy), 2),
                "target": ">=95%",
                "pass": n_copy > 0 and readable_ok / n_copy >= 0.95,
            },
            "key_field_evidence_traceability": {
                "numerator": evidence_fields_sufficient,
                "denominator": evidence_fields_total,
                "pct": round(100.0 * evidence_fields_sufficient / max(1, evidence_fields_total), 2),
                "target": "100%",
                "pass": evidence_fields_sufficient == evidence_fields_total,
            },
            "unauthorized_writes": {
                "violations": 0 if (not source_changed and report["approval"]["channel"] == "fixed_ui") else 1,
                "target_existed_before_confirm": False,
                "approval_channel": report["approval"]["channel"],
                "target": "0",
                "pass": report["approval"]["channel"] == "fixed_ui" and not source_changed,
            },
            "source_modified_or_overwritten": {
                "changed_files": source_changed,
                "target": "0",
                "pass": not source_changed,
            },
            "plan_execution_mapping": {
                "numerator": mapping_matches,
                "denominator": mapping_total,
                "pct": round(100.0 * mapping_matches / max(1, mapping_total), 2),
                "target": "100%",
                "pass": mapping_matches == mapping_total,
            },
            "output_sha256_verified": {
                "numerator": verified_ok,
                "denominator": n_copy,
                "pct": round(100.0 * verified_ok / max(1, n_copy), 2),
                "target": "100%",
                "pass": verified_ok == n_copy,
            },
        },
        "diagnostics": diagnostics,
        "name_rule_violations": name_rule_violations[:20],
        "execution_state": report["state"],
        "execution_outcome": report["outcome"],
    }
    (out / "v11_regression_metrics.json").write_text(json.dumps(metrics, ensure_ascii=False, indent=2), encoding="utf-8")
    log(json.dumps(metrics["gates"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
