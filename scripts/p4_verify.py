"""P4 acceptance verification: fixed visual workbench (FastAPI + React) on loopback.

Runs the reproducible P4 evidence chain on synthetic fixtures only:

1. pytest tests/p4 (API flow + API security) and the full pytest suite
2. frontend production build (`npm run build`)
3. real-browser Playwright E2E (3 specs) with screenshots saved to the run dir
4. CLI checks on the real `organizer serve` entry point:
   - refuses non-loopback hosts (exit code 2)
   - has no confirm/execute/approve shortcut subcommand
   - serves the built SPA and the API on the same loopback origin; unauthenticated
     API access is rejected, session creation requires a loopback Origin header
5. writes artifacts/acceptance/<run-id>/p4_report.{json,md}

Only synthetic fixtures are used; the E2E harness uses the deterministic offline
provider (`tests.p4.provider`). The production server never imports test code.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PY = str(ROOT / ".venv" / "bin" / "python")
ORGANIZER = str(ROOT / ".venv" / "bin" / "organizer")


def _check(checks: list[dict[str, Any]], name: str, ok: bool, detail: Any) -> None:
    checks.append({"name": name, "status": "PASS" if ok else "FAIL", "detail": detail})


def _run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None, timeout: int = 900) -> dict[str, Any]:
    t0 = time.time()
    p = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
    return {
        "cmd": " ".join(cmd),
        "cwd": str(cwd),
        "returncode": p.returncode,
        "duration_s": round(time.time() - t0, 2),
        "stdout_tail": p.stdout[-4000:],
        "stderr_tail": p.stderr[-4000:],
        "stdout": p.stdout,
        "stderr": p.stderr,
    }


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _http(url: str, method: str = "GET", headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], str]:
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = resp.read().decode("utf-8", "replace")
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, body
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in exc.headers.items()}, exc.read().decode("utf-8", "replace")


def _cli_checks(checks: list[dict[str, Any]], work: Path) -> None:
    # 1) non-loopback host refused
    p = _run([ORGANIZER, "serve", "--host", "0.0.0.0", "--port", "8798", "--no-browser"], ROOT, timeout=60)
    _check(
        checks,
        "cli_serve_refuses_non_loopback_host",
        p["returncode"] == 2 and "non-loopback" in (p["stdout"] + p["stderr"]),
        {"returncode": p["returncode"], "output": (p["stdout"] + p["stderr"]).strip()[:300]},
    )

    # 2) no confirm/execute/approve bypass subcommand on the CLI
    h = _run([ORGANIZER, "--help"], ROOT, timeout=60)
    help_text = h["stdout"] + h["stderr"]
    rejected: dict[str, int] = {}
    for word in ("confirm", "execute", "approve", "auto-approve", "organize"):
        r = _run([ORGANIZER, word, "--yes"], ROOT, timeout=60)
        rejected[word] = r["returncode"]
    _check(
        checks,
        "cli_has_no_confirm_or_execute_shortcut",
        all(rc != 0 for rc in rejected.values()) and "--yes" not in help_text,
        {"subcommands_rejected": rejected, "has_yes_flag": "--yes" in help_text},
    )

    # 3) real `organizer serve` on loopback: SPA + API same origin, session + CSRF enforced
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    data_dir = work / "cli_serve_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["ORGANIZER_DATA_DIR"] = str(data_dir)
    cfg_path = work / "no_such_config.toml"
    proc = subprocess.Popen(
        [ORGANIZER, "--config", str(cfg_path), "serve", "--host", "127.0.0.1", "--port", str(port), "--no-browser"],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        health = None
        deadline = time.time() + 25
        while time.time() < deadline:
            if proc.poll() is not None:
                break
            try:
                status, _hdr, _body = _http(f"{base}/api/v1/health")
                if status == 200:
                    health = 200
                    break
            except Exception:
                time.sleep(0.2)
        ok_health = health == 200
        idx_status, idx_headers, idx_body = _http(f"{base}/")
        api_no_session, _, _ = _http(f"{base}/api/v1/meta")
        no_origin, _, _ = _http(f"{base}/api/v1/session", method="POST")
        s_status, s_headers, s_body = _http(
            f"{base}/api/v1/session",
            method="POST",
            headers={"Origin": base, "Content-Type": "application/json"},
        )
        csrf = ""
        cookie = ""
        try:
            csrf = json.loads(s_body).get("csrf_token", "")
            cookie = (s_headers.get("set-cookie") or "").split(";")[0]
        except Exception:
            pass
        meta_status, meta_headers, meta_body = _http(
            f"{base}/api/v1/meta", headers={"Cookie": cookie, "X-CSRF-Token": csrf, "Origin": base}
        )
        provider = {}
        try:
            provider = json.loads(meta_body).get("provider", {})
        except Exception:
            pass
        csp = idx_headers.get("content-security-policy", "")
        _check(
            checks,
            "cli_serve_serves_spa_and_api_same_origin",
            ok_health
            and idx_status == 200
            and "智能文件整理工作台" in idx_body
            and "default-src 'self'" in csp
            and api_no_session == 403
            and no_origin == 403
            and s_status == 200
            and bool(csrf)
            and meta_status == 200
            and set(provider) == {"provider", "model", "base_url", "api_key_configured"}
            and isinstance(provider.get("api_key_configured"), bool)
            and "api_key=" not in meta_body.lower()
            and meta_headers.get("cache-control") == "no-store",
            {
                "health": health,
                "index_status": idx_status,
                "index_has_title": "智能文件整理工作台" in idx_body,
                "csp": csp[:160],
                "api_without_session": api_no_session,
                "session_without_origin": no_origin,
                "session_with_origin": s_status,
                "meta_with_session": meta_status,
                "provider_keys": sorted(provider.keys()),
                "api_cache_control": meta_headers.get("cache-control"),
            },
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="P4 workbench acceptance verification")
    ap.add_argument("--run-id", default="p4_20261222")
    ap.add_argument("--skip-build", action="store_true", help="skip npm run build (reuse existing frontend/dist)")
    ap.add_argument("--skip-e2e", action="store_true", help="skip the Playwright browser E2E")
    ap.add_argument("--pytest-scope", choices=("p4", "all"), default="all")
    args = ap.parse_args(argv)

    out_dir = ROOT / "artifacts" / "acceptance" / args.run_id
    work = out_dir / "tmp"
    work.mkdir(parents=True, exist_ok=True)
    shots = out_dir / "screenshots"
    pw_out = out_dir / "playwright_output"
    checks: list[dict[str, Any]] = []
    runs: dict[str, Any] = {}

    # ---- 1. pytest
    p4 = _run([PY, "-m", "pytest", "tests/p4", "-q"], ROOT)
    (out_dir / "pytest_p4.txt").write_text(p4["stdout"] + p4["stderr"], encoding="utf-8")
    runs["pytest_p4"] = {k: p4[k] for k in ("cmd", "returncode", "duration_s", "stdout_tail")}
    _check(checks, "pytest_p4_api_flow_and_security", p4["returncode"] == 0, p4["stdout_tail"].strip().splitlines()[-1:])
    if args.pytest_scope == "all":
        allr = _run([PY, "-m", "pytest", "-q"], ROOT)
        (out_dir / "pytest_all.txt").write_text(allr["stdout"] + allr["stderr"], encoding="utf-8")
        runs["pytest_all"] = {k: allr[k] for k in ("cmd", "returncode", "duration_s", "stdout_tail")}
        _check(checks, "pytest_full_suite", allr["returncode"] == 0, allr["stdout_tail"].strip().splitlines()[-1:])

    # ---- 2. frontend build
    fe = ROOT / "frontend"
    if not args.skip_build:
        b = _run(["npm", "run", "build"], fe)
        (out_dir / "frontend_build.txt").write_text(b["stdout"] + b["stderr"], encoding="utf-8")
        runs["frontend_build"] = {k: b[k] for k in ("cmd", "returncode", "duration_s", "stdout_tail")}
        _check(checks, "frontend_typecheck_and_build", b["returncode"] == 0, b["stdout_tail"].strip().splitlines()[-3:])
    dist_index = fe / "dist" / "index.html"
    _check(checks, "frontend_dist_present", dist_index.is_file(), str(dist_index))

    # ---- 3. real-browser E2E
    if not args.skip_e2e:
        env = dict(os.environ)
        env["SFO_E2E_SHOTS"] = str(shots)
        env["SFO_E2E_OUTPUT"] = str(pw_out)
        e = _run(["npx", "playwright", "test"], fe, env=env, timeout=1200)
        (out_dir / "e2e_output.txt").write_text(e["stdout"] + e["stderr"], encoding="utf-8")
        runs["playwright_e2e"] = {k: e[k] for k in ("cmd", "returncode", "duration_s", "stdout_tail")}
        pngs = sorted(p.name for p in shots.glob("*.png")) if shots.is_dir() else []
        _check(
            checks,
            "browser_e2e_three_specs_passed",
            e["returncode"] == 0 and "3 passed" in e["stdout"] and len(pngs) >= 15,
            {"returncode": e["returncode"], "tail": e["stdout"].strip().splitlines()[-3:], "screenshots": len(pngs)},
        )

    # ---- 4. CLI checks
    _cli_checks(checks, work)

    status = "PASS" if checks and all(c["status"] == "PASS" for c in checks) else "FAIL"
    report = {
        "run_id": args.run_id,
        "stage": "P4",
        "status": status,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "checks": checks,
        "summary": {c["name"]: c["status"] for c in checks},
        "runs": runs,
        "screenshots_dir": str(shots.relative_to(ROOT)) if shots.is_dir() else None,
        "e2e_specs": [
            "frontend/e2e/workbench.spec.ts (P4-E2E-01 全流程 + 确认前无写入 + SHA-256 校验)",
            "frontend/e2e/plan-change.spec.ts (P4-E2E-02 修改计划后旧确认失效)",
            "frontend/e2e/recovery.spec.ts (P4-E2E-03 中断恢复不自动整理 → 对账 → 剩余计划 → 重新确认)",
        ],
    }
    (out_dir / "p4_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        f"# P4 验收报告（{args.run_id}）",
        "",
        f"- 结论：**{status}**",
        f"- 时间：{report['generated_at']}",
        "- 证据链：pytest（API 流程/安全）→ 前端类型检查与构建 → Playwright 真实浏览器 E2E（合成夹具、确定性离线 provider）→ 真实 `organizer serve` CLI 检查",
        "- 测试专用 provider（`tests.p4.provider`）只被测试/E2E 启动器注入；生产 `organizer serve` 不导入测试代码，也不存在确认/执行快捷入口",
        "",
        "## 检查项",
        "",
        "| 检查 | 结果 | 摘要 |",
        "|---|---|---|",
    ]
    for c in checks:
        detail = json.dumps(c["detail"], ensure_ascii=False)
        lines.append(f"| {c['name']} | {c['status']} | `{detail[:400]}` |")
    lines += ["", "## 运行记录", ""]
    for name, r in runs.items():
        lines.append(f"- `{name}`：exit {r['returncode']}，{r['duration_s']}s — `{r['cmd']}`")
    lines += ["", "## 截图证据", ""]
    if shots.is_dir():
        for p in sorted(shots.glob("*.png")):
            lines.append(f"- `screenshots/{p.name}`")
    lines += [
        "",
        "## 已知限制",
        "",
        "- E2E 使用确定性离线 provider（不调用远程 LLM/OCR），验证的是工作台流程、授权、确认、执行与恢复语义；真实模型质量验收属 P5。",
        "- 真实 `organizer serve` 在无 API Key 环境下仅验证健康检查、同源 SPA 托管、会话/CSRF 与元数据接口；真实分析仍受 P1/P2 约束。",
        "- 浏览器 E2E 以截图 + 测试断言 + 报告为证据，未录制视频。",
    ]
    (out_dir / "p4_report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"status": status, "summary": report["summary"], "out_dir": str(out_dir)}, ensure_ascii=False, indent=2))
    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
