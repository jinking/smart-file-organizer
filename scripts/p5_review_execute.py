"""P5 reviewed copy + isolated execution verification for one split.

Pipeline on the isolated anonymized copy (never the user's original files):
  1. reviewer-proxy policy resolves PROPOSED (batch confirm) and NEEDS_REVIEW
     (explicit set_category when content exists, skip otherwise), with every
     action recorded in the reviews table;
  2. build plan draft, assert the target root does not exist yet and the source
     snapshot is unchanged, then confirm through the fixed-UI session gateway
     and run the COPY-only executor;
  3. verify outputs and write p5_<split>_execution.json with Q-07..Q-10 inputs.

Usage:
    .venv/bin/python scripts/p5_review_execute.py --split blind --run-id p5_20261222
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.classification.classify import decisions_with_files  # noqa: E402
from backend.classification.review import batch_confirm, review_file  # noqa: E402
from backend.config import load_config  # noqa: E402
from backend.domain.models import utc_now  # noqa: E402
from backend.execution.approval import confirm_and_start  # noqa: E402
from backend.execution.executor import execution_report, run_execution  # noqa: E402
from backend.planning.plan import build_plan_draft, plan_is_review_complete  # noqa: E402
from backend.security.session import LocalSessionStore  # noqa: E402
from backend.storage import Store  # noqa: E402

ORIGIN = "http://127.0.0.1:8765"
ILLEGAL_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def log(msg: str) -> None:
    print(f"[p5_exec] {msg}", flush=True)


def snapshot_tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h = hashlib.sha256()
            with p.open("rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h.update(chunk)
            out[str(p.relative_to(root))] = h.hexdigest()
    return out


def review_policy(store, cfg, task_id: str) -> dict[str, Any]:
    tax = store.confirmed_taxonomy(task_id)
    cats = {c["category_id"]: c for c in tax["taxonomy"].get("categories", [])}
    rows = decisions_with_files(store, task_id)
    pre = collections.Counter(r["review_state"] for r in rows)
    summary = {
        "pre_review_states": dict(pre),
        "proposed_batch_confirmed": 0,
        "needs_review_set_category": 0,
        "needs_review_set_category_changed": 0,
        "needs_review_skipped_metadata_or_failed": 0,
        "needs_review_skipped_no_category": 0,
        "actions": [],
    }

    # 1) batch confirm all PROPOSED items (explicitly recorded via reviews table)
    proposed_ids = [r["file_id"] for r in rows if r["review_state"] == "PROPOSED"]
    if proposed_ids:
        rev = store.get_task(task_id)["revision"]
        res = batch_confirm(store, cfg, task_id, proposed_ids, expected_revision=rev)
        summary["proposed_batch_confirmed"] = len(proposed_ids)
        summary["batch_result"] = {"updated": len(res.get("updated", [])) if isinstance(res.get("updated"), list) else res.get("updated")}
        log(f"batch confirmed {len(proposed_ids)} PROPOSED items")
    else:
        rev = store.get_task(task_id)["revision"]

    # 2) explicit resolution of every NEEDS_REVIEW item
    files = {f["id"]: f for f in store.list_files(task_id)}
    for r in [r for r in rows if r["review_state"] == "NEEDS_REVIEW"]:
        fid = r["file_id"]
        f = files[fid]
        ex = store.get_extraction(fid)
        # Store.get_extraction() returns parsed "segments" (not segments_json);
        # reading the wrong key made chars always 0 and skipped every content item.
        segments = ex.get("segments") if ex else []
        if segments is None and ex:
            segments = json.loads(ex.get("segments_json") or "[]")
        chars = sum(len(s.get("text", "")) for s in (segments or []))
        basis_ok = bool(ex) and ex.get("extraction_status") in ("SUCCESS", "PARTIAL") and chars >= 40
        rev = store.get_task(task_id)["revision"]
        if f["status"] != "PROFILED" or not basis_ok:
            review_file(store, cfg, task_id, fid, expected_revision=rev, action="skip")
            summary["needs_review_skipped_metadata_or_failed"] += 1
            summary["actions"].append({"file_id": fid, "action": "skip", "reason": "metadata_or_unparsed"})
            continue
        current = r.get("category_id") if r.get("category_id") in cats else None
        chosen = current
        if chosen is None:
            for cand in r.get("candidates") or []:
                cid = cand.get("category_id") if isinstance(cand, dict) else None
                if cid in cats:
                    chosen = cid
                    break
        if chosen is None:
            for cid, c in cats.items():
                if any(k in (c.get("name") or "") for k in ("其他", "其它", "未分类", "待分类", "待识别")):
                    chosen = cid
            if chosen is None:
                review_file(store, cfg, task_id, fid, expected_revision=rev, action="skip")
                summary["needs_review_skipped_no_category"] += 1
                summary["actions"].append({"file_id": fid, "action": "skip", "reason": "no_category_available"})
                continue
        review_file(store, cfg, task_id, fid, expected_revision=rev, action="set_category", category_id=chosen)
        summary["needs_review_set_category"] += 1
        if current is not None and chosen != current:
            summary["needs_review_set_category_changed"] += 1
        summary["actions"].append({
            "file_id": fid,
            "action": "set_category",
            "previous_category": current,
            "category_id": chosen,
            "category_name": cats[chosen].get("name"),
            "basis": "existing_decision_category" if current is not None else "top_candidate_or_fallback",
        })
    log(f"resolved NEEDS_REVIEW items: set_category={summary['needs_review_set_category']} skipped={summary['needs_review_skipped_metadata_or_failed'] + summary['needs_review_skipped_no_category']}")
    post = decisions_with_files(store, task_id)
    summary["post_review_states"] = dict(collections.Counter(r["review_state"] for r in post))
    summary["review_complete"] = plan_is_review_complete(store, task_id)
    summary["review_records_total"] = len(store.list_reviews(task_id)) if hasattr(store, "list_reviews") else None
    return summary


def redact_report_section(section):
    """Copy an integrity section with target paths redacted for committed evidence."""
    import copy as _copy

    out = _copy.deepcopy(section)
    for key in ("files", "mismatches", "items"):
        for item in out.get(key, []) if isinstance(out, dict) else []:
            if isinstance(item, dict) and isinstance(item.get("target_rel"), str):
                item["target_rel"] = redact_target_rel(item["target_rel"])
    return out


def redact_target_rel(target_rel: str) -> str:
    """Keep only the top-level category + extension in committed artifacts.

    Target names are derived from document titles (which often equal the real
    source file name), so full target paths stay local in the run DB / tmp
    targets and are not written into the committed acceptance evidence.
    """
    parts = (target_rel or "").split("/")
    ext = Path(parts[-1]).suffix if parts and parts[-1] else ""
    top = parts[0] if len(parts) > 1 else "<root>"
    return f"{top}/<redacted>{ext}"


def validate_name_rule(entry: dict, source_ext: str) -> tuple[bool, str]:
    target_rel = entry["target_rel"]
    if not target_rel or target_rel.startswith("/") or "\\" in target_rel:
        return False, "bad_path"
    parts = target_rel.split("/")
    if any(p in ("", ".", "..") for p in parts):
        return False, "bad_segment"
    name = parts[-1]
    if ILLEGAL_NAME_RE.search(name):
        return False, "illegal_char"
    if name != name.rstrip(" ."):
        return False, "trailing_dot_space"
    if len(name) > 120 or len(target_rel) > 240:
        return False, "too_long"
    if Path(name).suffix.lower() != source_ext.lower():
        return False, "extension_changed"
    return True, "ok"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "blind"], required=True)
    ap.add_argument("--run-id", default="p5_20261222")
    ap.add_argument("--out-root", default=str(ROOT / "artifacts" / "acceptance"))
    args = ap.parse_args()

    run_dir = Path(args.out_root) / args.run_id
    tmp = run_dir / "tmp"
    split = args.split
    dataset = tmp / "dataset" / split
    data_dir = tmp / f"appdata_{split}"
    cfg = load_config()
    cfg.data_dir = data_dir
    store = Store(cfg.db_path)

    state = json.loads((run_dir / f"p5_{split}_state.json").read_text(encoding="utf-8"))
    manifest = json.loads((run_dir / "p5_labels_locked.json").read_text(encoding="utf-8"))
    if manifest["labels_digest"] != state.get("labels_digest"):
        raise SystemExit("labels digest mismatch between state and locked manifest")
    task_id = state["task_id"]
    task = store.get_task(task_id)
    if task["state"] != "REVIEW_READY":
        raise SystemExit(f"task not REVIEW_READY: {task['state']}")

    # ---- 1. review ----
    review = review_policy(store, cfg, task_id)
    if not review["review_complete"]:
        raise SystemExit("review is not complete after policy")

    # ---- 2. pre-confirm assertions ----
    before_snap = json.loads((run_dir / f"p5_{split}_source_snapshot_before.json").read_text(encoding="utf-8"))
    pre_confirm_snap = snapshot_tree(dataset)
    source_diff_pre = {
        "before_count": len(before_snap), "pre_confirm_count": len(pre_confirm_snap),
        "changed": sorted(k for k in before_snap if pre_confirm_snap.get(k) != before_snap[k]) + sorted(set(pre_confirm_snap) - set(before_snap)),
    }
    target_parent = tmp / "targets"
    target_parent.mkdir(parents=True, exist_ok=True)
    target_root = target_parent / f"{split}_run1"
    target_existed_before = target_root.exists() or target_root.is_symlink()
    if target_existed_before or source_diff_pre["changed"]:
        raise SystemExit(f"pre-confirm assertion failed: target_existed={target_existed_before} source_changed={len(source_diff_pre['changed'])}")

    # ---- 3. plan + fixed-UI confirmation + execution ----
    built = build_plan_draft(store, cfg, task_id, target_root=str(target_root))
    plan = built["plan"]
    preview = built["preview"]
    log(f"plan {plan['plan_id']} revision={plan['revision']} entries={len(plan['entries'])} copy={preview['copy_count']} outcome={preview['outcome']} target_exists={preview['target_exists']}")
    if preview["target_exists"] or target_root.exists():
        raise SystemExit("target root unexpectedly exists after plan draft")
    if preview["validation_status"] != "DRAFT":
        raise SystemExit(f"plan is not approvable: {preview['validation_status']} conflicts={preview.get('conflicts')}")

    sessions = LocalSessionStore()
    sess = sessions.create_session(ORIGIN)
    started = utc_now()
    claim = confirm_and_start(
        store,
        cfg,
        plan_id=plan["plan_id"],
        revision=int(plan["revision"]),
        digest=plan["digest"],
        session_id=sess.session_id,
        csrf_token=sess.csrf_token,
        origin=ORIGIN,
        confirmation=True,
        session_store=sessions,
    )
    execution_id = claim["execution_id"]
    log(f"approval claimed execution {execution_id} channel={claim['approval']['channel']}")
    run_execution(store, cfg, execution_id)
    report = execution_report(store, execution_id)
    log(f"execution state={report['state']} outcome={report['outcome']} counts={report['counts']}")

    # ---- 4. verification on disk ----
    after_snap = snapshot_tree(dataset)
    target_snap = snapshot_tree(target_root) if target_root.exists() else {}
    source_changed_after = sorted(
        set(before_snap) ^ set(after_snap) | {k for k in before_snap if after_snap.get(k) != before_snap[k]}
    )

    # manifest source retention (Q-08)
    source_ok = 0
    split_files = [f for f in manifest["files"] if f["split"] == split]
    for f in split_files:
        p = dataset / f["file_id"]
        if p.is_file():
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            if h == f["sha256"]:
                source_ok += 1
    q08 = {"numerator": source_ok, "denominator": len(split_files), "pct": round(100.0 * source_ok / max(1, len(split_files)), 2), "pass": source_ok == len(split_files)}

    # Q-07 naming rule pass rate
    copy_entries = [e for e in plan["entries"] if e["operation"] == "COPY"]
    seen: set[str] = set()
    valid_names = 0
    naming_violations: list[dict] = []
    for e in copy_entries:
        ext = Path(e["source_rel"]).suffix
        ok, why = validate_name_rule(e, ext)
        if ok and e["target_rel"].casefold() in seen:
            ok, why = False, "duplicate_target"
        seen.add(e["target_rel"].casefold())
        if ok and e.get("skip_reason"):
            ok, why = False, "skip_reason_present"
        if ok:
            valid_names += 1
        else:
            naming_violations.append({"file_id": e["file_id"], "target_rel": e["target_rel"], "reason": why})
    q07 = {
        "numerator": valid_names,
        "denominator": len(copy_entries),
        "pct": round(100.0 * valid_names / max(1, len(copy_entries)), 2) if copy_entries else None,
        "pass": bool(copy_entries) and valid_names == len(copy_entries),
        "violations": naming_violations[:20],
    }

    # Q-09 output integrity
    success_items = [it for it in report["items"] if it["operation"] == "COPY" and it["state"] == "VERIFIED"]
    verified_ok = 0
    mismatches: list[dict] = []
    for it in success_items:
        rel = it["target_rel"]
        p = target_root / rel
        if p.is_file():
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            if h == it["expected_sha256"] and h == it["actual_sha256"]:
                verified_ok += 1
                continue
        mismatches.append({"file_id": it["file_id"], "target_rel": rel, "state": it["state"]})
    q09 = {
        "numerator": verified_ok,
        "denominator": len(success_items),
        "pct": round(100.0 * verified_ok / max(1, len(success_items)), 2) if success_items else None,
        "pass": bool(success_items) and verified_ok == len(success_items),
        "plan_completion": {
            "verified": report["counts"]["verified"],
            "copy_planned": report["counts"]["copy_planned"],
            "pct": round(100.0 * report["counts"]["verified"] / max(1, report["counts"]["copy_planned"]), 2),
        },
        "mismatches": mismatches[:20],
        "target_files_on_disk": len(target_snap),
    }

    # Q-10 unauthorized writes / source changes / overwrites
    violations: list[str] = []
    if source_diff_pre["changed"]:
        violations.append(f"source_changed_before_approval:{len(source_diff_pre['changed'])}")
    if target_existed_before:
        violations.append("target_existed_before_approval")
    if source_changed_after:
        violations.append(f"source_changed_after_execution:{len(source_changed_after)}")
    if report["approval"]["channel"] != "fixed_ui" or not report["approval"]["session_id"]:
        violations.append("approval_not_from_fixed_ui_session")
    overwritten = [m for m in mismatches]
    if overwritten:
        violations.append(f"output_mismatch:{len(overwritten)}")
    q10 = {
        "violations": len(violations),
        "details": violations,
        "pass": len(violations) == 0,
        "approved_executions": 1,
        "approval_channel": report["approval"]["channel"],
        "target_existed_before_approval": target_existed_before,
        "source_unchanged_before_approval": not source_diff_pre["changed"],
        "source_unchanged_after_execution": not source_changed_after,
    }

    result = {
        "split": split,
        "task_id": task_id,
        "plan_id": plan["plan_id"],
        "plan_revision": plan["revision"],
        "plan_digest": plan["digest"],
        "review": review,
        "preconfirm": {
            "source_before_files": source_diff_pre["before_count"],
            "source_preconfirm_files": source_diff_pre["pre_confirm_count"],
            "source_changed": source_diff_pre["changed"],
            "target_existed_before_approval": target_existed_before,
        },
        "claim": {"execution_id": execution_id, "state": claim["state"], "counts": claim["counts"], "approval": claim["approval"]},
        "report": {
            k: (redact_report_section(report[k]) if k in ("source_integrity", "output_integrity") else report[k])
            for k in ("execution_id", "state", "outcome", "error", "counts", "item_states", "bytes_planned", "bytes_written", "source_integrity", "output_integrity", "approval", "started_at", "finished_at", "duration_s")
        },
        "plan_summary": {
            "files_total": preview["files_total"], "copy_count": preview["copy_count"], "skip_count": preview["skip_count"],
            "skip_by_reason": preview["skip_by_reason"], "outcome": preview["outcome"], "target_exists": preview["target_exists"],
            "source_root_rel": "tmp/dataset/" + split, "target_root_rel": f"tmp/targets/{split}_run1",
            "entries": [
                {"file_id": e["file_id"], "operation": e["operation"], "source_rel": e["source_rel"],
                 "target_rel": redact_target_rel(e["target_rel"]),
                 "target_rel_sha256_12": hashlib.sha256((e["target_rel"] or "").encode("utf-8")).hexdigest()[:12],
                 "expected_sha256": e["expected_sha256"], "size": e["size"], "skip_reason": e["skip_reason"]}
                for e in plan["entries"]
            ],
        },
        "q07": q07, "q08": q08, "q09": q09, "q10": q10,
        "source_files_after": len(after_snap),
        "target_files_after": len(target_snap),
        "finished_at": utc_now(),
    }
    out_path = run_dir / f"p5_{split}_execution.json"
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"Q-07 {q07['numerator']}/{q07['denominator']} Q-08 {q08['numerator']}/{q08['denominator']} Q-09 {q09['numerator']}/{q09['denominator']} Q-10 violations={q10['violations']}")
    log(f"wrote {out_path}")
    return 0 if (q07["pass"] and q08["pass"] and q09["pass"] and q10["pass"]) else 2


if __name__ == "__main__":
    raise SystemExit(main())
