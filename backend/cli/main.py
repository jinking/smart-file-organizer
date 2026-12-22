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

    cfg = load_config(args.config)
    store = Store(cfg.db_path)
    try:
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
