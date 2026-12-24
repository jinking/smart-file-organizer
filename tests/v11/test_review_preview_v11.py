"""V1.1 review actions, evidence summary, relations/validation API and plan preview filters."""
from __future__ import annotations

from backend.api import service
from backend.classification.review import review_file
from tests.p2.util import FakeP2Provider, seed_task, setup_confirmed_taxonomy
from tests.p2.test_classify_review import contract_profile, metadata_profile
from backend.classification.classify import classify_task, decisions_with_files
from tests.p4.util import build_plan, full_flow_to_plan, make_env, resolve_all_reviews, run_analysis, run_taxonomy_and_classify, seed_dataset
from tests.p1.util import snapshot_tree


def _enrich_legacy_fixture(task, fid: str, *, original_name: str) -> None:
    """Apply the V1.1 production semantic enrichment to a P2-era profile fixture.

    P2 fixtures populate fields without per-field evidence; the V1.1 profiler
    guarantees every populated key field has a traceable evidence entry.
    """
    from backend.domain.models import DocumentProfile
    from backend.profiling.semantics import enrich_profile_semantics

    prof_row = task.store.get_profile(fid)
    prof = prof_row["profile"]
    parts = [prof.get("summary") or ""]
    for key in ("title", "document_type", "domain", "version"):
        if isinstance(prof.get(key), str):
            parts.append(prof[key])
    for group in ("dates", "identifiers"):
        for val in (prof.get(group) or {}).values():
            if isinstance(val, str):
                parts.append(val)
    for vals in (prof.get("entities") or {}).values():
        if isinstance(vals, list):
            parts.extend(v for v in vals if isinstance(v, str))
    segments = [{"segment_id": "seg-1", "source": "TEXT_SEGMENT", "text": "；".join(parts)}]
    enrich_profile_semantics(
        prof,
        file_rec=task.store.get_file(fid),
        extraction=task.store.get_extraction(fid),
        segments=segments,
        metadata={"original_name": original_name, "detected_type": "docx"},
    )
    task.store.save_profile(
        DocumentProfile(
            file_id=fid,
            data=prof,
            model=prof_row["model"],
            prompt_version=prof_row["prompt_version"],
        )
    )


def _setup_task(tmp_path):
    task = seed_task(tmp_path)
    fid = task.add("合同/设备采购合同.docx", contract_profile(file_format="docx", business_category="合同管理", content_parsed=True))
    _enrich_legacy_fixture(task, fid, original_name="设备采购合同.docx")
    task.add("未知/blob.xyz", metadata_profile(file_format="unknown", content_parsed=False))
    prov = FakeP2Provider()
    setup_confirmed_taxonomy(task, provider=prov)
    classify_task(task.store, task.cfg, task.task_id, provider=prov)
    return task, prov


def test_keep_original_and_use_suggestion_review_actions(tmp_path) -> None:
    task, _ = _setup_task(tmp_path)
    rows = {r["relative_path"]: r for r in decisions_with_files(task.store, task.task_id)}
    fid = rows["合同/设备采购合同.docx"]["file_id"]
    rev = task.store.get_task(task.task_id)["revision"]
    out = review_file(task.store, task.cfg, task.task_id, fid, expected_revision=rev, action="keep_original", actor="tester")
    d = out["decision"]
    sf = d["server_fields"]
    assert d["review_state"] == "USER_CONFIRMED"
    assert sf["name_override"] == "设备采购合同.docx"
    assert sf["name_decision"]["choice"] == "keep_original"
    assert sf["field_confirmations"]["document_name"]["source"] == "USER_CONFIRMATION"
    assert sf["field_confirmations"]["business_category"]["file_id"] == fid
    assert sf["field_confirmations"]["document_name"]["value"] == "设备采购合同.docx"

    rev = out["revision"]
    out2 = review_file(task.store, task.cfg, task.task_id, fid, expected_revision=rev, action="use_suggestion", actor="tester")
    sf2 = out2["decision"]["server_fields"]
    assert "name_override" not in sf2
    assert sf2["name_decision"]["choice"] == "use_suggestion"
    assert "document_name" not in sf2["field_confirmations"]

    # manual name takes priority and is recorded as USER_CONFIRMATION
    rev = out2["revision"]
    out3 = review_file(task.store, task.cfg, task.task_id, fid, expected_revision=rev, action="confirm", name="最终签署版", actor="tester")
    sf3 = out3["decision"]["server_fields"]
    assert sf3["name_override"] == "最终签署版"
    assert sf3["name_decision"]["choice"] == "manual"
    assert sf3["field_confirmations"]["document_name"]["value"] == "最终签署版"
    reviews = task.store.list_reviews(task.task_id)
    assert {r["action"] for r in reviews} >= {"KEEP_ORIGINAL", "USE_SUGGESTION", "CONFIRM"}
    assert all(r["actor"] == "tester" for r in reviews if r["action"] in {"KEEP_ORIGINAL", "USE_SUGGESTION"})


def test_task_rows_evidence_summary_and_metadata_only_kept_original(tmp_path) -> None:
    task, _ = _setup_task(tmp_path)
    rows = {r["relative_path"]: r for r in service.task_file_rows(task.store, task.cfg, task.task_id)}
    c = rows["合同/设备采购合同.docx"]
    assert c["profile"]["file_format"] == "docx"
    assert c["profile"]["document_type"] == "医疗设备采购合同"
    assert c["profile"]["business_category"] == "合同管理"
    assert c["profile"]["content_parsed"] is True
    name = c["name"]
    for key in ("kept_original", "strategy", "reason_codes", "reason_text", "field_evidence", "evidence_sources", "quality", "original_quality", "dedup_removed", "key_tokens", "evidence_sufficient"):
        assert key in name, key
    assert name["quality"]["legal"] and name["quality"]["extension_preserved"]
    assert name["quality"]["semantic_duplicate_count"] == 0
    ev = service.evidence_summary(task.store.get_profile(c["file_id"]), {"server_fields": {}})
    # fixture was run through the real V1.1 semantic enrichment -> every key field has evidence
    assert ev["status"] == "sufficient"
    assert ev["fields"], ev
    assert all(f["sources"] for f in ev["fields"])
    assert ev["missing_fields"] == []
    assert all(f["file_id"] for f in ev["fields"] for f in f["sources"])
    # metadata-only file has basis METADATA and evidence status metadata_only
    m = rows["未知/blob.xyz"]
    assert m["profile"]["basis"] == "METADATA"
    assert m["name"]["kept_original"] is True
    mev = service.evidence_summary(task.store.get_profile(m["file_id"]), {"server_fields": {}})
    assert mev["status"] == "metadata_only"
    assert mev["content_parsed"] is False


def test_api_relations_validation_and_plan_preview_fields(tmp_path) -> None:
    env = make_env(tmp_path)
    src = seed_dataset(tmp_path)
    before = snapshot_tree(src)
    analysis = run_analysis(env, src)
    task_id = analysis["task_id"]
    run_taxonomy_and_classify(env, task_id)

    rows = env.get(f"/api/v1/tasks/{task_id}/files?page_size=500").json()["items"]
    assert rows
    # every row carries V1.1 naming metadata and explicit operation-relevant fields
    for r in rows:
        assert "profile" in r
        if r.get("name"):
            assert "kept_original" in r["name"] and "quality" in r["name"] and "reason_text" in r["name"]

    rels = env.get(f"/api/v1/tasks/{task_id}/relations").json()
    assert rels["task_id"] == task_id and "relations" in rels
    for rel in rels["relations"]:
        assert rel["relation_type"] in ("same_project", "same_organization", "companion_material", "version_relation", "exact_duplicate", "similar_content")
        assert rel["evidence"] and rel["files"]
    val = env.get(f"/api/v1/tasks/{task_id}/validation").json()["validation"]
    assert val is not None
    assert val["single_primary_location"] is True
    assert "issues" in val and "counts" in val

    fd = env.get(f"/api/v1/tasks/{task_id}/files/{rows[0]['file_id']}").json()
    assert "file_identity" in fd and "evidence_summary" in fd
    assert fd["relations"] is not None
    assert "all_correspond" in fd["file_identity"]

    # keep_original via API then check plan preview exposes full mapping and filters
    detail = env.get(f"/api/v1/tasks/{task_id}").json()
    assert "pending_review_count" in detail and "execution_blockers" in detail
    assert "relations_summary" in detail and "global_validation" in detail
    target_row = next(r for r in rows if (r.get("profile") or {}).get("document_type"))
    r = env.patch(
        f"/api/v1/tasks/{task_id}/reviews",
        {"revision": detail["revision"], "action": "keep_original", "file_ids": [target_row["file_id"]]},
    )
    assert r.status_code == 200, r.text
    assert r.json()["updated"][0]["review_state"] == "USER_CONFIRMED"

    detail = resolve_all_reviews(env, task_id)
    assert detail["review_complete"] is True
    plan = build_plan(env, task_id)
    view = plan["view"]
    assert view["can_confirm"] is True
    assert "filter_counts" in view
    assert view["filter_counts"].keys() >= {"all", "category_changed", "renamed", "kept_original", "conflict", "skipped", "insufficient_evidence"}
    for e in view["entries"]:
        assert e["operation"] in ("COPY", "SKIP")
        if e["operation"] == "COPY":
            assert e["target_rel"] and e["original_name"] and e["suggested_name"]
            assert e["name_status"] in ("kept_original", "renamed", "manual", "user_override")
            assert "kept_original" in e and "renamed" in e and "name_reason" in e
            assert "evidence_status" in e and "category_changed" in e
            assert not e["target_rel"].split("/")[-1].count("_合同_合同")
    assert snapshot_tree(src) == before
    # nothing is written before the fixed visual confirmation
    assert not __import__("os").path.exists(view["target_root"])
    # relations endpoint filter by file id
    fid = rows[0]["file_id"]
    rel_f = env.get(f"/api/v1/tasks/{task_id}/relations?file_id={fid}").json()
    assert all(fid in (x["file_a"], x["file_b"]) for x in rel_f["relations"])


def test_file_detail_identity_correspondence(tmp_path) -> None:
    from backend.api.service import file_detail
    from backend.domain.models import DocumentProfile, ExtractionResult, FileRecord
    from tests.p1.util import make_cfg
    from tests.p2.util import make_profile
    from backend.storage import Store

    cfg = make_cfg(tmp_path)
    store = Store(cfg.db_path)
    task = store.create_task(source_root=str(tmp_path), goal="", config_digest="x")
    # extraction metadata name differs from the file record -> identity mismatch is reported honestly
    store.insert_files([FileRecord(id="f1", task_id=task["id"], original_name="d0002.doc", relative_path="raw/d0002.doc", detected_type="doc", size=10, sha256="b" * 64)])
    store.save_extraction(ExtractionResult(file_id="f1", detected_type="doc", extraction_method="metadata", extraction_status="METADATA_ONLY", warnings=["LEGACY_OFFICE_NO_CONVERTER"], metadata={"original_name": "13_招标文件正文.doc", "detected_type": "doc"}, input_digest="b" * 64))
    prof = make_profile("f1", basis="METADATA", needs_review=True)
    prof["file_format"] = "doc"
    prof["content_parsed"] = False
    prof["source_file"] = {"file_id": "f1", "original_name": "d0002.doc", "relative_path": "raw/d0002.doc", "display_name": "d0002.doc"}
    prof["evidence"] = [{"field": "title", "source": "FILENAME_INFERENCE", "source_ref": "original_name", "quote": "d0002.doc", "locator": "original_name", "file_id": "f1"}]
    store.save_profile(DocumentProfile(file_id="f1", data=prof, model="m", prompt_version="p"))

    class Ctx:
        def __init__(self):
            self.store = store
            self.cfg = cfg

    out = file_detail(Ctx(), task["id"], "f1")
    ident = out["file_identity"]
    assert ident["file_id"] == "f1"
    assert ident["original_name"] == "d0002.doc" and ident["display_name"] == "d0002.doc"
    assert ident["extraction_metadata_name"] == "13_招标文件正文.doc"
    assert ident["evidence_file_ids"] == ["f1"]
    assert ident["all_correspond"] is False
    assert out["extraction"]["content_parsed"] is False
    assert out["extraction"]["metadata_original_name"] == "13_招标文件正文.doc"
