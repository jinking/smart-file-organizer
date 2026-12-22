"""Test-only server harness for browser E2E: the real FastAPI app with a
deterministic offline LLM provider, bound to loopback.

Usage: .venv/bin/python -m tests.p4.e2e_server --data-dir <dir> --port <port>

The production `organizer serve` command never imports this module and always
builds the configured real provider. No confirmation shortcut exists here: the
browser still goes through the fixed UI button -> approval gateway.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from backend.api.app import create_app  # noqa: E402
from backend.config import load_config  # noqa: E402
from tests.p4.provider import WorkbenchProvider  # noqa: E402


def make_test_config(data_dir: Path):
    cfg = load_config()
    cfg.data_dir = data_dir
    cfg.credentials_path = data_dir / "no-credentials.env"
    cfg.llm.model = "fake-workbench-e2e"
    cfg.llm.base_url = "http://127.0.0.1:9/v1"
    cfg.llm.api_key_env = "SFO_TEST_NO_KEY"
    return cfg


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--dist", default=str(ROOT / "frontend" / "dist"))
    args = ap.parse_args()
    data_dir = Path(args.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg = make_test_config(data_dir)
    app = create_app(cfg, provider_factory=WorkbenchProvider, frontend_dist=Path(args.dist))
    uvicorn.run(app, host="127.0.0.1", port=int(args.port), log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
