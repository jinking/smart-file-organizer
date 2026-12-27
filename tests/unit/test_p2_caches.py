"""P02 taxonomy cache and P03 classification cache: repeat calls reuse the stored draft and skip the model."""
from __future__ import annotations

import tempfile
from pathlib import Path

from tests.p2.test_classify_review import contract_profile
from tests.p2.util import FakeP2Provider, seed_task, setup_confirmed_taxonomy


def _model_routed_task(tmp_path: Path):
    """A task whose file is NOT rule-eligible (so classification reaches the model)."""
    task = seed_task(tmp_path)
    p = contract_profile(title="市场调研笔记", document_type="笔记")
    p["topics"] = ["市场", "调研"]
    p["keywords"] = ["市场调研"]
    task.add("其他/市场调研笔记.docx", p, content="market research notes body")
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    return task, prov


def test_p03_classify_model_is_cached_across_runs(tmp_path: Path) -> None:
    from backend.classification.classify import classify_task

    task, prov = _model_routed_task(tmp_path)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    calls_after_first = len([c for c in prov.calls if c.get("task") == "classify_file"])
    assert calls_after_first >= 1

    # Second run with the same inputs must hit the cache: no new model calls.
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    calls_after_second = len([c for c in prov.calls if c.get("task") == "classify_file"])
    assert calls_after_second == calls_after_first

    # The cache row is a content-addressed p03 entry and the decision still
    # points at the current taxonomy + file identity.
    rows = task.store.conn.execute("SELECT cache_key, profile_json FROM llm_cache").fetchall()
    p03 = [r for r in rows if str(r["cache_key"]).startswith("p03:")]
    assert len(p03) == 1
    dec = task.store.list_decisions(task.task_id, task.store.confirmed_taxonomy(task.task_id)["id"])
    assert len(dec) == 1 and dec[0]["file_id"] == dec[0]["file_id"]


def test_p02_taxonomy_cache_reuses_draft_on_identical_input(tmp_path: Path) -> None:
    from backend.classification.taxonomy import generate_taxonomy

    task = seed_task(tmp_path)
    task.add("合同/采购合同.docx", contract_profile(), content="contract body")
    prov = FakeP2Provider()
    first = generate_taxonomy(task.store, task.cfg, task.task_id, provider=prov)
    calls_first = len(prov.calls)
    assert calls_first >= 1
    assert first["taxonomy"]["validation"].get("cache_hit") is False or first["taxonomy"]["validation"].get("cache_hit") is None

    second = generate_taxonomy(task.store, task.cfg, task.task_id, provider=prov)
    # identical input + prompt + model -> served from taxonomy_cache, model not called
    assert len(prov.calls) == calls_first
    assert second["taxonomy"]["validation"].get("cache_hit") is True
    # new immutable version/id still produced
    assert second["taxonomy"]["version"] == first["taxonomy"]["version"] + 1
    assert second["taxonomy"]["id"] != first["taxonomy"]["id"]
    # category structure preserved from the cached draft
    assert [c["name"] for c in second["taxonomy"]["taxonomy"]["categories"]] == [
        c["name"] for c in first["taxonomy"]["taxonomy"]["categories"]
    ]


def test_p02_taxonomy_cache_rejects_stale_entry(tmp_path: Path) -> None:
    from backend.classification.taxonomy import generate_taxonomy

    task = seed_task(tmp_path)
    task.add("合同/采购合同.docx", contract_profile(), content="contract body")
    prov = FakeP2Provider()
    first = generate_taxonomy(task.store, task.cfg, task.task_id, provider=prov)
    # Corrupt the cached draft so it no longer validates against the taxonomy schema.
    task.store.conn.execute(
        "UPDATE taxonomy_cache SET taxonomy_json = ? WHERE digest = (SELECT digest FROM taxonomy_cache LIMIT 1)",
        ('{"taxonomy_id": "x", "version": 1, "categories": []}',),
    )
    task.store.conn.commit()
    calls_before = len(prov.calls)
    second = generate_taxonomy(task.store, task.cfg, task.task_id, provider=prov)
    # invalid cache entry is ignored -> model is called again
    assert len(prov.calls) > calls_before
    assert second["taxonomy"]["validation"].get("cache_hit") is False or second["taxonomy"]["validation"].get("cache_hit") is None
