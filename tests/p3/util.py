"""P3 test helpers: isolated temp tasks + test-only confirmation fixtures.

These fixtures only exist in the test environment. The production CLI has no
command that can create a session, approve a plan or start an execution.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.classification.classify import classify_task, decisions_with_files
from backend.classification.review import batch_confirm, review_file
from backend.execution.approval import confirm_and_start
from backend.planning.plan import build_plan_draft
from backend.security.session import LocalSession, LocalSessionStore
from tests.p2.test_classify_review import contract_profile, generic_profile, meeting_profile, metadata_profile
from tests.p2.util import FakeP2Provider, seed_task, setup_confirmed_taxonomy

ORIGIN = "http://127.0.0.1:8765"


@dataclass
class P3Env:
    task: Any
    plan: dict
    preview: dict
    sessions: LocalSessionStore
    session: LocalSession
    origin: str

    @property
    def store(self):
        return self.task.store

    @property
    def cfg(self):
        return self.task.cfg

    @property
    def task_id(self) -> str:
        return self.task.task_id

    def confirm(self, **overrides: Any) -> dict[str, Any]:
        kwargs: dict[str, Any] = dict(
            plan_id=self.plan["plan_id"],
            revision=self.plan["revision"],
            digest=self.plan["digest"],
            session_id=self.session.session_id,
            csrf_token=self.session.csrf_token,
            origin=self.origin,
            confirmation=True,
            session_store=self.sessions,
        )
        kwargs.update(overrides)
        return confirm_and_start(self.store, self.cfg, **kwargs)


def make_test_sessions() -> tuple[LocalSessionStore, LocalSession, str]:
    sessions = LocalSessionStore()
    sess = sessions.create_session(ORIGIN)
    return sessions, sess, ORIGIN


def build_env(
    tmp_path: Path,
    files: dict[str, Any],
    *,
    goal: str = "整理医疗设备采购资料",
    target_root: str | None = None,
    confirm_ordinary: bool = True,
) -> P3Env:
    """Create a task in tmp_path with seeded files, confirmed taxonomy and a DRAFT plan."""
    task = seed_task(tmp_path, goal=goal)
    for rel, prof in files.items():
        task.add(rel, prof)
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    rows = decisions_with_files(task.store, task.task_id)
    rev = task.store.get_task(task.task_id)["revision"]
    proposed = [r["file_id"] for r in rows if r["review_state"] == "PROPOSED"]
    if confirm_ordinary and proposed:
        batch_confirm(task.store, task.cfg, task.task_id, proposed, expected_revision=rev)
    for r in decisions_with_files(task.store, task.task_id):
        if r["review_state"] == "NEEDS_REVIEW":
            cur = task.store.get_task(task.task_id)["revision"]
            review_file(
                task.store, task.cfg, task.task_id, r["file_id"],
                expected_revision=cur, action="set_category", category_id="cat-other",
            )
    out = build_plan_draft(task.store, task.cfg, task.task_id, target_root=target_root)
    sessions, sess, origin = make_test_sessions()
    return P3Env(task=task, plan=out["plan"], preview=out["preview"], sessions=sessions, session=sess, origin=origin)


DEFAULT_FILES: dict[str, Any] = {
    "合同/设备采购合同.docx": contract_profile(),
    "会议/项目启动会.docx": meeting_profile(),
    "杂项/说明.txt": generic_profile(),
}

__all__ = [
    "DEFAULT_FILES",
    "ORIGIN",
    "P3Env",
    "build_env",
    "contract_profile",
    "generic_profile",
    "make_test_sessions",
    "meeting_profile",
    "metadata_profile",
]
