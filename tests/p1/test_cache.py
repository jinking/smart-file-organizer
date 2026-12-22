"""T-08: cache hits/misses across tasks, paths and config changes."""
from __future__ import annotations

from backend.pipeline.analyze import analyze_task, create_task
from backend.storage import Store
from tests.p1.util import FakeProvider, copy_fixture, make_cfg


def _setup(tmp_path, name="src"):
    src = tmp_path / name
    copy_fixture(src, "notes_zh.txt", "notes_zh.txt")
    copy_fixture(src, "contract_zh.docx", "contract_zh.docx")
    cfg = make_cfg(tmp_path / ("cfg_" + name))
    store = Store(cfg.db_path)
    return src, cfg, store


def _run(store, cfg, src, provider, consent=True):
    task = create_task(store, cfg, src, consent_remote=False)
    res = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=None, consent_remote=consent)
    return task, res


def test_t08_same_source_second_task_hits_cache(tmp_path):
    src, cfg, store = _setup(tmp_path)
    provider = FakeProvider()
    task_a, res_a = _run(store, cfg, src, provider)
    assert res_a.state == "REVIEW_READY"
    calls_after_a = len(provider.calls)
    assert calls_after_a == 2

    task_b, res_b = _run(store, cfg, src, provider)
    assert res_b.state == "REVIEW_READY"
    assert len(provider.calls) == calls_after_a  # no new real calls
    stats_b = store.llm_call_stats(task_b["id"])
    assert stats_b["real_calls"] == 0 and stats_b["cached_calls"] == 2

    # each task keeps its own file ids and profile rows, sharing cache keys only
    files_a = {f["relative_path"]: f for f in store.list_files(task_a["id"])}
    files_b = {f["relative_path"]: f for f in store.list_files(task_b["id"])}
    for rel in files_a:
        pa = store.get_profile(files_a[rel]["id"])
        pb = store.get_profile(files_b[rel]["id"])
        assert pa and pb
        assert pa["file_id"] != pb["file_id"]
        assert pa["cache_key"] == pb["cache_key"]
        assert pb["request_meta"]["cache_hit"] is True
        assert pa["profile"]["file_id"] == files_a[rel]["id"]
        assert pb["profile"]["file_id"] == files_b[rel]["id"]


def test_t08_same_content_different_path_is_cache_miss(tmp_path):
    src1, cfg1, store1 = _setup(tmp_path, "src1")
    provider1 = FakeProvider()
    task1, _ = _run(store1, cfg1, src1, provider1)
    note1 = next(f for f in store1.list_files(task1["id"]) if f["original_name"] == "notes_zh.txt")
    key1 = store1.get_profile(note1["id"])["cache_key"]

    # identical bytes and preserved mtime, but different relative path
    src2 = tmp_path / "src2"
    copy_fixture(src2, "notes_zh.txt", "sub/dir/notes_zh.txt")
    cfg2 = make_cfg(tmp_path / "cfg_src2")
    store2 = Store(cfg2.db_path)
    provider2 = FakeProvider()
    task2, _ = _run(store2, cfg2, src2, provider2)
    assert len(provider2.calls) == 1  # cache miss -> real call
    note2 = store2.list_files(task2["id"])[0]
    p2 = store2.get_profile(note2["id"])
    assert p2["cache_key"] != key1
    assert p2["request_meta"]["cache_hit"] is False
    assert store2.llm_call_stats(task2["id"])["real_calls"] == 1


def test_t08_model_config_change_invalidates_cache(tmp_path):
    src, cfg, store = _setup(tmp_path)
    provider = FakeProvider()
    _run(store, cfg, src, provider)
    calls_before = len(provider.calls)

    cfg_other = make_cfg(tmp_path / "cfg_other", llm={"model": "other-model"})
    store_other = Store(cfg_other.db_path)
    task, res = _run(store_other, cfg_other, src, provider)
    assert res.state == "REVIEW_READY"
    assert len(provider.calls) == calls_before + 2
    assert store_other.llm_call_stats(task["id"])["real_calls"] == 2


def test_t08_prompt_version_change_invalidates_cache(tmp_path):
    from backend.profiling.profiler import compute_cache_key
    from backend.profiling.sampler import build_payload

    src, cfg, store = _setup(tmp_path, "srcx")
    file_rec = {
        "id": "f1", "original_name": "notes_zh.txt", "relative_path": "notes_zh.txt",
        "detected_type": "txt", "detected_mime": "text/plain", "size": 1, "mtime_ns": 1, "sha256": "a" * 64,
    }
    ex = {
        "extraction_status": "SUCCESS", "extraction_method": "text", "extractor_version": "text@1.0.0",
        "segments": [{"segment_id": "s1", "text": "会议纪要", "locator": "lines 1-1", "source_method": "text"}],
    }
    bundle = build_payload(file_rec, ex, budget_tokens=2500)
    kw = dict(file_rec=file_rec, extraction=ex, bundle=bundle, cfg=cfg, schema_ver="v1")
    k1 = compute_cache_key(prompt_version="P01_profile@111", **kw)
    k2 = compute_cache_key(prompt_version="P01_profile@222", **kw)
    assert k1 != k2
