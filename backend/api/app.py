"""FastAPI application factory for the local fixed workbench (P4).

Security model (docs/02 §5, docs/03 §7, SEC-02/03/04/05/16):
- binds loopback only (enforced by the launcher) and rejects non-loopback Host headers;
- rejects any non-loopback Origin and cross-site fetch metadata;
- every /api/v1 endpoint except POST /session and GET /health requires a valid
  loopback-bound local session cookie plus a matching X-CSRF-Token header;
- the only endpoint that can start an execution is the fixed UI confirmation
  endpoint, which delegates to the P3 approval gateway (single-use approval).
"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend import __version__
from backend.api import service
from backend.api.context import ApiContext, StorePool
from backend.api.errors import (
    ApiError,
    status_for_classification,
    status_for_execution,
    status_for_task,
)
from backend.api.jobs import JobManager
from backend.api.schemas import (
    AnalyzeIn,
    ClassifyIn,
    CleanupIn,
    ConfirmIn,
    NamingPolicyIn,
    PlanCreateIn,
    RemainingPlanIn,
    ReviewPatchIn,
    TaskCreateIn,
    TaxonomyConfirmIn,
    TaxonomyEditIn,
    TaxonomyGenerateIn,
)
from backend.classification.classify import classify_task
from backend.classification.errors import ClassificationError
from backend.classification.review import batch_confirm, review_file
from backend.classification.taxonomy import confirm_taxonomy, edit_taxonomy, generate_taxonomy
from backend.config import AppConfig, load_config
from backend.domain.models import utc_now
from backend.execution.approval import confirm_and_start
from backend.execution.errors import ExecutionError
from backend.execution.executor import (
    cleanup_outputs,
    execution_report,
    reconcile_execution,
    remaining_plan,
    run_execution,
)
from backend.llm.provider import LLMError
from backend.naming.policy import ensure_naming_policy, set_naming_policy
from backend.pipeline.analyze import (
    CONSENT_POLICY_VERSION,
    CONSENT_SCOPES,
    TaskError,
    analyze_task,
    create_task,
)
from backend.planning.plan import build_plan_draft, plan_is_review_complete, plan_preview
from backend.security.session import (
    LocalSession,
    LocalSessionStore,
    SessionError,
    normalize_loopback_origin,
)

SESSION_COOKIE = "sfo_session"
ROOT = Path(__file__).resolve().parents[2]
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; font-src 'self'; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


# --------------------------------------------------------------------- helpers
def _host_is_loopback(host: str | None) -> bool:
    if not host:
        return False
    h = host.strip().lower()
    if h.startswith("["):
        end = h.find("]")
        if end == -1:
            return False
        name, rest = h[1:end], h[end + 1 :]
        if rest and not re.fullmatch(r":\d{1,5}", rest):
            return False
        return name == "::1"
    name, _, port = h.partition(":")
    if port and not port.isdigit():
        return False
    return name in ("127.0.0.1", "localhost")


def _request_origin(request: Request) -> str:
    origin = request.headers.get("origin")
    if origin is not None:
        return normalize_loopback_origin(origin)
    return normalize_loopback_origin(f"http://{request.headers.get('host') or ''}")


def _error_response(status_code: int, code: str, message: str, details: Any = None, request_id: str | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"code": code, "message": message, "details": details if details is not None else {}, "request_id": request_id},
    )


def _plan_summary(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "plan_id": plan["plan_id"],
        "task_id": plan["task_id"],
        "revision": int(plan["revision"]),
        "taxonomy_version": int(plan["taxonomy_version"]),
        "naming_version": int(plan["naming_version"]),
        "source_root": plan["source_root"],
        "target_root": plan["target_root"],
        "digest": plan["digest"],
        "validation_status": plan["validation_status"],
    }


def _slim_taxonomy(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "taxonomy_id": row["id"],
        "task_id": row["task_id"],
        "version": row["version"],
        "status": row["status"],
        "taxonomy": row["taxonomy"],
        "validation": row.get("validation") or {},
        "model": row.get("model"),
        "prompt_version": row.get("prompt_version"),
        "created_at": row.get("created_at"),
    }


def _api_error_from_exception(exc: Exception, request_id: str | None) -> JSONResponse:
    if isinstance(exc, ApiError):
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict(request_id))
    if isinstance(exc, ClassificationError):
        return _error_response(status_for_classification(exc.code), exc.code, exc.message, exc.details, request_id)
    if isinstance(exc, ExecutionError):
        return _error_response(status_for_execution(exc.code), exc.code, exc.message, exc.details, request_id)
    if isinstance(exc, SessionError):
        return _error_response(403, exc.code, exc.message, None, request_id)
    if isinstance(exc, TaskError):
        return _error_response(status_for_task(exc.code), exc.code, exc.message, None, request_id)
    if isinstance(exc, LLMError):
        status = 503 if exc.code in ("API_KEY_MISSING", "api_key_missing") else 502
        return _error_response(status, str(exc.code).upper(), str(exc)[:300], None, request_id)
    raise exc


# ------------------------------------------------------------------ app factory
def create_app(
    cfg: AppConfig | None = None,
    *,
    store_pool: StorePool | None = None,
    session_store: LocalSessionStore | None = None,
    jobs: JobManager | None = None,
    provider_factory: Any = None,
    ocr_client_factory: Any = None,
    frontend_dist: str | Path | None = None,
) -> FastAPI:
    cfg = cfg or load_config()
    dist = Path(frontend_dist) if frontend_dist is not None else ROOT / "frontend" / "dist"
    ctx = ApiContext(
        cfg=cfg,
        stores=store_pool or StorePool(cfg.db_path),
        sessions=session_store or LocalSessionStore(),
        jobs=jobs or JobManager(),
        frontend_dist=dist if dist.is_dir() else None,
        provider_factory=provider_factory,
        ocr_client_factory=ocr_client_factory,
        started_at=utc_now(),
    )

    app = FastAPI(title="smart-file-organizer local workbench", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.ctx = ctx

    # ------------------------------------------------------------- middleware
    @app.middleware("http")
    async def guard(request: Request, call_next):  # type: ignore[no-untyped-def]
        path = request.url.path
        if path.startswith("/api/"):
            if not _host_is_loopback(request.headers.get("host")):
                return _error_response(403, "ORIGIN_REJECTED", "Host header must be a loopback address")
            origin = request.headers.get("origin")
            if origin is not None:
                try:
                    normalize_loopback_origin(origin)
                except SessionError as exc:
                    return _error_response(403, exc.code, exc.message)
            if (request.headers.get("sec-fetch-site") or "").lower() == "cross-site":
                return _error_response(403, "ORIGIN_REJECTED", "cross-site requests are rejected")
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001 - mapped below; never leak secrets
            mapped = _api_error_from_exception(exc, None)
            return mapped
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        else:
            response.headers.setdefault("Content-Security-Policy", CSP)
        return response

    # ------------------------------------------------------ exception handlers
    @app.exception_handler(ApiError)
    async def _h_api(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict(None))

    @app.exception_handler(ClassificationError)
    async def _h_cls(request: Request, exc: ClassificationError) -> JSONResponse:
        return _error_response(status_for_classification(exc.code), exc.code, exc.message, exc.details)

    @app.exception_handler(ExecutionError)
    async def _h_exec(request: Request, exc: ExecutionError) -> JSONResponse:
        return _error_response(status_for_execution(exc.code), exc.code, exc.message, exc.details)

    @app.exception_handler(SessionError)
    async def _h_session(request: Request, exc: SessionError) -> JSONResponse:
        return _error_response(403, exc.code, exc.message)

    @app.exception_handler(TaskError)
    async def _h_task(request: Request, exc: TaskError) -> JSONResponse:
        return _error_response(status_for_task(exc.code), exc.code, exc.message)

    @app.exception_handler(LLMError)
    async def _h_llm(request: Request, exc: LLMError) -> JSONResponse:
        status = 503 if str(exc.code).lower() in ("api_key_missing", "missing_api_key") else 502
        return _error_response(status, str(exc.code).upper(), str(exc)[:300])

    @app.exception_handler(RequestValidationError)
    async def _h_validation(request: Request, exc: RequestValidationError) -> JSONResponse:
        errors = []
        for e in exc.errors()[:10]:
            errors.append({"loc": [str(x) for x in e.get("loc", [])], "msg": str(e.get("msg"))[:200], "type": e.get("type")})
        return _error_response(422, "INVALID_SCHEMA", "request body failed validation", {"errors": errors})

    @app.exception_handler(StarletteHTTPException)
    async def _h_http(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        code = "NOT_FOUND" if exc.status_code == 404 else "HTTP_ERROR"
        return _error_response(exc.status_code, code, str(exc.detail))

    # ---------------------------------------------------------------- session
    def require_session(request: Request) -> LocalSession:
        sid = request.cookies.get(SESSION_COOKIE) or ""
        csrf = request.headers.get("x-csrf-token") or ""
        try:
            origin = _request_origin(request)
            return ctx.sessions.validate(session_id=sid, csrf_token=csrf, origin=origin)
        except SessionError as exc:
            raise ApiError(403, exc.code, exc.message) from exc

    def _csrf_and_origin(request: Request) -> tuple[str, str]:
        csrf = request.headers.get("x-csrf-token") or ""
        try:
            origin = _request_origin(request)
        except SessionError as exc:
            raise ApiError(403, exc.code, exc.message) from exc
        return csrf, origin

    # ------------------------------------------------------------- job runners
    def _run_analyze(task_id: str, consent_remote: bool) -> Any:
        def fn() -> Any:
            store = ctx.stores.get()
            provider = ctx.make_provider()
            ocr = ctx.make_ocr_client()
            result = analyze_task(
                store, ctx.cfg, task_id, provider=provider, ocr_client=ocr, consent_remote=consent_remote
            )
            return result.to_dict()

        return fn

    def _run_taxonomy(task_id: str, user_goal: str | None) -> Any:
        def fn() -> Any:
            store = ctx.stores.get()
            out = generate_taxonomy(store, ctx.cfg, task_id, provider=ctx.make_provider(), user_goal=user_goal)
            rec = out["taxonomy"]
            return {
                "taxonomy_id": rec["id"],
                "version": rec["version"],
                "status": rec["status"],
                "revision": out.get("revision"),
                "corrections": out.get("corrections") or [],
            }

        return fn

    def _run_classify(task_id: str, use_model: bool) -> Any:
        def fn() -> Any:
            store = ctx.stores.get()
            out = classify_task(store, ctx.cfg, task_id, provider=ctx.make_provider(), use_model=use_model)
            return {
                "taxonomy_id": out["taxonomy_id"],
                "taxonomy_version": out["taxonomy_version"],
                "revision": out["revision"],
                "counts": out["counts"],
                "run": out["run"],
            }

        return fn

    def _run_execute(execution_id: str) -> Any:
        def fn() -> Any:
            store = ctx.stores.get()
            report = run_execution(store, ctx.cfg, execution_id)
            return {"execution_id": execution_id, "state": report["state"], "outcome": report["outcome"]}

        return fn

    # ----------------------------------------------------------------- health
    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "version": __version__, "started_at": ctx.started_at}

    @app.post("/api/v1/session")
    def create_session(request: Request) -> Response:
        origin = request.headers.get("origin")
        if origin is None:
            raise ApiError(403, "ORIGIN_REJECTED", "Origin header is required to create a local session")
        try:
            norm = normalize_loopback_origin(origin)
            sess = ctx.sessions.create_session(norm)
        except SessionError as exc:
            raise ApiError(403, exc.code, exc.message) from exc
        body = {
            "csrf_token": sess.csrf_token,
            "origin": sess.origin,
            "actor": sess.actor,
            "channel": sess.channel,
            "expires_at": sess.expires_at,
            "ttl_s": ctx.sessions.ttl_s,
        }
        resp = JSONResponse(body)
        resp.set_cookie(
            SESSION_COOKIE,
            sess.session_id,
            max_age=int(ctx.sessions.ttl_s),
            httponly=True,
            samesite="strict",
            path="/",
        )
        return resp

    @app.get("/api/v1/meta")
    def meta(request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        out = service.meta_view(ctx)
        out["session"] = {"actor": session.actor, "channel": session.channel, "expires_at": session.expires_at}
        return out

    # ------------------------------------------------------------------ tasks
    @app.post("/api/v1/tasks", status_code=201)
    def create_task_route(body: TaskCreateIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        task = create_task(
            store, ctx.cfg, body.source_root, goal=body.goal, consent_remote=body.consent_remote
        )
        from backend.planning.plan import default_target_root

        return {
            "task_id": task["id"],
            "revision": int(task["revision"]),
            "source_root": task["source_root"],
            "goal": task["goal"],
            "phase": task["phase"],
            "state": task["state"],
            "target_root_suggested": default_target_root(task["source_root"]),
        }

    @app.get("/api/v1/tasks")
    def list_tasks(request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        rows = ctx.store.list_tasks()
        return {
            "tasks": [
                {
                    "task_id": r["id"],
                    "source_root": r["source_root"],
                    "goal": r["goal"],
                    "phase": r["phase"],
                    "state": r["state"],
                    "revision": int(r["revision"]),
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ]
        }

    @app.get("/api/v1/tasks/{task_id}")
    def get_task(task_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        return service.task_detail(ctx, task_id)

    @app.post("/api/v1/tasks/{task_id}/analyze", status_code=202)
    def analyze(task_id: str, body: AnalyzeIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        task = service.require_task(store, task_id)
        service.require_revision(task, body.revision)
        if task["state"] in ("EXECUTING", "COMPLETED", "PARTIAL", "FAILED", "STALE"):
            raise ApiError(409, "INVALID_TASK_STATE", f"task is {task['state']}; analysis cannot restart after organizing began")
        existing = ctx.jobs.active_for(task_id=task_id, kind="analyze")
        if existing is not None:
            return {"job_id": existing.id, "task_id": task_id, "state": existing.state}
        if body.consent_remote and not store.has_consent(task_id, CONSENT_SCOPES):
            store.grant_consent(task_id, ",".join(CONSENT_SCOPES), CONSENT_POLICY_VERSION)
        job = ctx.jobs.submit(task_id=task_id, kind="analyze", fn=_run_analyze(task_id, body.consent_remote))
        return {"job_id": job.id, "task_id": task_id, "state": job.state}

    @app.post("/api/v1/tasks/{task_id}/resume-analysis", status_code=202)
    def resume_analysis(task_id: str, body: AnalyzeIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        return analyze(task_id, body, request, session)

    @app.get("/api/v1/jobs/{job_id}")
    def get_job(job_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        job = ctx.jobs.get(job_id)
        if job is None:
            raise ApiError(404, "JOB_NOT_FOUND", f"unknown job: {job_id}")
        return job.to_dict()

    @app.post("/api/v1/jobs/{job_id}/cancel")
    def cancel_job(job_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        job = ctx.jobs.get(job_id)
        if job is None:
            raise ApiError(404, "JOB_NOT_FOUND", f"unknown job: {job_id}")
        if job.state not in ("QUEUED", "RUNNING"):
            return {"job_id": job_id, "state": job.state, "cancel_requested": False}
        if job.kind == "analyze" and job.task_id:
            ctx.store.request_cancel(job.task_id)
            return {"job_id": job_id, "state": job.state, "cancel_requested": True}
        if job.kind == "execute" and job.target_id:
            ctx.store.request_cancel_execution(job.target_id)
            return {"job_id": job_id, "state": job.state, "cancel_requested": True}
        return {"job_id": job_id, "state": job.state, "cancel_requested": False}

    # ------------------------------------------------------------ files & review
    @app.get("/api/v1/tasks/{task_id}/files")
    def list_files(
        task_id: str,
        request: Request,
        filter: str = "all",
        q: str = "",
        sort: str = "path",
        page: int = 1,
        page_size: int = 50,
        session: LocalSession = Depends(require_session),
    ) -> dict[str, Any]:
        store = ctx.store
        service.require_task(store, task_id)
        rows = service.task_file_rows(store, ctx.cfg, task_id)
        counts = service.decision_counts(rows)
        filtered = service.filter_rows(rows, filter_name=filter, q=q, sort=sort)
        page_size = max(1, min(int(page_size or 50), 500))
        page = max(1, int(page or 1))
        total = len(filtered)
        start = (page - 1) * page_size
        return {
            "task_id": task_id,
            "items": filtered[start : start + page_size],
            "total": total,
            "page": page,
            "page_size": page_size,
            "counts": counts,
        }

    @app.get("/api/v1/tasks/{task_id}/files/{file_id}")
    def get_file(task_id: str, file_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        return service.file_detail(ctx, task_id, file_id)

    @app.get("/api/v1/tasks/{task_id}/relations")
    def get_relations(task_id: str, request: Request, file_id: str | None = None, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        service.require_task(store, task_id)
        rels = service.relations_view(store, task_id, file_id)
        return {"task_id": task_id, "file_id": file_id, "relations": rels, "count": len(rels)}

    @app.get("/api/v1/tasks/{task_id}/validation")
    def get_validation(task_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        service.require_task(store, task_id)
        return {"task_id": task_id, "validation": service.validation_view(store, task_id)}

    @app.get("/api/v1/tasks/{task_id}/reviews")
    def list_reviews(task_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        service.require_task(store, task_id)
        rows = store.list_reviews(task_id)
        return {"task_id": task_id, "reviews": rows[-300:]}

    # -------------------------------------------------------------- taxonomy
    @app.get("/api/v1/tasks/{task_id}/taxonomy")
    def get_taxonomy(task_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        service.require_task(store, task_id)
        rows = service.task_file_rows(store, ctx.cfg, task_id)
        out = service.taxonomy_view(store, task_id, rows)
        out["decisions"] = service.decision_counts(rows)
        out["categories_in_use"] = out["category_counts"]
        return out

    @app.post("/api/v1/tasks/{task_id}/taxonomy/generate", status_code=202)
    def taxonomy_generate(task_id: str, body: TaxonomyGenerateIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        task = service.require_task(store, task_id)
        service.require_revision(task, body.revision)
        if task["state"] != "REVIEW_READY":
            raise ApiError(409, "ANALYSIS_NOT_COMPLETE", f"task state is {task['state']}; analysis must reach REVIEW_READY first")
        existing = ctx.jobs.active_for(task_id=task_id, kind="taxonomy")
        if existing is not None:
            return {"job_id": existing.id, "task_id": task_id, "state": existing.state}
        job = ctx.jobs.submit(task_id=task_id, kind="taxonomy", fn=_run_taxonomy(task_id, body.user_goal))
        return {"job_id": job.id, "task_id": task_id, "state": job.state}

    @app.put("/api/v1/tasks/{task_id}/taxonomy")
    def taxonomy_edit(task_id: str, body: TaxonomyEditIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        out = edit_taxonomy(
            ctx.store,
            ctx.cfg,
            task_id,
            expected_revision=body.expected_revision,
            primary_dimension=body.primary_dimension,
            rationale=body.rationale,
            categories=body.categories,
            unresolved_file_ids=body.unresolved_file_ids,
        )
        return {
            "taxonomy": _slim_taxonomy(out["taxonomy"]),
            "revision": out["revision"],
            "requires_reconfirm": True,
        }

    @app.post("/api/v1/tasks/{task_id}/taxonomy/confirm")
    def taxonomy_confirm(task_id: str, body: TaxonomyConfirmIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        out = confirm_taxonomy(
            ctx.store, ctx.cfg, task_id, expected_revision=body.revision, version=body.taxonomy_version
        )
        return {
            "taxonomy": _slim_taxonomy(out["taxonomy"]),
            "revision": out["revision"],
            "already_confirmed": out["already_confirmed"],
        }

    @app.post("/api/v1/tasks/{task_id}/classify", status_code=202)
    def classify(task_id: str, body: ClassifyIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        task = service.require_task(store, task_id)
        service.require_revision(task, body.revision)
        if task["state"] != "REVIEW_READY":
            raise ApiError(409, "ANALYSIS_NOT_COMPLETE", f"task state is {task['state']}; analysis must reach REVIEW_READY first")
        if store.confirmed_taxonomy(task_id) is None:
            raise ApiError(409, "TAXONOMY_NOT_CONFIRMED", "confirm the latest taxonomy version before classifying")
        existing = ctx.jobs.active_for(task_id=task_id, kind="classify")
        if existing is not None:
            return {"job_id": existing.id, "task_id": task_id, "state": existing.state}
        job = ctx.jobs.submit(task_id=task_id, kind="classify", fn=_run_classify(task_id, body.use_model))
        return {"job_id": job.id, "task_id": task_id, "state": job.state}

    @app.patch("/api/v1/tasks/{task_id}/reviews")
    def patch_reviews(task_id: str, body: ReviewPatchIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        task = service.require_task(store, task_id)
        action = (body.action or "").replace("-", "_")
        if action == "batch_confirm":
            if not body.file_ids:
                raise ApiError(422, "INVALID_SCHEMA", "file_ids is required for batch_confirm")
            out = batch_confirm(store, ctx.cfg, task_id, body.file_ids, expected_revision=body.revision)
            return {"action": action, **out}
        if action not in ("confirm", "set_category", "skip", "keep_original", "use_suggestion"):
            raise ApiError(422, "INVALID_ACTION", f"unsupported review action: {body.action}")
        if not body.file_ids:
            raise ApiError(422, "INVALID_SCHEMA", "file_ids is required")
        revision = int(body.revision)
        updated: list[dict[str, Any]] = []
        for fid in dict.fromkeys(body.file_ids):
            out = review_file(
                store,
                ctx.cfg,
                task_id,
                fid,
                expected_revision=revision,
                action=action,
                category_id=body.category_id,
                name=body.name,
                actor=session.actor,
            )
            revision = int(out["revision"])
            updated.append({"file_id": fid, "review_state": out["decision"]["review_state"], "category_id": out["decision"]["category_id"]})
        return {"action": action, "updated": updated, "revision": revision}

    # ----------------------------------------------------------------- naming
    @app.get("/api/v1/tasks/{task_id}/naming-policy")
    def get_naming_policy(task_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        service.require_task(store, task_id)
        policy = store.latest_naming_policy(task_id) or ensure_naming_policy(store, ctx.cfg, task_id)
        return {"task_id": task_id, "policy": policy}

    @app.put("/api/v1/tasks/{task_id}/naming-policy")
    def put_naming_policy(task_id: str, body: NamingPolicyIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        payload = {k: v for k, v in body.model_dump().items() if k != "revision" and v is not None}
        out = set_naming_policy(
            ctx.store, ctx.cfg, task_id, expected_revision=body.revision, payload=payload, actor=session.actor
        )
        return {"policy": out["policy"], "revision": out["revision"]}

    # ------------------------------------------------------------------ plans
    @app.post("/api/v1/tasks/{task_id}/plans", status_code=201)
    def create_plan(task_id: str, body: PlanCreateIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        task = service.require_task(store, task_id)
        service.require_revision(task, body.revision)
        out = build_plan_draft(store, ctx.cfg, task_id, target_root=body.target_root)
        return {"plan": _plan_summary(out["plan"]), "preview": out["preview"]}

    @app.get("/api/v1/plans/{plan_id}")
    def get_plan(plan_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        pv = plan_preview(store, plan_id)
        plan = pv["frozen_plan"]
        task = store.get_task(plan["task_id"])
        tax = store.confirmed_taxonomy(plan["task_id"])
        decs: dict[str, dict[str, Any]] = {}
        cat_names: dict[str, str] = {}
        if tax is not None:
            decs = {d["file_id"]: d for d in store.list_decisions(plan["task_id"], tax["id"])}
            cat_names = {c["category_id"]: c["name"] for c in tax["taxonomy"].get("categories", [])}
        all_files = store.list_files(plan["task_id"])
        files = {f["id"]: f for f in all_files}
        names: dict[str, dict[str, Any]] = {}
        # One batched profile fetch for the whole plan view (was 2 x N queries:
        # once for compute_task_names and again per entry below).
        profiles_all = store.get_profiles([f["id"] for f in all_files])
        if tax is not None and decs:
            from backend.naming.naming import compute_task_names
            from backend.naming.policy import default_policy_dict

            policy = store.latest_naming_policy(plan["task_id"]) or default_policy_dict(ctx.cfg)
            names = compute_task_names(
                files=all_files,
                profiles=profiles_all,
                decisions=list(decs.values()),
                taxonomy=tax["taxonomy"],
                policy=policy,
            )
        conflict_ids = {
            c.get("file_id") for c in (pv.get("conflicts") or []) if isinstance(c, dict) and c.get("file_id")
        }
        enriched_entries = []
        for e in plan.get("entries", []):
            fid = e["file_id"]
            f = files.get(fid) or {}
            d = decs.get(fid) or {}
            nm = names.get(fid) or {}
            sf = d.get("server_fields") or {}
            prof_row = profiles_all.get(fid)
            prof_data = (prof_row or {}).get("profile") or {}
            orig_name = f.get("original_name")
            target_name = None
            if e.get("target_rel"):
                target_name = str(e["target_rel"]).rsplit("/", 1)[-1]
            suggested_name = target_name or nm.get("name")
            if e.get("skip_reason") == "NAME_CONFLICT" or nm.get("conflict") or fid in conflict_ids:
                name_status = "conflict"
            elif nm.get("override"):
                name_status = "kept_original" if nm.get("name") == orig_name else "manual"
            elif nm.get("kept_original") or (target_name and orig_name and target_name == orig_name):
                name_status = "kept_original"
            elif target_name and orig_name and target_name != orig_name:
                name_status = "renamed"
            else:
                name_status = None
            kept_original = bool(name_status == "kept_original")
            renamed = bool(name_status == "renamed")
            candidates = d.get("candidates") or []
            top_candidate = candidates[0].get("category_id") if candidates and isinstance(candidates[0], dict) else None
            category_changed = bool(
                sf.get("user_override")
                or (top_candidate and d.get("category_id") and top_candidate != d.get("category_id"))
            )
            meta_only = bool(
                prof_row is None
                or prof_data.get("content_parsed") is False
                or str((prof_row or {}).get("basis") or prof_data.get("basis") or "") == "METADATA"
                or str((prof_row or {}).get("basis") or "") == "METADATA"
            )
            insufficient = bool(
                prof_row is None
                or meta_only
                or any(
                    str(r) in ("METADATA_ONLY_INFERENCE", "LOW_EVIDENCE", "METADATA_ONLY", "LEGACY_OFFICE_NO_CONVERTER", "PARSE_FAILED")
                    or "METADATA_ONLY" in str(r)
                    for r in (d.get("review_reasons") or [])
                )
            )
            enriched_entries.append(
                {
                    **e,
                    "original_name": orig_name,
                    "suggested_name": suggested_name,
                    "category_id": d.get("category_id"),
                    "category_name": cat_names.get(d.get("category_id") or ""),
                    "review_state": d.get("review_state"),
                    "review_reasons": d.get("review_reasons") or [],
                    "name_status": name_status,
                    "kept_original": kept_original,
                    "renamed": renamed,
                    "conflict": name_status == "conflict",
                    "category_changed": category_changed,
                    "previous_category_name": cat_names.get((sf.get("user_override") or {}).get("previous_category_id") or ""),
                    "insufficient_evidence": insufficient,
                    "evidence_status": (
                        "missing" if prof_row is None
                        else "metadata_only" if meta_only
                        else "insufficient" if insufficient
                        else "sufficient"
                    ),
                    "name_reason": nm.get("reason_text") or "",
                }
            )
        pv["entries"] = enriched_entries
        pv["filter_counts"] = {
            "all": len(enriched_entries),
            "category_changed": sum(1 for e in enriched_entries if e["category_changed"]),
            "renamed": sum(1 for e in enriched_entries if e["renamed"]),
            "kept_original": sum(1 for e in enriched_entries if e["kept_original"]),
            "conflict": sum(1 for e in enriched_entries if e["conflict"]),
            "skipped": sum(1 for e in enriched_entries if e["operation"] == "SKIP"),
            "insufficient_evidence": sum(1 for e in enriched_entries if e["insufficient_evidence"]),
        }
        approval = store.get_approval_by_plan(plan_id)
        execution_id = None
        if approval is not None and approval.get("consumed_by_execution_id"):
            execution_id = approval["consumed_by_execution_id"]
        else:
            ex = store.get_execution_by_plan(plan_id)
            execution_id = ex["id"] if ex else None
        pv["approval"] = approval
        pv["execution_id"] = execution_id
        blockers: list[str] = []
        if pv.get("stale"):
            blockers.append("PLAN_STALE")
        if plan.get("validation_status") == "INVALID":
            blockers.append("UNRESOLVED_REVIEW")
        if pv.get("target_exists"):
            blockers.append("TARGET_EXISTS")
        if not plan_is_review_complete(store, plan["task_id"]):
            blockers.append("REVIEW_INCOMPLETE")
        if approval is not None:
            blockers.append("ALREADY_CONFIRMED")
        if task is not None and task["state"] == "EXECUTING":
            blockers.append("EXECUTION_ACTIVE")
        pv["blockers"] = blockers
        pv["can_confirm"] = not blockers
        return pv

    @app.post("/api/v1/plans/{plan_id}/confirm-and-organize", status_code=202)
    def confirm_and_organize(
        plan_id: str, body: ConfirmIn, request: Request, session: LocalSession = Depends(require_session)
    ) -> dict[str, Any]:
        csrf, origin = _csrf_and_origin(request)
        result = confirm_and_start(
            ctx.store,
            ctx.cfg,
            plan_id=plan_id,
            revision=body.revision,
            digest=body.digest,
            session_id=session.session_id,
            csrf_token=csrf,
            origin=origin,
            confirmation=body.confirmation,
            session_store=ctx.sessions,
        )
        execution_id = result["execution_id"]
        job = ctx.jobs.submit(
            task_id=result["task_id"],
            kind="execute",
            target_id=execution_id,
            fn=_run_execute(execution_id),
        )
        payload = dict(result)
        payload["job_id"] = job.id
        return payload

    # ------------------------------------------------------------- executions
    @app.get("/api/v1/executions/{execution_id}")
    def get_execution(execution_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        return service.execution_view(ctx, execution_id)

    @app.post("/api/v1/executions/{execution_id}/cancel")
    def cancel_execution(execution_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        store = ctx.store
        ex = store.get_execution(execution_id)
        if ex is None:
            raise ApiError(404, "EXECUTION_NOT_FOUND", f"unknown execution: {execution_id}")
        if ex["state"] not in ("QUEUED", "EXECUTING"):
            raise ApiError(409, "INVALID_EXECUTION_STATE", f"execution is already {ex['state']}")
        store.request_cancel_execution(execution_id)
        return {"execution_id": execution_id, "state": ex["state"], "cancel_requested": True}

    @app.post("/api/v1/executions/{execution_id}/reconcile")
    def reconcile(execution_id: str, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        if ctx.jobs.active_for(target_id=execution_id, kind="execute") is not None:
            raise ApiError(409, "INVALID_EXECUTION_STATE", "execution is still running in this process")
        out = reconcile_execution(ctx.store, ctx.cfg, execution_id)
        return {"reconciled": bool(out["reconciled"]), "report": service.execution_view(ctx, execution_id)}

    @app.post("/api/v1/executions/{execution_id}/remaining-plan")
    def remaining_plan_route(
        execution_id: str, request: Request, body: RemainingPlanIn | None = None, session: LocalSession = Depends(require_session)
    ) -> dict[str, Any]:
        target_root = body.target_root if body is not None else None
        out = remaining_plan(ctx.store, ctx.cfg, execution_id, target_root=target_root)
        return {"plan": _plan_summary(out["plan"]), "preview": out["preview"]}

    @app.get("/api/v1/executions/{execution_id}/report")
    def report(execution_id: str, request: Request, format: str = "json", session: LocalSession = Depends(require_session)) -> Response:
        rep = execution_report(ctx.store, execution_id)
        if format == "csv":
            body = "\ufeff" + service.report_csv(rep)
            return Response(
                content=body,
                media_type="text/csv; charset=utf-8",
                headers={"Content-Disposition": f'attachment; filename="execution_{execution_id[:8]}_report.csv"'},
            )
        return JSONResponse(rep, headers={"Content-Disposition": f'inline; filename="execution_{execution_id[:8]}_report.json"'})

    @app.post("/api/v1/executions/{execution_id}/cleanup")
    def cleanup(execution_id: str, body: CleanupIn, request: Request, session: LocalSession = Depends(require_session)) -> dict[str, Any]:
        csrf, origin = _csrf_and_origin(request)
        out = cleanup_outputs(
            ctx.store,
            ctx.cfg,
            execution_id,
            session_id=session.session_id,
            csrf_token=csrf,
            origin=origin,
            confirmation=body.confirmation,
            session_store=ctx.sessions,
        )
        return {**out, "report": service.execution_view(ctx, execution_id)}

    # ------------------------------------------------------------- frontend SPA
    if ctx.frontend_dist is not None:
        assets = ctx.frontend_dist / "assets"
        if assets.is_dir():
            app.mount("/assets", StaticFiles(directory=str(assets)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str, request: Request) -> Response:
        if request.url.path == "/api" or request.url.path.startswith("/api/"):
            raise ApiError(404, "NOT_FOUND", "unknown API route")
        dist = ctx.frontend_dist
        if dist is None or not (dist / "index.html").is_file():
            return JSONResponse(
                status_code=503,
                content={
                    "code": "FRONTEND_NOT_BUILT",
                    "message": "frontend/dist is missing; run 'npm run build' in frontend/ first",
                    "details": {},
                    "request_id": None,
                },
            )
        base = dist.resolve()
        if full_path:
            candidate = (dist / full_path).resolve()
            try:
                candidate.relative_to(base)
            except ValueError:
                raise ApiError(404, "NOT_FOUND", "not found")
            if candidate.is_file():
                return FileResponse(candidate)
        return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

    return app


def default_frontend_dist() -> Path:
    return Path(os.environ.get("ORGANIZER_FRONTEND_DIST") or (ROOT / "frontend" / "dist"))


def serve_main(
    *,
    cfg: AppConfig | None = None,
    host: str = "127.0.0.1",
    port: int = 8765,
    frontend_dist: str | Path | None = None,
    open_browser: bool = False,
) -> int:
    """Run the local workbench. Refuses non-loopback hosts; the API never listens on LAN."""
    import threading
    import webbrowser

    import uvicorn

    if host not in ("127.0.0.1", "localhost", "::1"):
        print("refusing to bind non-loopback host; use 127.0.0.1, localhost or ::1")
        return 2
    cfg = cfg or load_config()
    dist = Path(frontend_dist) if frontend_dist else default_frontend_dist()
    app = create_app(cfg, frontend_dist=dist)
    shown_host = f"[{host}]" if ":" in host else host
    url = f"http://{shown_host}:{port}/"
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    print(f"smart-file-organizer workbench: {url} (loopback only; Ctrl+C to stop)")
    uvicorn.run(app, host=host, port=int(port), log_level="warning", access_log=False)
    return 0
