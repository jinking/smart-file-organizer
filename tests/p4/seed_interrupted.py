"""Seed an interrupted execution for the recovery browser E2E.

Runs the real P2/P3 core pipeline against a fresh app database with the
deterministic test provider, confirms the plan through the real approval
gateway and executes with an injected crash right after the first publish.
The resulting state (execution EXECUTING with one published output) is what a
server crash mid-execution leaves behind. The server is then started against
this data dir and must NOT auto-resume; the user reconciles in the UI.

Usage: .venv/bin/python -m tests.p4.seed_interrupted --data-dir <dir> --source <src>
Prints a JSON summary on stdout.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.classification.classify import classify_task, decisions_with_files  # noqa: E402
from backend.classification.review import batch_confirm, review_file  # noqa: E402
from backend.classification.taxonomy import confirm_taxonomy, generate_taxonomy  # noqa: E402
from backend.execution.approval import confirm_and_start  # noqa: E402
from backend.execution.executor import SimulatedCrash, run_execution  # noqa: E402
from backend.pipeline.analyze import analyze_task, create_task  # noqa: E402
from backend.planning.plan import build_plan_draft  # noqa: E402
from backend.security.session import LocalSessionStore  # noqa: E402
from backend.storage import Store  # noqa: E402
from tests.p4.e2e_server import make_test_config  # noqa: E402
from tests.p4.provider import WorkbenchProvider  # noqa: E402

ORIGIN = "http://127.0.0.1:8791"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--source", required=True)
    ap.add_argument("--origin", default=ORIGIN)
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg = make_test_config(data_dir)
    store = Store(cfg.db_path)
    prov = WorkbenchProvider()

    task = create_task(store, cfg, args.source, goal="整理医疗设备采购资料", consent_remote=True)
    task_id = task["id"]
    analyze_task(store, cfg, task_id, provider=prov, consent_remote=True)
    gen = generate_taxonomy(store, cfg, task_id, provider=prov)
    rev = store.get_task(task_id)["revision"]
    confirm_taxonomy(store, cfg, task_id, expected_revision=rev, version=gen["taxonomy"]["version"])
    classify_task(store, cfg, task_id, provider=prov)
    rows = decisions_with_files(store, task_id)
    proposed = [r["file_id"] for r in rows if r["review_state"] == "PROPOSED"]
    if proposed:
        rev = store.get_task(task_id)["revision"]
        batch_confirm(store, cfg, task_id, proposed, expected_revision=rev)
    for r in decisions_with_files(store, task_id):
        if r["review_state"] == "NEEDS_REVIEW":
            rev = store.get_task(task_id)["revision"]
            review_file(store, cfg, task_id, r["file_id"], expected_revision=rev, action="set_category", category_id="cat-other")
    plan = build_plan_draft(store, cfg, task_id)["plan"]

    sessions = LocalSessionStore()
    sess = sessions.create_session(args.origin)
    started = confirm_and_start(
        store,
        cfg,
        plan_id=plan["plan_id"],
        revision=plan["revision"],
        digest=plan["digest"],
        session_id=sess.session_id,
        csrf_token=sess.csrf_token,
        origin=args.origin,
        confirmation=True,
        session_store=sessions,
    )
    execution_id = started["execution_id"]

    def hook(stage: str, item: dict) -> None:
        if stage == "after_publish_journal":
            raise SimulatedCrash("injected crash after first publish")

    crashed = False
    try:
        run_execution(store, cfg, execution_id, fault_hook=hook)
    except SimulatedCrash:
        crashed = True
    ex = store.get_execution(execution_id)
    items = store.list_execution_items(execution_id)
    published = [it for it in items if it["state"] == "PUBLISHED"]
    summary = {
        "task_id": task_id,
        "plan_id": plan["plan_id"],
        "execution_id": execution_id,
        "target_root": plan["target_root"],
        "crashed": crashed,
        "execution_state": ex["state"],
        "published": [
            {"file_id": it["file_id"], "target_rel": it["target_rel"], "state": it["state"]} for it in published
        ],
        "copy_total": sum(1 for it in items if it["operation"] == "COPY"),
        "origin": args.origin,
    }
    store.close()
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
