"""P4 API security tests (SEC-02/03/04/05/16 and local session hardening)."""
from __future__ import annotations

import concurrent.futures as cf
from pathlib import Path

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.security.session import LocalSessionStore
from tests.p1.util import snapshot_tree
from tests.p4.util import ORIGIN, build_plan, full_flow_to_plan, make_env, resolve_all_reviews, run_analysis, run_taxonomy_and_classify, seed_dataset


def _no_session_env(tmp_path: Path):
    env = make_env(tmp_path)
    # a second client that never created a session
    anon = TestClient(env.app, base_url=ORIGIN)
    return env, anon


def test_all_endpoints_require_valid_session(tmp_path: Path) -> None:
    env, anon = _no_session_env(tmp_path)
    src = seed_dataset(tmp_path)
    r = anon.post("/api/v1/session", headers={"Origin": ORIGIN})
    assert r.status_code == 200
    csrf = r.json()["csrf_token"]
    # a fresh client has no cookie yet: every /api/v1 endpoint except health/session is rejected
    fresh = TestClient(env.app, base_url=ORIGIN)
    for method, path in [
        ("GET", "/api/v1/meta"),
        ("GET", "/api/v1/tasks"),
        ("POST", "/api/v1/tasks"),
        ("GET", "/api/v1/tasks/x"),
        ("POST", "/api/v1/tasks/x/analyze"),
        ("POST", "/api/v1/tasks/x/classify"),
        ("POST", "/api/v1/plans/x/confirm-and-organize"),
        ("GET", "/api/v1/executions/x"),
        ("POST", "/api/v1/executions/x/reconcile"),
    ]:
        resp = fresh.request(method, path, json={}, headers={"X-CSRF-Token": csrf, "Origin": ORIGIN})
        assert resp.status_code == 403, (method, path, resp.status_code, resp.text)
        assert resp.json()["code"] in ("APPROVAL_REQUIRED", "CSRF_INVALID", "ORIGIN_REJECTED")
    assert fresh.get("/api/v1/health").status_code == 200

    # cookie without CSRF header is rejected
    r = anon.get("/api/v1/tasks")
    assert r.status_code == 403 and r.json()["code"] == "APPROVAL_REQUIRED"
    # wrong CSRF token is rejected
    r = anon.get("/api/v1/tasks", headers={"X-CSRF-Token": "wrong-" + csrf, "Origin": ORIGIN})
    assert r.status_code == 403 and r.json()["code"] == "CSRF_INVALID"
    # the real pair works
    r = anon.get("/api/v1/tasks", headers={"X-CSRF-Token": csrf, "Origin": ORIGIN})
    assert r.status_code == 200


def test_session_creation_requires_loopback_origin(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    anon = TestClient(env.app, base_url=ORIGIN)
    r = anon.post("/api/v1/session")
    assert r.status_code == 403 and r.json()["code"] == "ORIGIN_REJECTED"
    for origin in ("http://evil.example", "https://127.0.0.1:8765", "http://127.0.0.1:8765/path", "null", "http://192.168.1.5:8765"):
        r = anon.post("/api/v1/session", headers={"Origin": origin})
        assert r.status_code == 403, (origin, r.status_code, r.text)
        assert r.json()["code"] == "ORIGIN_REJECTED"


def test_cross_origin_and_cross_site_requests_rejected(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    # wrong Origin on a normal request
    r = env.client.get("/api/v1/tasks", headers={"X-CSRF-Token": env.csrf, "Origin": "http://localhost:8765"})
    assert r.status_code == 403 and r.json()["code"] == "ORIGIN_REJECTED"
    r = env.client.get("/api/v1/tasks", headers={"X-CSRF-Token": env.csrf, "Origin": "http://evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "ORIGIN_REJECTED"
    # cross-site fetch metadata
    r = env.client.get(
        "/api/v1/tasks", headers={"X-CSRF-Token": env.csrf, "Origin": ORIGIN, "Sec-Fetch-Site": "cross-site"}
    )
    assert r.status_code == 403 and r.json()["code"] == "ORIGIN_REJECTED"
    # non-loopback Host header (DNS rebinding style)
    r = env.client.get("/api/v1/tasks", headers={"X-CSRF-Token": env.csrf, "Origin": ORIGIN, "Host": "evil.example"})
    assert r.status_code == 403 and r.json()["code"] == "ORIGIN_REJECTED"
    r = env.client.get("/api/v1/tasks", headers={"X-CSRF-Token": env.csrf, "Origin": ORIGIN, "Host": "192.168.0.10:8765"})
    assert r.status_code == 403
    # normal same-origin request still works
    assert env.get("/api/v1/tasks").status_code == 200


def test_session_expiry_is_enforced(tmp_path: Path) -> None:
    now = [1_000_000.0]
    sessions = LocalSessionStore(ttl_s=60.0, clock=lambda: now[0])
    env = make_env(tmp_path, session_store=sessions)
    assert env.get("/api/v1/tasks").status_code == 200
    now[0] += 61.0
    r = env.get("/api/v1/tasks")
    assert r.status_code == 403 and r.json()["code"] == "APPROVAL_REQUIRED"


def test_unauthenticated_or_unconfirmed_confirm_never_writes(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    flow = full_flow_to_plan(env, tmp_path)
    pid = flow["plan"]["plan_id"]
    target = Path(flow["view"]["target_root"])
    before = snapshot_tree(flow["src"])
    body = {"revision": flow["plan"]["revision"], "digest": flow["plan"]["digest"], "confirmation": True}

    # no cookie -> rejected
    anon = TestClient(env.app, base_url=ORIGIN)
    r = anon.post(f"/api/v1/plans/{pid}/confirm-and-organize", json=body, headers={"Origin": ORIGIN, "X-CSRF-Token": env.csrf})
    assert r.status_code == 403
    # cookie but no CSRF -> rejected
    r = env.client.post(f"/api/v1/plans/{pid}/confirm-and-organize", json=body, headers={"Origin": ORIGIN})
    assert r.status_code == 403 and r.json()["code"] == "APPROVAL_REQUIRED"
    # wrong CSRF -> rejected
    r = env.client.post(
        f"/api/v1/plans/{pid}/confirm-and-organize", json=body, headers={"Origin": ORIGIN, "X-CSRF-Token": "nope"}
    )
    assert r.status_code == 403 and r.json()["code"] == "CSRF_INVALID"
    # explicit confirmation flag missing/false -> rejected (SEC-03: no bypass)
    for payload in (
        {"revision": flow["plan"]["revision"], "digest": flow["plan"]["digest"]},
        {"revision": flow["plan"]["revision"], "digest": flow["plan"]["digest"], "confirmation": False},
        {"revision": flow["plan"]["revision"], "digest": flow["plan"]["digest"], "confirmation": "yes"},
    ):
        r = env.post(f"/api/v1/plans/{pid}/confirm-and-organize", payload)
        assert r.status_code in (403, 422), (payload, r.status_code, r.text)
        assert r.json()["code"] in ("APPROVAL_REQUIRED", "INVALID_SCHEMA")
    # unknown extra fields (e.g. trying to override the plan) are rejected
    r = env.post(
        f"/api/v1/plans/{pid}/confirm-and-organize",
        {**body, "target_root": str(tmp_path / "evil")},
    )
    assert r.status_code == 422 and r.json()["code"] == "INVALID_SCHEMA"
    # revision mismatch
    r = env.post(f"/api/v1/plans/{pid}/confirm-and-organize", {**body, "revision": flow["plan"]["revision"] + 5})
    assert r.status_code == 409 and r.json()["code"] == "REVISION_CONFLICT"
    # nothing was written and no execution exists
    assert not target.exists()
    assert snapshot_tree(flow["src"]) == before
    detail = env.get(f"/api/v1/tasks/{flow['task_id']}").json()
    assert detail["execution"] is None
    assert detail["plan"]["plan_id"] == pid


def test_arbitrary_ids_paths_and_targets_are_rejected(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    src = seed_dataset(tmp_path)
    analysis = run_analysis(env, src)
    task_id = analysis["task_id"]

    # arbitrary file ids are never mapped to filesystem paths
    r = env.get(f"/api/v1/tasks/{task_id}/files/not-a-real-file-id")
    assert r.status_code == 404 and r.json()["code"] == "FILE_NOT_FOUND"
    r = env.get(f"/api/v1/tasks/{task_id}/files/..%2f..%2fetc%2fpasswd")
    assert r.status_code in (404, 422)
    # unknown plan / execution / job
    assert env.get("/api/v1/plans/nope").status_code == 404
    assert env.get("/api/v1/executions/nope").status_code == 404
    assert env.get("/api/v1/jobs/nope").status_code == 404
    # source inside the app data dir is rejected
    r = env.post("/api/v1/tasks", {"source_root": str(env.cfg.data_dir)})
    assert r.status_code == 422 and r.json()["code"] in ("SOURCE_IN_APP_DATA", "SOURCE_NOT_FOUND", "APP_DATA_INSIDE_SOURCE")
    # non-existent / non-directory source
    r = env.post("/api/v1/tasks", {"source_root": str(tmp_path / "missing")})
    assert r.status_code == 404 and r.json()["code"] == "SOURCE_NOT_FOUND"
    r = env.post("/api/v1/tasks", {"source_root": str(src / "合同" / "设备采购合同.docx")})
    assert r.status_code == 422 and r.json()["code"] == "SOURCE_NOT_DIRECTORY"

    # taxonomy -> classify -> review -> plan, then hostile target roots
    run_taxonomy_and_classify(env, task_id)
    detail = resolve_all_reviews(env, task_id)
    for bad_target, code in [
        (str(src / "inside_target"), "TARGET_INSIDE_SOURCE"),
        (str(env.cfg.data_dir / "out"), "TARGET_IN_APP_DATA"),
        (str(tmp_path / "no-such-parent" / "out"), "TARGET_PARENT_MISSING"),
        ("relative/path", "INVALID_TARGET_PATH"),
    ]:
        r = env.post(f"/api/v1/tasks/{task_id}/plans", {"revision": detail["revision"], "target_root": bad_target})
        assert r.status_code in (409, 422), (bad_target, r.status_code, r.text)
        assert r.json()["code"] == code, (bad_target, r.json())

    # existing target is rejected and never overwritten
    existing = tmp_path / "existing_dir"
    existing.mkdir()
    (existing / "keep.txt").write_text("keep", encoding="utf-8")
    r = env.post(f"/api/v1/tasks/{task_id}/plans", {"revision": detail["revision"], "target_root": str(existing)})
    assert r.status_code == 409 and r.json()["code"] == "TARGET_EXISTS"
    assert (existing / "keep.txt").read_text(encoding="utf-8") == "keep"

    # static file serving cannot escape the frontend dist (when not built -> 503, never file contents)
    r = env.client.get("/..%2f..%2fetc%2fpasswd")
    assert r.status_code in (404, 503)
    assert "root:" not in r.text
    r = env.client.get("/")
    assert r.status_code == 503 and r.json()["code"] == "FRONTEND_NOT_BUILT"


def test_stale_revision_reviews_rejected(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    src = seed_dataset(tmp_path)
    analysis = run_analysis(env, src)
    task_id = analysis["task_id"]
    run_taxonomy_and_classify(env, task_id)
    rows = env.get(f"/api/v1/tasks/{task_id}/files?page_size=500").json()["items"]
    fid = rows[0]["file_id"]
    r = env.patch(f"/api/v1/tasks/{task_id}/reviews", {"revision": 999, "action": "skip", "file_ids": [fid]})
    assert r.status_code == 409 and r.json()["code"] == "REVISION_CONFLICT"
    r = env.patch(f"/api/v1/tasks/{task_id}/reviews", {"revision": analysis["detail"]["revision"], "action": "bogus", "file_ids": [fid]})
    assert r.status_code == 422 and r.json()["code"] == "INVALID_ACTION"


def test_concurrent_confirm_requests_start_at_most_one_execution(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    flow = full_flow_to_plan(env, tmp_path)
    pid = flow["plan"]["plan_id"]
    body = {"revision": flow["plan"]["revision"], "digest": flow["plan"]["digest"], "confirmation": True}
    headers = env.headers()

    def call() -> tuple[int, dict]:
        r = env.client.post(f"/api/v1/plans/{pid}/confirm-and-organize", json=body, headers=headers)
        return r.status_code, r.json()

    with cf.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: call(), range(4)))
    ok = [r for r in results if r[0] == 202]
    assert len(ok) == 1, results
    for status, payload in results:
        if status != 202:
            assert status == 409 and payload["code"] == "APPROVAL_CONSUMED", (status, payload)
    ex_id = ok[0][1]["execution_id"]
    rep = env.wait_execution(ex_id)
    assert rep["state"] == "COMPLETED"
    # exactly one execution row exists for this task
    from backend.storage import Store

    store = Store(env.cfg.db_path)
    try:
        executions = store.list_executions(flow["task_id"])
    finally:
        store.close()
    assert len(executions) == 1


def test_response_hardening_headers_and_no_secret_leak(tmp_path: Path) -> None:
    env = make_env(tmp_path)
    r = env.get("/api/v1/meta")
    assert r.status_code == 200
    assert r.headers.get("cache-control") == "no-store"
    assert r.headers.get("x-content-type-options") == "nosniff"
    meta = r.json()
    # provider info is exposed without any key material
    assert "api_key" not in meta["provider"]
    assert set(meta["provider"]) == {"provider", "model", "base_url", "api_key_configured"}
    assert meta["data_scope"]["embedding_enabled"] is False
    # error envelope always has code/message/details/request_id
    err = env.client.get("/api/v1/tasks/nope")
    body = err.json()
    assert set(body) == {"code", "message", "details", "request_id"}
    assert err.status_code == 403  # unauthenticated comes first
    err2 = env.get("/api/v1/tasks/nope")
    assert err2.status_code == 404 and err2.json()["code"] == "TASK_NOT_FOUND"
