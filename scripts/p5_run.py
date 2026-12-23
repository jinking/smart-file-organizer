"""P5 live run for one split (dev or blind): analyze -> taxonomy -> classify.

Uses the real MiniMax-M3.1-Flash LLM and PaddleOCR-VL cloud OCR. Writes only
under the isolated run directory. The dataset directory is hashed before and
after to prove it is untouched.

Usage:
    .venv/bin/python scripts/p5_run.py --split dev   --run-id p5_20261222
    .venv/bin/python scripts/p5_run.py --split blind --run-id p5_20261222
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.classification.classify import classify_task  # noqa: E402
from backend.classification.errors import ClassificationError  # noqa: E402
from backend.classification.taxonomy import confirm_taxonomy, generate_taxonomy  # noqa: E402
from backend.config import load_config  # noqa: E402
from backend.domain.models import utc_now  # noqa: E402
from backend.pipeline.analyze import analyze_task, create_task  # noqa: E402
from backend.storage import Store  # noqa: E402
from scripts.p5_common import P5_GOAL  # noqa: E402


def log(msg: str) -> None:
    print(f"[p5_run {time.strftime('%H:%M:%S')}] {msg}", flush=True)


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


class Progress(threading.Thread):
    """Read-only poller printing task progress to the run log."""

    def __init__(self, db_path: Path, task_id: str, interval: float = 30.0) -> None:
        super().__init__(daemon=True)
        self.db_path = db_path
        self.task_id = task_id
        self.interval = interval
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5)
                conn.row_factory = sqlite3.Row
                by_status = {
                    r[0]: r[1]
                    for r in conn.execute("select status, count(*) from files where task_id=? group by status", (self.task_id,))
                }
                calls = conn.execute("select count(*), coalesce(sum(total_tokens),0) from llm_calls where task_id=?", (self.task_id,)).fetchone()
                prof = conn.execute("select count(*) from profiles where file_id in (select id from files where task_id=?)", (self.task_id,)).fetchone()[0]
                state = conn.execute("select state from tasks where id=?", (self.task_id,)).fetchone()[0]
                conn.close()
                log(f"progress state={state} files={by_status} profiles={prof} llm_calls={calls[0]} tokens={calls[1]}")
            except Exception as exc:  # pragma: no cover - best effort logging
                log(f"progress read failed: {type(exc).__name__}")

    def stop(self) -> None:
        self._stop.set()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["dev", "blind"], required=True)
    ap.add_argument("--run-id", default="p5_20261222")
    ap.add_argument("--out-root", default=str(ROOT / "artifacts" / "acceptance"))
    args = ap.parse_args()

    out_dir = Path(args.out_root) / args.run_id
    tmp = out_dir / "tmp"
    dataset = tmp / "dataset" / args.split
    if not dataset.is_dir():
        raise SystemExit(f"dataset missing: {dataset}")
    data_dir = tmp / f"appdata_{args.split}"
    data_dir.mkdir(parents=True, exist_ok=True)

    labels = json.loads((out_dir / "p5_labels_locked.json").read_text(encoding="utf-8"))
    digest_now = labels["labels_digest"]
    state_path = out_dir / f"p5_{args.split}_state.json"
    state: dict = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}

    # ---- source snapshot before ----
    before = snapshot_tree(dataset)
    snap_before = out_dir / f"p5_{args.split}_source_snapshot_before.json"
    if not snap_before.exists() or state.get("source_snapshot_complete") is not True:
        snap_before.write_text(json.dumps(before, ensure_ascii=False, sort_keys=True, indent=0), encoding="utf-8")
        state["source_snapshot_before"] = hashlib.sha256(
            json.dumps(before, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        state["source_snapshot_complete"] = True
        state["started_at"] = state.get("started_at") or utc_now()

    cfg = load_config()
    cfg.data_dir = data_dir
    store = Store(cfg.db_path)
    log(f"split={args.split} dataset={dataset} files_on_disk={len(before)} labels_digest={digest_now[:16]} model={cfg.llm.model} ocr={cfg.ocr_cloud.model}")

    # ---- 1. create or resume task ----
    task_id = state.get("task_id")
    if not task_id or store.get_task(task_id) is None:
        task = create_task(store, cfg, dataset, goal=P5_GOAL, consent_remote=True)
        task_id = task["id"]
        state.update({"task_id": task_id, "split": args.split, "goal": P5_GOAL, "labels_digest": digest_now, "created_at": utc_now()})
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"created task {task_id} (consent_remote recorded)")
    else:
        log(f"resuming task {task_id} state={store.get_task(task_id)['state']}")

    progress = Progress(cfg.db_path, task_id, interval=30.0)
    progress.start()
    try:
        # ---- 2. analysis (scan -> extract incl. OCR -> live profile) ----
        t0 = time.time()
        an = analyze_task(store, cfg, task_id, consent_remote=True)
        progress.stop()
        log(f"analysis done state={an.state} by_status={an.counts.get('by_status')} elapsed={time.time()-t0:.1f}s")
        state["analysis"] = {
            "state": an.state,
            "by_status": an.counts.get("by_status"),
            "counts": an.counts,
            "blocked_reason": an.blocked_reason,
            "elapsed_s": round(time.time() - t0, 1),
            "finished_at": utc_now(),
        }
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        if an.state != "REVIEW_READY":
            raise SystemExit(f"analysis did not reach REVIEW_READY: {an.state} {an.blocked_reason}")

        # ---- 3. taxonomy (live model) ----
        task = store.get_task(task_id)
        gen = None
        attempts = 0
        if not state.get("taxonomy_id"):
            for attempts in range(1, 4):
                try:
                    log(f"generating taxonomy (attempt {attempts}) ...")
                    gen = generate_taxonomy(store, cfg, task_id)
                    break
                except ClassificationError as exc:
                    log(f"taxonomy attempt {attempts} failed: {exc.code}: {exc.message[:200]}")
                    if attempts >= 3:
                        raise
            row = gen["taxonomy"]
            taxonomy = row["taxonomy"]
            (out_dir / f"p5_{args.split}_taxonomy.json").write_text(
                json.dumps({"taxonomy_row": {k: row[k] for k in row if k != "raw_response"}, "taxonomy": taxonomy, "corrections": gen.get("corrections")}, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            state.update({
                "taxonomy_id": row["id"],
                "taxonomy_version": row["version"],
                "taxonomy_generation_attempts": attempts,
                "taxonomy_categories": len(taxonomy.get("categories", [])),
                "taxonomy_primary_dimension": taxonomy.get("primary_dimension"),
                "taxonomy_model": row.get("model"),
            })
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"taxonomy version={row['version']} categories={len(taxonomy.get('categories', []))} primary={taxonomy.get('primary_dimension')}")
        else:
            log(f"taxonomy already generated (version {state.get('taxonomy_version')})")

        # ---- 4. confirm taxonomy (reviewer decision recorded; fixed API/UI path) ----
        task = store.get_task(task_id)
        conf = confirm_taxonomy(store, cfg, task_id, expected_revision=task["revision"], version=state["taxonomy_version"])
        state["taxonomy_confirmed_at"] = utc_now()
        state["taxonomy_already_confirmed"] = conf.get("already_confirmed")
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        log(f"taxonomy confirmed already={conf.get('already_confirmed')} revision={conf.get('revision')}")

        # ---- 5. classification (rule baseline + live model assistance) ----
        if not state.get("classification_done"):
            t1 = time.time()
            log("classifying (rule + live model) ...")
            run = classify_task(store, cfg, task_id, use_model=True, force=True)
            state["classification"] = {
                "done": True,
                "counts": run.get("counts"),
                "run": run.get("run"),
                "llm": run.get("llm"),
                "elapsed_s": round(time.time() - t1, 1),
                "finished_at": utc_now(),
            }
            state["classification_done"] = True
            state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
            log(f"classification done counts={run.get('counts')} elapsed={time.time()-t1:.1f}s")
        else:
            log("classification already done")

        task = store.get_task(task_id)
        state["final_task_state"] = task["state"]
        state["final_revision"] = task["revision"]
        state["analysis_source_counts"] = store.task_counts(task_id)
        state["finished_at"] = utc_now()
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        progress.stop()

    # ---- 6. source unchanged check ----
    after = snapshot_tree(dataset)
    snap_after = out_dir / f"p5_{args.split}_source_snapshot_after.json"
    snap_after.write_text(json.dumps(after, ensure_ascii=False, sort_keys=True, indent=0), encoding="utf-8")
    unchanged = before == after
    state["source_unchanged"] = unchanged
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    log(f"source unchanged after analysis/classification: {unchanged} (files={len(after)})")
    log(f"state saved: {state_path}")
    return 0 if unchanged else 2


if __name__ == "__main__":
    raise SystemExit(main())
