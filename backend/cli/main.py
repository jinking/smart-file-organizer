"""CLI for smart-file-organizer.

P1 scope: analysis only (scan -> extract -> profile) plus diagnostics.
No command in this CLI can organize, copy, move or delete user files.
"""
from __future__ import annotations

import argparse
import json
import sys

from backend import __version__
from backend.config import load_config
from backend.env_check import collect_env_report, main_doctor
from backend.storage import Store


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="organizer",
        description="smart-file-organizer CLI (analyze/preview/diagnostics only; never organizes files)",
    )
    parser.add_argument("--config", default=None, help="path to config TOML")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("version", help="print version")
    p_doc = sub.add_parser("doctor", help="check local environment and dependencies")
    p_doc.add_argument("--json", action="store_true", help="emit JSON report")

    p_llm = sub.add_parser("llm-check", help="send one structured-output smoke request to the configured LLM")
    p_llm.add_argument("--json", action="store_true", help="emit JSON result")

    p_an = sub.add_parser("analyze", help="scan, extract and profile a source directory (read-only on source)")
    p_an.add_argument("--source", help="source directory (required when creating a task)")
    p_an.add_argument("--task", help="resume an existing task id")
    p_an.add_argument("--goal", default="", help="optional user organizing goal (context only)")
    p_an.add_argument("--consent-remote", action="store_true", help="consent to sending sampled content to remote OCR/LLM")
    p_an.add_argument("--json", action="store_true", help="emit JSON summary")

    p_st = sub.add_parser("status", help="show task state and counts")
    p_st.add_argument("--task", required=True)
    p_st.add_argument("--json", action="store_true")

    p_fi = sub.add_parser("files", help="list file records of a task")
    p_fi.add_argument("--task", required=True)
    p_fi.add_argument("--status", default=None, help="filter by file status")
    p_fi.add_argument("--json", action="store_true")

    p_pr = sub.add_parser("profile", help="show extraction and DocumentProfile for one file")
    p_pr.add_argument("--task", required=True)
    p_pr.add_argument("--file-id", required=True)
    p_pr.add_argument("--json", action="store_true")

    p_ca = sub.add_parser("cancel", help="request cancellation of a running/paused analysis task")
    p_ca.add_argument("--task", required=True)

    p_pm = sub.add_parser("prompts", help="list versioned prompt resources")
    p_pm.add_argument("--json", action="store_true")

    # ---- P2: taxonomy / classify / review / naming / plan (still analysis-only) ----
    p_tx = sub.add_parser("taxonomy", help="generate, show, edit or confirm the taxonomy draft")
    p_tx.add_argument("--task", required=True)
    p_tx.add_argument("--generate", action="store_true", help="ask the P02 model for a new taxonomy draft")
    p_tx.add_argument("--version", type=int, default=None, help="show a specific taxonomy version")
    p_tx.add_argument("--edit", default=None, metavar="JSON_FILE", help="JSON edits (path or '-' for stdin)")
    p_tx.add_argument("--confirm", type=int, default=None, metavar="VERSION", help="confirm a taxonomy version")
    p_tx.add_argument("--expected-revision", type=int, default=None)
    p_tx.add_argument("--json", action="store_true")

    p_cl = sub.add_parser("classify", help="classify files under the confirmed taxonomy (rule baseline + P03 review)")
    p_cl.add_argument("--task", required=True)
    p_cl.add_argument("--no-model", action="store_true", help="rule baseline only; never calls the remote model")
    p_cl.add_argument("--force", action="store_true", help="recompute even user-confirmed/skipped decisions")
    p_cl.add_argument("--json", action="store_true")

    p_rv = sub.add_parser("review", help="inspect the review queue, batch-confirm ordinary items or resolve exceptions")
    p_rv.add_argument("--task", required=True)
    p_rv.add_argument("--queue", action="store_true", help="list NEEDS_REVIEW items")
    p_rv.add_argument("--confirm-all", action="store_true", help="batch confirm all PROPOSED ordinary items")
    p_rv.add_argument("--file-id", action="append", default=None, help="file id to review (repeatable)")
    p_rv.add_argument("--action", choices=["confirm", "set_category", "set-category", "skip"], default=None)
    p_rv.add_argument("--category", default=None, help="category_id for set_category")
    p_rv.add_argument("--name", default=None, help="optional target name override (single file)")
    p_rv.add_argument("--expected-revision", type=int, default=None)
    p_rv.add_argument("--json", action="store_true")

    p_nm = sub.add_parser("naming", help="show or update the naming policy (templates are field whitelists)")
    p_nm.add_argument("--task", required=True)
    p_nm.add_argument("--show", action="store_true")
    p_nm.add_argument("--set", default=None, metavar="JSON_FILE", help="policy JSON (path or '-' for stdin)")
    p_nm.add_argument("--reset-default", action="store_true", help="create a new version with default templates")
    p_nm.add_argument("--expected-revision", type=int, default=None)
    p_nm.add_argument("--json", action="store_true")

    p_pl = sub.add_parser("plan", help="build a frozen OperationPlan DRAFT and preview (never copies files)")
    p_pl.add_argument("--task", required=True)
    p_pl.add_argument("--target-root", default=None, help="suggested sibling target directory (must not exist)")
    p_pl.add_argument("--json", action="store_true")

    p_ps = sub.add_parser("plan-show", help="show a frozen plan snapshot and whether it is stale")
    p_ps.add_argument("--plan-id", required=True)
    p_ps.add_argument("--json", action="store_true")

    # ---- P3: read-only execution diagnostics (no confirm/execute/cleanup commands exist) ----
    p_ex = sub.add_parser("executions", help="list executions of a task (read-only)")
    p_ex.add_argument("--task", required=True)
    p_ex.add_argument("--json", action="store_true")

    p_er = sub.add_parser("execution-report", help="show a closed execution report (read-only)")
    p_er.add_argument("--execution-id", required=True)
    p_er.add_argument("--json", action="store_true")

    # ---- P4: local fixed workbench (loopback HTTP; confirmation only in the browser UI) ----
    p_srv = sub.add_parser("serve", help="start the local fixed workbench (loopback only; confirmations happen in the browser)")
    p_srv.add_argument("--host", default="127.0.0.1", help="loopback host only (127.0.0.1 / localhost / ::1)")
    p_srv.add_argument("--port", type=int, default=8765)
    p_srv.add_argument("--frontend-dist", default=None, help="path to built frontend assets (default: frontend/dist)")
    p_srv.add_argument("--no-browser", action="store_true", help="do not open the system browser")
    return parser


def _print_analyze_text(result: dict) -> None:
    c = result["counts"]
    llm = c["llm"]
    print(f"task: {result['task_id']}")
    print(f"state: {result['state']}")
    if result.get("blocked_reason"):
        print(f"blocked_reason: {result['blocked_reason']}")
    print(f"files_total: {c['files_total']}  by_kind: {c['by_kind']}  by_status: {c['by_status']}")
    print(f"extraction: {c['by_extraction']}")
    print(f"profiles: {c['profiles']} (needs_review={c['profiles_needs_review']})")
    print(
        f"llm: calls={llm['calls']} real={llm['real_calls']} cached={llm['cached_calls']} "
        f"failed={llm['failed_calls']} tokens={llm['total_tokens']}"
    )


def _read_json_arg(value: str):
    if value == "-":
        return json.loads(sys.stdin.read())
    with open(value, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _print_taxonomy_text(rec: dict) -> None:
    tx = rec["taxonomy"]
    print(f"taxonomy: {tx['taxonomy_id']}  version={tx['version']}  status={rec['status']}")
    print(f"primary_dimension: {tx['primary_dimension']}  categories={len(tx['categories'])}  unresolved={len(tx['unresolved_file_ids'])}")
    print(f"rationale: {tx['rationale']}")
    for c in tx["categories"]:
        parent = f" parent={c['parent_id']}" if c.get("parent_id") else ""
        print(f"  - {c['category_id']}: {c['name']}{parent}  reps={len(c.get('representative_file_ids', []))}")


def _print_plan_text(out: dict) -> None:
    pv = out["preview"]
    print(f"plan: {pv['plan_id']}  revision={pv['revision']}  status={pv['validation_status']}  digest={pv['digest']}")
    print(f"source_root: {pv['source_root']}")
    print(f"target_root: {pv['target_root']}  (exists={pv.get('target_exists')})")
    print(
        f"files={pv['files_total']} COPY={pv['copy_count']} SKIP={pv['skip_count']} "
        f"bytes_to_copy={pv['bytes_to_copy']} outcome={pv['outcome']} no_operation={pv['no_operation']}"
    )
    if pv.get("skip_by_reason"):
        print(f"skip_by_reason: {pv['skip_by_reason']}")
    for c in pv.get("conflicts", []):
        print(f"conflict: {c.get('type')} {c.get('file_id')} {c.get('message')}")
    entries = pv.get("entries") or out.get("plan", {}).get("entries", [])
    for e in entries:
        if e["operation"] == "COPY":
            print(f"  COPY {e['source_rel']} -> {e['target_rel']}")
        else:
            print(f"  SKIP {e['source_rel']} ({e.get('skip_reason')})")
    print("note: this is a draft preview only; no target directory was created and nothing was copied.")


def _print_execution_text(rep: dict) -> None:
    c = rep["counts"]
    print(f"execution: {rep['execution_id']}  state={rep['state']}  outcome={rep['outcome']}  error={rep.get('error')}")
    print(f"plan: {rep['plan_id']}  revision={rep['plan_revision']}  digest={rep['plan_digest']}")
    print(f"source_root: {rep['source_root']}")
    print(f"target_root: {rep['target_root']}")
    print(
        f"files={c['files_total']} COPY={c['copy_planned']} SKIP={c['skip_total']} "
        f"verified={c['verified']} failed={c['failed']} not_run={c['not_run']} "
        f"recovery_required={c['recovery_required']} cleaned={c['cleaned']} closed={c['closed']}"
    )
    print(f"bytes_planned={rep['bytes_planned']} bytes_written={rep['bytes_written']} duration_s={rep.get('duration_s')}")
    for it in rep["items"]:
        if it["operation"] == "COPY":
            print(f"  {it['state']:<17} {it['source_rel']} -> {it['target_rel']}  {it.get('error') or ''}")
        else:
            print(f"  {'SKIPPED':<17} {it['source_rel']} ({it['skip_reason']})")


def _handle_p2(args, cfg, store) -> int:
    from backend.classification.classify import decision_counts, decisions_with_files
    from backend.classification.errors import ClassificationError

    cmd = args.command
    if cmd == "execution-report":
        from backend.execution.errors import ExecutionError
        from backend.execution.executor import execution_report

        try:
            rep = execution_report(store, args.execution_id)
        except ExecutionError as exc:
            print(f"error: {exc.code}: {exc.message}", file=sys.stderr)
            if args.json:
                print(json.dumps(exc.to_dict(), ensure_ascii=False))
            return 2
        if args.json:
            print(json.dumps(rep, ensure_ascii=False, indent=2))
        else:
            _print_execution_text(rep)
        return 0
    if cmd == "executions":
        task = store.get_task(args.task)
        if task is None:
            raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {args.task}")
        rows = store.list_executions(args.task)
        if args.json:
            print(json.dumps({"count": len(rows), "executions": rows}, ensure_ascii=False, indent=2))
        else:
            print(f"executions: {len(rows)}")
            for r in rows:
                print(
                    f"  {r['id']}  plan={r['plan_id']}  state={r['state']}  outcome={r['outcome']}  "
                    f"verified={r['bytes_written']}B  error={r.get('error')}"
                )
        return 0
    if cmd == "plan-show":
        from backend.planning.plan import plan_preview

        pv = plan_preview(store, args.plan_id)
        if args.json:
            print(json.dumps(pv, ensure_ascii=False, indent=2))
        else:
            _print_plan_text({"plan": pv["frozen_plan"], "preview": pv})
            print(f"stale={pv['stale']}  is_latest_plan={pv['is_latest_plan']}  task_revision_now={pv['task_revision_now']}")
        return 0

    task = store.get_task(args.task)
    if task is None:
        raise ClassificationError("TASK_NOT_FOUND", f"unknown task: {args.task}")

    if cmd == "taxonomy":
        from backend.classification.taxonomy import confirm_taxonomy, edit_taxonomy, generate_taxonomy

        if args.generate:
            res = generate_taxonomy(store, cfg, args.task)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                _print_taxonomy_text(res["taxonomy"])
                print(f"revision: {res['revision']}  clusters={len(res['clusters'].get('clusters', []))}")
            return 0
        if args.edit is not None:
            payload = _read_json_arg(args.edit)
            if not isinstance(payload, dict):
                raise ClassificationError("INVALID_REQUEST", "taxonomy edit payload must be a JSON object")
            rev = args.expected_revision if args.expected_revision is not None else int(task["revision"])
            res = edit_taxonomy(
                store, cfg, args.task,
                expected_revision=rev,
                primary_dimension=payload.get("primary_dimension"),
                rationale=payload.get("rationale"),
                categories=payload.get("categories"),
                unresolved_file_ids=payload.get("unresolved_file_ids"),
            )
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                _print_taxonomy_text(res["taxonomy"])
                print(f"revision: {res['revision']}")
            return 0
        if args.confirm is not None:
            rev = args.expected_revision if args.expected_revision is not None else int(task["revision"])
            res = confirm_taxonomy(store, cfg, args.task, expected_revision=rev, version=args.confirm)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                _print_taxonomy_text(res["taxonomy"])
                print(f"revision: {res['revision']}  already_confirmed={res['already_confirmed']}")
            return 0
        rec = store.get_taxonomy_version(args.task, args.version) if args.version is not None else store.latest_taxonomy(args.task)
        if rec is None:
            raise ClassificationError("TAXONOMY_NOT_FOUND", "no taxonomy version found for this task")
        payload = {"record": rec, "decisions": decision_counts(store.list_decisions(args.task, rec["id"]))}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            _print_taxonomy_text(rec)
            print(f"decisions: {payload['decisions']}")
        return 0

    if cmd == "classify":
        from backend.classification.classify import classify_task

        res = classify_task(store, cfg, args.task, use_model=not args.no_model, force=args.force)
        rows = decisions_with_files(store, args.task, res["taxonomy_id"])
        payload = {**{k: v for k, v in res.items() if k != "names"}, "decisions": rows}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"taxonomy: {res['taxonomy_id']} v{res['taxonomy_version']}  revision={res['revision']}")
            print(f"counts: {res['counts']}")
            print(f"run: {res['run']}")
            for r in rows:
                print(
                    f"  {r['review_state']:<14} {r['relative_path']} -> {r['category_id']} "
                    f"[{r['source']}] {','.join(r['review_reasons'])}"
                )
        return 0

    if cmd == "review":
        from backend.classification.review import batch_confirm, review_file, review_queue

        if args.queue:
            q = review_queue(store, args.task)
            if args.json:
                print(json.dumps({"count": len(q), "queue": q}, ensure_ascii=False, indent=2))
            else:
                print(f"needs_review: {len(q)}")
                for r in q:
                    print(f"  {r['file_id']}  {r['relative_path']}  reasons={r['review_reasons']}")
            return 0
        if args.confirm_all:
            rows = decisions_with_files(store, args.task)
            ids = [r["file_id"] for r in rows if r["review_state"] == "PROPOSED"]
            if not ids:
                payload = {"confirmed": 0, "noop_already_confirmed": 0, "revision": int(task["revision"]), "note": "no proposed items"}
            else:
                rev = args.expected_revision if args.expected_revision is not None else int(task["revision"])
                payload = batch_confirm(store, cfg, args.task, ids, expected_revision=rev)
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                print(f"confirmed={payload['confirmed']} noop={payload.get('noop_already_confirmed', 0)} revision={payload['revision']}")
            return 0
        if args.file_id and args.action:
            if args.name is not None and len(args.file_id) > 1:
                raise ClassificationError("INVALID_REQUEST", "--name can only be used with a single --file-id")
            results = []
            rev = args.expected_revision if args.expected_revision is not None else int(store.get_task(args.task)["revision"])
            for idx, fid in enumerate(args.file_id):
                if idx > 0:
                    rev = int(store.get_task(args.task)["revision"])
                results.append(
                    review_file(
                        store, cfg, args.task, fid,
                        expected_revision=rev,
                        action=args.action,
                        category_id=args.category,
                        name=args.name,
                    )
                )
            payload = {"results": results, "revision": results[-1]["revision"]}
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                for r in results:
                    d = r["decision"]
                    print(f"{r['file_id']}: {d['review_state']} category={d.get('category_id')} reasons={d['review_reasons']} rev={r['revision']}")
            return 0
        rows = decisions_with_files(store, args.task)
        payload = {"counts": decision_counts(rows), "queue": [r for r in rows if r["review_state"] == "NEEDS_REVIEW"]}
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"counts: {payload['counts']}")
            for r in payload["queue"]:
                print(f"  待审 {r['relative_path']}  {r['review_reasons']}")
        return 0

    if cmd == "naming":
        from backend.naming.policy import default_policy_dict, ensure_naming_policy, set_naming_policy

        if args.set is not None or args.reset_default:
            payload_in = default_policy_dict(cfg) if args.reset_default else _read_json_arg(args.set)
            if not isinstance(payload_in, dict):
                raise ClassificationError("INVALID_REQUEST", "naming policy payload must be a JSON object")
            rev = args.expected_revision if args.expected_revision is not None else int(task["revision"])
            res = set_naming_policy(store, cfg, args.task, expected_revision=rev, payload=payload_in)
            if args.json:
                print(json.dumps(res, ensure_ascii=False, indent=2))
            else:
                print(f"naming policy version {res['policy']['version']} saved; revision={res['revision']}")
            return 0
        pol = ensure_naming_policy(store, cfg, args.task)
        if args.json:
            print(json.dumps({"policy": pol}, ensure_ascii=False, indent=2))
        else:
            print(f"naming policy version {pol['version']}  separator={pol['separator']!r}  limits={pol['limits']}")
            for k, fields in pol["templates"].items():
                print(f"  {k}: {' + '.join(fields)}")
        return 0

    if cmd == "plan":
        from backend.planning.plan import build_plan_draft

        res = build_plan_draft(store, cfg, args.task, target_root=args.target_root)
        if args.json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            _print_plan_text(res)
        return 0

    raise ClassificationError("INVALID_COMMAND", f"unknown command: {cmd}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "version":
        print(f"smart-file-organizer {__version__}")
        return 0

    if args.command == "doctor":
        cfg = load_config(args.config)
        if args.json:
            report = collect_env_report(cfg)
            print(json.dumps(report, ensure_ascii=False, indent=2))
            missing = [k for k, v in report["packages"].items() if v is None]
            return 1 if (missing or not report["safe_fs_syscalls"]) else 0
        return main_doctor(False)

    if args.command == "llm-check":
        from backend.llm.smoke import run_llm_check

        cfg = load_config(args.config)
        result = run_llm_check(cfg)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        elif result.get("ok"):
            print(
                f"llm ok: model={result['model']} latency={result['latency_s']}s "
                f"attempts={result['attempts']} repaired={result['repaired']}"
            )
            print(f"data: {json.dumps(result['data'], ensure_ascii=False)}")
        else:
            print(f"llm check FAILED: {result.get('error')} (code={result.get('code')})")
        return 0 if result.get("ok") else 1

    if args.command == "prompts":
        from backend.profiling.prompts import list_prompts

        items = list_prompts()
        if args.json:
            print(json.dumps([{"name": p.name, "version": p.version} for p in items], ensure_ascii=False, indent=2))
        else:
            for p in items:
                print(f"{p.name}: {p.version}")
        return 0

    if args.command == "serve":
        from backend.api.app import serve_main

        return serve_main(
            cfg=load_config(args.config),
            host=args.host,
            port=args.port,
            frontend_dist=args.frontend_dist,
            open_browser=not args.no_browser,
        )

    cfg = load_config(args.config)
    store = Store(cfg.db_path)
    try:
        if args.command in (
            "taxonomy", "classify", "review", "naming", "plan", "plan-show", "executions", "execution-report",
        ):
            from backend.classification.errors import ClassificationError
            from backend.llm.provider import LLMError

            try:
                return _handle_p2(args, cfg, store)
            except ClassificationError as exc:
                print(f"error: {exc}", file=sys.stderr)
                if getattr(args, "json", False):
                    print(json.dumps(exc.to_dict(), ensure_ascii=False))
                return 2
            except LLMError as exc:
                print(f"error: {exc.code}: {exc}", file=sys.stderr)
                if getattr(args, "json", False):
                    print(json.dumps({"code": exc.code, "message": str(exc)}, ensure_ascii=False))
                return 2

        if args.command == "analyze":
            from backend.pipeline.analyze import TaskError, analyze_task, create_task

            try:
                if args.task:
                    task = store.get_task(args.task)
                    if task is None:
                        print(f"error: unknown task {args.task}", file=sys.stderr)
                        return 2
                else:
                    if not args.source:
                        print("error: analyze requires --source (or --task to resume)", file=sys.stderr)
                        return 2
                    task = create_task(
                        store, cfg, args.source, goal=args.goal, consent_remote=args.consent_remote
                    )
                result = analyze_task(
                    store, cfg, task["id"], consent_remote=True if args.consent_remote else None
                )
            except TaskError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            payload = result.to_dict()
            if args.json:
                print(json.dumps(payload, ensure_ascii=False, indent=2))
            else:
                _print_analyze_text(payload)
            return 0

        if args.command == "status":
            from backend.pipeline.analyze import TaskError, task_summary

            try:
                summary = task_summary(store, args.task)
            except TaskError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            if args.json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            else:
                c = summary["counts"]
                print(f"task: {summary['task_id']}")
                print(f"source: {summary['source_root']}")
                print(f"state: {summary['state']}  blocked_reason: {summary['blocked_reason']}")
                print(f"files: {c['files_total']}  by_status: {c['by_status']}")
                print(f"extraction: {c['by_extraction']}")
                print(f"profiles: {c['profiles']} (needs_review={c['profiles_needs_review']})")
            return 0

        if args.command == "files":
            task = store.get_task(args.task)
            if task is None:
                print(f"error: TASK_NOT_FOUND: {args.task}", file=sys.stderr)
                return 2
            rows = []
            for f in store.list_files(args.task):
                if args.status and f["status"] != args.status:
                    continue
                ex = store.get_extraction(f["id"])
                rows.append(
                    {
                        "id": f["id"],
                        "relative_path": f["relative_path"],
                        "kind": f["kind"],
                        "status": f["status"],
                        "extraction_status": ex["extraction_status"] if ex else None,
                        "extraction_method": ex["extraction_method"] if ex else None,
                        "warnings": ex["warnings"] if ex else [],
                        "detected_type": f["detected_type"],
                        "size": f["size"],
                        "sha256": f["sha256"],
                        "skip_reason": f["skip_reason"],
                        "error": f["error"],
                    }
                )
            if args.json:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for r in rows:
                    print(
                        f"{r['status']:<10} {r['extraction_status'] or '-':<14} "
                        f"{r['relative_path']}  [{r['detected_type'] or '?'}] {r['size']}B"
                        + (f"  err={r['error']}" if r["error"] else "")
                    )
            return 0

        if args.command == "profile":
            f = store.get_file(args.file_id)
            if f is None or f["task_id"] != args.task:
                print("error: file not found in task", file=sys.stderr)
                return 2
            ex = store.get_extraction(args.file_id)
            prof = store.get_profile(args.file_id)
            out = {"file": f, "extraction": ex, "profile": prof}
            if args.json:
                print(json.dumps(out, ensure_ascii=False, indent=2))
            else:
                print(f"file: {f['relative_path']}  status={f['status']}")
                if ex:
                    print(f"extraction: {ex['extraction_method']} {ex['extraction_status']} warnings={ex['warnings']}")
                if prof is None:
                    print("profile: (none)")
                else:
                    print(f"model: {prof['model']}  prompt={prof['prompt_version']}  needs_review={prof['needs_review']}")
                    print(f"cache_key: {prof['cache_key']}")
                    print(json.dumps(prof["profile"], ensure_ascii=False, indent=2))
            return 0

        if args.command == "cancel":
            if store.get_task(args.task) is None:
                print(f"error: TASK_NOT_FOUND: {args.task}", file=sys.stderr)
                return 2
            store.request_cancel(args.task)
            print(f"cancel requested for task {args.task}")
            return 0
    finally:
        store.close()

    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
