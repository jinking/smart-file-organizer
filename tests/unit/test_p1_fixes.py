"""P1 fixes regression: evidence container bypass + relations refresh freshness.

Two independent defects fixed together:

1. Evidence validation allowed a CHECKLIST / container evidence field
   ("dates", "identifiers", "entities") to substantiate every critical leaf
   below it.  A model could therefore keep an invented contract number /
   issue date / model while quoting unrelated text once.  Now container
   evidence fields are rejected outright (CONTAINER_FIELD_NOT_ALLOWED) and a
   critical field is traceable only by evidence attached to that exact field
   (after leaf-alias normalization).

2. Relations / global validation were computed once at classify time and then
   never refreshed (review edits changed categories but the split-related
   verdict stayed stale); meanwhile the read path (`GET /tasks/{id}` etc.)
   lazily recomputed and wrote the DB on first access.  Now writes invalidate
   (relations_dirty), reads only recompute when invalidated, and a review
   change keeps the relations/validation in sync with the decisions.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from backend.api import service
from backend.classification.review import review_file
from backend.profiling.evidence import _covered, validate_profile


# ---------------------------------------------------------------------------
# 1) evidence container bypass
# ---------------------------------------------------------------------------
_SEG = [{"segment_id": "s1", "text": "合同金额 100 万，合同条款 日期另行约定", "locator": "p1", "source_method": "markitdown"}]
_META = {"original_name": "a.txt", "detected_type": "txt"}


def _validate(prof):
    return validate_profile(prof, file_id="f1", segments=_SEG, metadata=_META, extraction_status="SUCCESS")


def test_container_evidence_cannot_validate_critical_fields() -> None:
    prof = {
        "title": "合同",
        "document_type": "合同",
        "basis": "CONTENT",
        "identifiers": {"contract_number": "FAKE-9999", "document_number": "FAKE-0001"},
        "entities": {"models": ["MODEL-9999"], "organizations": []},
        "dates": {"issue_date": "1999-01-01", "signed_date": None, "expiry_date": None},
        "evidence": [
            {"field": "identifiers", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "合同金额", "locator": "p1"},
            {"field": "entities", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "合同", "locator": "p1"},
            {"field": "dates", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "合同", "locator": "p1"},
        ],
    }
    out, res = _validate(prof)
    assert out["identifiers"]["contract_number"] is None
    assert out["identifiers"]["document_number"] is None
    assert out["entities"]["models"] == []
    assert out["dates"]["issue_date"] is None
    assert set(res.removed_fields) == {
        "dates.issue_date", "identifiers.document_number", "identifiers.contract_number", "entities.models",
    }
    assert all(i["reason"] == "CONTAINER_FIELD_NOT_ALLOWED" for i in res.invalid)
    assert out["needs_review"] is True
    assert any(r.startswith("UNVERIFIED_FIELD_REMOVED:identifiers.contract_number") for r in out["review_reasons"])


def test_leaf_evidence_still_validates_and_alias_counts() -> None:
    # a real leaf citation keeps the critical value ...
    prof = {
        "title": "合同",
        "document_type": "合同",
        "basis": "CONTENT",
        "identifiers": {"contract_number": "100", "document_number": None},
        "evidence": [
            {"field": "identifiers.contract_number", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "合同金额 100 万", "locator": "p1"},
        ],
    }
    out, res = _validate(prof)
    assert out["identifiers"]["contract_number"] == "100"
    assert res.removed_fields == []
    # ... and the leaf alias ("contract_number") normalizes to the canonical path
    prof["evidence"] = [
        {"field": "contract_number", "source": "TEXT_SEGMENT", "source_ref": "s1", "quote": "合同金额 100 万", "locator": "p1"},
    ]
    out2, res2 = _validate(prof)
    assert out2["identifiers"]["contract_number"] == "100"
    assert res2.removed_fields == []
    assert res2.valid[0]["field"] == "identifiers.contract_number"


def test_covered_is_exact_field_only() -> None:
    assert _covered("identifiers.contract_number", "identifiers.contract_number") is True
    assert _covered("identifiers.contract_number", "identifiers") is False
    assert _covered("dates.issue_date", "dates") is False
    assert _covered("dates.issue_date", "dates.signed_date") is False
    assert _covered("entities.models", "entities") is False


# ---------------------------------------------------------------------------
# 2) relations freshness on review edits
# ---------------------------------------------------------------------------
def _relation_fixture(tmp_path: Path):
    """A task with one same_project relation (a split-check type), classified."""
    from tests.p2.test_classify_review import contract_profile
    from tests.p2.util import FakeP2Provider, seed_task, setup_confirmed_taxonomy

    task = seed_task(tmp_path)
    p1 = contract_profile()
    p2 = contract_profile(title="补充协议", document_type="补充合同", identifiers={"document_number": None, "contract_number": "HT-2026-002"})
    proj_ev = {"field": "entities.projects", "source": "TEXT_SEGMENT", "source_ref": "seg-1", "quote": "示例项目", "locator": "paragraph:1"}
    p1["evidence"].append(dict(proj_ev))
    p2["evidence"].append(dict(proj_ev))
    p1["entities"]["projects"] = ["医疗设备采购项目"]
    p2["entities"]["projects"] = ["医疗设备采购项目"]
    fid1 = task.add("合同/采购合同.docx", p1, content="contract body A")
    fid2 = task.add("合同/补充协议.docx", p2, content="contract body B")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    from backend.classification.classify import classify_task

    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    return task, fid1, fid2


def test_review_edit_invalidates_and_refreshes_split_related(tmp_path: Path) -> None:
    task, fid1, fid2 = _relation_fixture(tmp_path)
    assert task.store.list_file_relations(task.task_id), "classify must persist relations"
    val0 = service.validation_view(task.store, task.task_id)
    assert val0["counts"]["split_related"] == 0

    # move one of the related pair to a different category
    cats = task.store.confirmed_taxonomy(task.task_id)["taxonomy"]["categories"]
    dec = task.store.get_decision(task.store.confirmed_taxonomy(task.task_id)["id"], fid1)
    other = next(c["category_id"] for c in cats if c["category_id"] != dec["category_id"])
    rev = task.store.get_task(task.task_id)["revision"]
    review_file(task.store, task.cfg, task.task_id, fid1, expected_revision=rev, action="set_category", category_id=other)
    assert task.store.relations_dirty(task.task_id) is True

    # the very next read must reflect the edit (split_related now reported), not the classify snapshot
    val1 = service.validation_view(task.store, task.task_id)
    assert val1["counts"]["split_related"] == 1, val1["counts"]
    assert any(i["code"] == "RELATED_FILES_SPLIT" for i in val1["issues"])
    # recompute happened once and cleared the flag
    assert task.store.relations_dirty(task.task_id) is False
    assert len(task.store.list_file_relations(task.task_id)) >= 1


def test_reads_do_not_recompute_when_relations_are_current(tmp_path: Path) -> None:
    task, _, _ = _relation_fixture(tmp_path)
    # force a marker: patch refresh to fail if called
    import backend.classification.relations as relations_mod

    calls = []
    orig = relations_mod.refresh_task_relations

    def spy(store, task_id, *, persist=True):
        calls.append(task_id)
        return orig(store, task_id, persist=persist)

    relations_mod.refresh_task_relations = spy
    try:
        service.validation_view(task.store, task.task_id)
        service.relations_view(task.store, task.task_id)
        service.validation_view(task.store, task.task_id)
    finally:
        relations_mod.refresh_task_relations = orig
    assert calls == [], "reads must not recompute relations while they are current"
    assert task.store.relations_dirty(task.task_id) is False


def test_batch_confirm_invalidates_relations(tmp_path: Path) -> None:
    task, _, _ = _relation_fixture(tmp_path)
    from backend.classification.review import batch_confirm

    tax = task.store.confirmed_taxonomy(task.task_id)
    proposed = [d["file_id"] for d in task.store.list_decisions(task.task_id, tax["id"]) if d["review_state"] == "PROPOSED"]
    assert proposed, "fixture should have PROPOSED items"
    rev = task.store.get_task(task.task_id)["revision"]
    batch_confirm(task.store, task.cfg, task.task_id, proposed[:1], expected_revision=rev)
    assert task.store.relations_dirty(task.task_id) is True
    # next read recomputes once and clears
    service.validation_view(task.store, task.task_id)
    assert task.store.relations_dirty(task.task_id) is False


def test_taxonomy_edit_and_confirm_invalidate_relations(tmp_path: Path) -> None:
    task, _, _ = _relation_fixture(tmp_path)
    from backend.classification.classify import classify_task
    from backend.classification.taxonomy import confirm_taxonomy, edit_taxonomy
    from tests.p2.util import FakeP2Provider

    rev = task.store.get_task(task.task_id)["revision"]
    edited = edit_taxonomy(task.store, task.cfg, task.task_id, expected_revision=rev, rationale="P1 test edit")
    assert task.store.relations_dirty(task.task_id) is True
    rev2 = edited["revision"]
    confirm_taxonomy(task.store, task.cfg, task.task_id, expected_revision=rev2, version=edited["taxonomy"]["version"])
    assert task.store.relations_dirty(task.task_id) is True
    # the new taxonomy version has no decisions yet: relations stay pending until classify
    assert service.relations_view(task.store, task.task_id) == []
    assert task.store.relations_dirty(task.task_id) is True
    prov = FakeP2Provider()
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    assert task.store.relations_dirty(task.task_id) is False
    assert task.store.list_file_relations(task.task_id), "classify recomputes and persists relations for the new taxonomy"


# ---------------------------------------------------------------------------
# 3) migration 005 is additive
# ---------------------------------------------------------------------------
def test_migration_005_adds_relations_dirty_without_touching_data(tmp_path: Path) -> None:
    from backend.storage import Store
    from tests.p1.util import make_cfg

    cfg = make_cfg(tmp_path)
    store = Store(cfg.db_path)
    assert "005_relations_freshness" in store.applied_migrations
    cols = {r[1] for r in store.conn.execute("PRAGMA table_info(tasks)")}
    assert "relations_dirty" in cols
    task = store.create_task(source_root=str(tmp_path), goal="m", config_digest="x")
    assert store.relations_dirty(task["id"]) is False
    store.mark_relations_dirty(task["id"])
    assert store.relations_dirty(task["id"]) is True
    store.clear_relations_dirty(task["id"])
    assert store.relations_dirty(task["id"]) is False
    # reopening is idempotent: the migration is recorded once and not re-run
    store2 = Store(cfg.db_path)
    assert "005_relations_freshness" not in store2.applied_migrations  # already applied
    n = store2.conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version = '005_relations_freshness'").fetchone()[0]
    assert n == 1
    # existing rows survive the additive ALTER (no data rewritten)
    assert store2.get_task(task["id"])["id"] == task["id"]


# ---------------------------------------------------------------------------
# 4) API level: review edit -> /validation reflects the change immediately
# ---------------------------------------------------------------------------
def test_api_validation_reflects_review_edit(tmp_path: Path) -> None:
    from tests.p4.util import make_env, resolve_all_reviews, run_analysis, run_taxonomy_and_classify, seed_dataset

    env = make_env(tmp_path)
    src = seed_dataset(tmp_path)
    analysis = run_analysis(env, src)
    task_id = analysis["task_id"]
    run_taxonomy_and_classify(env, task_id)
    val0 = env.get(f"/api/v1/tasks/{task_id}/validation").json()["validation"]
    assert val0 is not None
    store = env.app.state.ctx.stores.get()
    assert store.relations_dirty(task_id) is False
    # one PATCH review edit must invalidate; the next validation read recomputes once and clears the flag
    detail = env.get(f"/api/v1/tasks/{task_id}").json()
    rows = env.get(f"/api/v1/tasks/{task_id}/files?page_size=500").json()["items"]
    proposed = [r["file_id"] for r in rows if (r.get("decision") or {}).get("review_state") == "PROPOSED"]
    assert proposed
    r = env.patch(f"/api/v1/tasks/{task_id}/reviews", {"revision": detail["revision"], "action": "batch_confirm", "file_ids": proposed[:1]})
    assert r.status_code == 200, r.text
    assert store.relations_dirty(task_id) is True
    val1 = env.get(f"/api/v1/tasks/{task_id}/validation").json()["validation"]
    assert val1 is not None and "counts" in val1
    assert store.relations_dirty(task_id) is False
    detail = resolve_all_reviews(env, task_id)
    assert detail["review_complete"] is True


# ---------------------------------------------------------------------------
# 4) API level: review edit -> /validation reflects the change immediately
# ---------------------------------------------------------------------------
def test_api_validation_reflects_review_edit(tmp_path: Path) -> None:
    from tests.p4.util import make_env, resolve_all_reviews, run_analysis, run_taxonomy_and_classify, seed_dataset

    env = make_env(tmp_path)
    src = seed_dataset(tmp_path)
    analysis = run_analysis(env, src)
    task_id = analysis["task_id"]
    run_taxonomy_and_classify(env, task_id)
    val0 = env.get(f"/api/v1/tasks/{task_id}/validation").json()["validation"]
    assert val0 is not None
    store = env.app.state.ctx.stores.get()
    assert store.relations_dirty(task_id) is False
    # one PATCH review edit must invalidate; the next validation read recomputes once and clears the flag
    detail = env.get(f"/api/v1/tasks/{task_id}").json()
    rows = env.get(f"/api/v1/tasks/{task_id}/files?page_size=500").json()["items"]
    proposed = [r["file_id"] for r in rows if (r.get("decision") or {}).get("review_state") == "PROPOSED"]
    assert proposed
    r = env.patch(f"/api/v1/tasks/{task_id}/reviews", {"revision": detail["revision"], "action": "batch_confirm", "file_ids": proposed[:1]})
    assert r.status_code == 200, r.text
    assert store.relations_dirty(task_id) is True
    val1 = env.get(f"/api/v1/tasks/{task_id}/validation").json()["validation"]
    assert val1 is not None and "counts" in val1
    assert store.relations_dirty(task_id) is False
    detail = resolve_all_reviews(env, task_id)
    assert detail["review_complete"] is True
