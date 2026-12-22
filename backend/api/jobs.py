"""In-process background jobs for long-running analysis/classification/execution work.

A job never authorizes anything by itself: every worker thread re-validates the
persisted task/plan/approval state (and the executor re-checks the consumed
approval bound to the execution) before acting. Job state is a UI convenience;
the SQLite task/execution rows remain the source of truth.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Callable

from backend.domain.models import new_id, utc_now

ACTIVE_STATES = ("QUEUED", "RUNNING")


@dataclass
class Job:
    id: str
    task_id: str | None
    kind: str
    target_id: str | None
    state: str = "QUEUED"
    created_at: str = ""
    started_at: str | None = None
    finished_at: str | None = None
    error: dict[str, Any] | None = None
    result: Any = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.id,
            "task_id": self.task_id,
            "kind": self.kind,
            "target_id": self.target_id,
            "state": self.state,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "result": self.result,
        }


class JobManager:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []

    # ------------------------------------------------------------------ lookup
    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def active_for(
        self,
        *,
        task_id: str | None = None,
        kind: str | None = None,
        target_id: str | None = None,
    ) -> Job | None:
        with self._lock:
            for jid in reversed(self._order):
                j = self._jobs[jid]
                if j.state not in ACTIVE_STATES:
                    continue
                if task_id is not None and j.task_id != task_id:
                    continue
                if kind is not None and j.kind != kind:
                    continue
                if target_id is not None and j.target_id != target_id:
                    continue
                return j
        return None

    def latest_for_target(self, target_id: str, *, kind: str | None = None) -> Job | None:
        with self._lock:
            for jid in reversed(self._order):
                j = self._jobs[jid]
                if j.target_id != target_id:
                    continue
                if kind is not None and j.kind != kind:
                    continue
                return j
        return None

    # ------------------------------------------------------------------ submit
    def submit(
        self,
        *,
        task_id: str | None,
        kind: str,
        fn: Callable[[], Any],
        target_id: str | None = None,
    ) -> Job:
        """Start fn in a daemon thread; identical active (task, kind, target) jobs are reused."""
        with self._lock:
            for jid in reversed(self._order):
                j = self._jobs[jid]
                if (
                    j.state in ACTIVE_STATES
                    and j.task_id == task_id
                    and j.kind == kind
                    and j.target_id == target_id
                ):
                    return j
            job = Job(
                id=new_id(),
                task_id=task_id,
                kind=kind,
                target_id=target_id,
                created_at=utc_now(),
            )
            self._jobs[job.id] = job
            self._order.append(job.id)
            if len(self._order) > 500:  # keep memory bounded; active jobs stay referenced by order tail
                for old in self._order[:-400]:
                    self._jobs.pop(old, None)
                self._order = self._order[-400:]
        thread = threading.Thread(target=self._run, args=(job.id, fn), name=f"job-{kind}-{job.id[:8]}", daemon=True)
        thread.start()
        return job

    def _run(self, job_id: str, fn: Callable[[], Any]) -> None:
        with self._lock:
            job = self._jobs[job_id]
            if job.state != "QUEUED":
                return
            job.state = "RUNNING"
            job.started_at = utc_now()
        try:
            result = fn()
        except Exception as exc:  # noqa: BLE001 - every failure is recorded on the job
            code = getattr(exc, "code", None) or "INTERNAL_ERROR"
            message = getattr(exc, "message", None) or str(exc) or type(exc).__name__
            details = getattr(exc, "details", None)
            with self._lock:
                job.state = "FAILED"
                job.finished_at = utc_now()
                job.error = {"code": str(code), "message": str(message)[:500], "details": details or {}}
            return
        with self._lock:
            job.state = "SUCCEEDED"
            job.finished_at = utc_now()
            job.result = result
