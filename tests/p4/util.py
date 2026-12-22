"""P4 API test helpers: TestClient with a real loopback session, job polling and API flow shortcuts."""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.security.session import LocalSessionStore
from tests.p1.util import make_cfg
from tests.p4.provider import DEFAULT_DATASET, WorkbenchProvider, write_dataset

ORIGIN = "http://127.0.0.1:8765"


@dataclass
class ApiEnv:
    cfg: Any
    app: Any
    client: TestClient
    csrf: str
    origin: str
    tmp: Path
    sessions: LocalSessionStore = field(default=None)  # type: ignore[assignment]

    def headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        h = {"X-CSRF-Token": self.csrf, "Origin": self.origin}
        if extra:
            h.update(extra)
        return h

    # ------------------------------------------------------------ convenience
    def post(self, path: str, json: Any = None, **kw: Any):
        return self.client.post(path, json=json, headers=self.headers(kw.pop("headers", None)), **kw)

    def put(self, path: str, json: Any = None, **kw: Any):
        return self.client.put(path, json=json, headers=self.headers(kw.pop("headers", None)), **kw)

    def patch(self, path: str, json: Any = None, **kw: Any):
        return self.client.patch(path, json=json, headers=self.headers(kw.pop("headers", None)), **kw)

    def get(self, path: str, **kw: Any):
        return self.client.get(path, headers=self.headers(kw.pop("headers", None)), **kw)

    def wait_job(self, job_id: str, *, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        last: dict[str, Any] = {}
        while time.time() < deadline:
            r = self.get(f"/api/v1/jobs/{job_id}")
            assert r.status_code == 200, r.text
            last = r.json()
            if last["state"] in ("SUCCEEDED", "FAILED"):
                return last
            time.sleep(0.05)
        raise AssertionError(f"job {job_id} did not finish in {timeout}s: {last}")

    def wait_execution(self, execution_id: str, *, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.time() + timeout
        last: dict[str, Any] = {}
        while time.time() < deadline:
            r = self.get(f"/api/v1/executions/{execution_id}")
            assert r.status_code == 200, r.text
            last = r.json()
            if last["state"] not in ("QUEUED", "EXECUTING") and not last.get("running"):
                return last
            time.sleep(0.05)
        raise AssertionError(f"execution {execution_id} did not finish in {timeout}s: {last}")


def make_env(
    tmp_path: Path,
    *,
    provider_factory: Any = None,
    session_store: LocalSessionStore | None = None,
    frontend_dist: Path | None = None,
) -> ApiEnv:
    cfg = make_cfg(tmp_path)
    sessions = session_store or LocalSessionStore()
    app = create_app(
        cfg,
        session_store=sessions,
        provider_factory=provider_factory or WorkbenchProvider,
        frontend_dist=frontend_dist or (tmp_path / "no-frontend-dist"),
    )
    client = TestClient(app, base_url=ORIGIN)
    r = client.post("/api/v1/session", headers={"Origin": ORIGIN})
    assert r.status_code == 200, r.text
    return ApiEnv(
        cfg=cfg, app=app, client=client, csrf=r.json()["csrf_token"], origin=ORIGIN, tmp=tmp_path, sessions=sessions
    )


def seed_dataset(tmp_path: Path, spec: dict[str, Any] | None = None, *, name: str = "dataset") -> Path:
    return write_dataset(tmp_path, spec or DEFAULT_DATASET, name=name)


def run_analysis(env: ApiEnv, src: Path, *, goal: str = "整理医疗设备采购资料") -> dict[str, Any]:
    r = env.post("/api/v1/tasks", {"source_root": str(src), "goal": goal})
    assert r.status_code == 201, r.text
    task = r.json()
    r = env.post(
        f"/api/v1/tasks/{task['task_id']}/analyze",
        {"revision": task["revision"], "consent_remote": True},
    )
    assert r.status_code == 202, r.text
    job = env.wait_job(r.json()["job_id"])
    assert job["state"] == "SUCCEEDED", job
    detail = env.get(f"/api/v1/tasks/{task['task_id']}").json()
    return {"task_id": task["task_id"], "job": job, "detail": detail}


def run_taxonomy_and_classify(env: ApiEnv, task_id: str) -> dict[str, Any]:
    detail = env.get(f"/api/v1/tasks/{task_id}").json()
    r = env.post(f"/api/v1/tasks/{task_id}/taxonomy/generate", {"revision": detail["revision"]})
    assert r.status_code == 202, r.text
    job = env.wait_job(r.json()["job_id"])
    assert job["state"] == "SUCCEEDED", job
    tax = env.get(f"/api/v1/tasks/{task_id}/taxonomy").json()
    version = tax["latest"]["version"]
    detail = env.get(f"/api/v1/tasks/{task_id}").json()
    r = env.post(
        f"/api/v1/tasks/{task_id}/taxonomy/confirm",
        {"revision": detail["revision"], "taxonomy_version": version},
    )
    assert r.status_code == 200, r.text
    r = env.post(f"/api/v1/tasks/{task_id}/classify", {"revision": r.json()["revision"], "use_model": True})
    assert r.status_code == 202, r.text
    job = env.wait_job(r.json()["job_id"])
    assert job["state"] == "SUCCEEDED", job
    return env.get(f"/api/v1/tasks/{task_id}").json()


def resolve_all_reviews(env: ApiEnv, task_id: str, *, skip_other: bool = False) -> dict[str, Any]:
    """Batch-confirm PROPOSED items and resolve NEEDS_REVIEW items via set_category cat-other."""
    detail = env.get(f"/api/v1/tasks/{task_id}").json()
    rows = env.get(f"/api/v1/tasks/{task_id}/files?page_size=500").json()["items"]
    proposed = [r["file_id"] for r in rows if (r.get("decision") or {}).get("review_state") == "PROPOSED"]
    if proposed:
        r = env.patch(f"/api/v1/tasks/{task_id}/reviews", {"revision": detail["revision"], "action": "batch_confirm", "file_ids": proposed})
        assert r.status_code == 200, r.text
        detail = env.get(f"/api/v1/tasks/{task_id}").json()
    needs = [r["file_id"] for r in rows if (r.get("decision") or {}).get("review_state") == "NEEDS_REVIEW"]
    for fid in needs:
        r = env.patch(
            f"/api/v1/tasks/{task_id}/reviews",
            {"revision": detail["revision"], "action": "skip" if skip_other else "set_category", "file_ids": [fid], "category_id": None if skip_other else "cat-other"},
        )
        assert r.status_code == 200, r.text
        detail = env.get(f"/api/v1/tasks/{task_id}").json()
    return detail


def build_plan(env: ApiEnv, task_id: str, *, target_root: str | None = None) -> dict[str, Any]:
    detail = env.get(f"/api/v1/tasks/{task_id}").json()
    body: dict[str, Any] = {"revision": detail["revision"]}
    if target_root is not None:
        body["target_root"] = target_root
    r = env.post(f"/api/v1/tasks/{task_id}/plans", body)
    assert r.status_code == 201, r.text
    out = r.json()
    plan_id = out["plan"]["plan_id"]
    return {"plan": out["plan"], "preview": out["preview"], "view": env.get(f"/api/v1/plans/{plan_id}").json()}


def full_flow_to_plan(env: ApiEnv, tmp_path: Path, *, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    src = seed_dataset(tmp_path, spec)
    analysis = run_analysis(env, src)
    task_id = analysis["task_id"]
    detail = run_taxonomy_and_classify(env, task_id)
    detail = resolve_all_reviews(env, task_id)
    plan = build_plan(env, task_id)
    return {"task_id": task_id, "src": src, "detail": detail, **plan}
