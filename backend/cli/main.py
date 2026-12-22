"""Minimal CLI entry point. P0: version and doctor.

No command in this CLI can execute file organization. Real organization is
only possible from the fixed Web UI confirmation endpoint (added in P4).
"""
from __future__ import annotations

import argparse
import json
import sys

from backend import __version__
from backend.config import load_config
from backend.env_check import main_doctor


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="organizer", description="smart-file-organizer CLI (analyze/preview/diagnostics only)")
    parser.add_argument("--config", default=None, help="path to config TOML")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("version", help="print version")
    p_doc = sub.add_parser("doctor", help="check local environment and dependencies")
    p_doc.add_argument("--json", action="store_true", help="emit JSON report")
    p_llm = sub.add_parser("llm-check", help="send one structured-output smoke request to the configured LLM")
    p_llm.add_argument("--json", action="store_true", help="emit JSON result")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "version":
        print(f"smart-file-organizer {__version__}")
        return 0
    if args.command == "doctor":
        cfg = load_config(args.config)
        if args.json:
            from backend.env_check import collect_env_report

            print(json.dumps(collect_env_report(cfg), ensure_ascii=False, indent=2))
            report = collect_env_report(cfg)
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
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
