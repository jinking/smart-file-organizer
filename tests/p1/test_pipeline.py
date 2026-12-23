"""T-16 / T-18 / T-20 (analysis side) + SEC-01: pipeline, resume, cancel, CLI."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from backend.cli.main import main as cli_main
from backend.llm.provider import LLMResponseError
from backend.ocr_cloud import OCRCloudError
from backend.pipeline.analyze import TaskError, analyze_task, create_task, task_summary
from backend.storage import Store
from tests.p1.util import (
    FIXTURES,
    FakeOCR,
    FakeProvider,
    copy_fixture,
    default_profile,
    make_cfg,
    snapshot_tree,
    write_file,
)


def _build_tree(root: Path) -> Path:
    copy_fixture(root, "contract_zh.docx", "合同/设备采购合同.docx")
    copy_fixture(root, "notes_zh.txt", "笔记/会议纪要.txt")
    copy_fixture(root, "scanned_zh.pdf", "扫描件/扫描合同.pdf")
    copy_fixture(root, "archive.zip", "归档/资料.zip")
    copy_fixture(root, "sample.exe", "程序/sample.exe")
    copy_fixture(root, "code_sample.py", "代码/calc.py")
    copy_fixture(root, "notes_zh.txt", "重复/会议纪要副本.txt")
    real = (FIXTURES / "contract_zh.docx").read_bytes()
    write_file(root, "坏件/broken.docx", real[: len(real) // 2])
    write_file(root, "未知/blob.xyz", bytes([0x80, 0x81, 0xFF, 0xFE, 0x00, 0x90, 0x8D] * 40))
    os.symlink(root / "笔记" / "会议纪要.txt", root / "链接.txt")
    write_file(root, "Demo.app/Contents/info.txt", "bundle inner")
    return root


def _setup(tmp_path):
    src = _build_tree(tmp_path / "src")
    cfg = make_cfg(tmp_path)
    store = Store(cfg.db_path)
    return src, cfg, store


def _by_rel(store, task_id):
    return {f["relative_path"]: f for f in store.list_files(task_id)}


def test_full_pipeline_statuses_and_sec01_source_untouched(tmp_path):
    src, cfg, store = _setup(tmp_path)
    ocr = FakeOCR(["医疗设备采购合同 编号 HT-2026-001"])
    provider = FakeProvider()
    before = snapshot_tree(src)
    siblings_before = sorted(p.name for p in tmp_path.iterdir())

    task = create_task(store, cfg, src, goal="整理医疗设备采购资料", consent_remote=False)
    res = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=ocr, consent_remote=True)

    assert res.state == "REVIEW_READY"
    assert res.blocked_reason is None
    # SEC-01: source tree byte-identical, no target/output directory created
    assert snapshot_tree(src) == before
    siblings_after = sorted(p.name for p in tmp_path.iterdir())
    assert siblings_after == siblings_before  # no target/output directory created
    assert not any(p.name in ("organized", "output", "target") for p in tmp_path.iterdir())

    files = _by_rel(store, task["id"])
    assert files["合同/设备采购合同.docx"]["status"] == "PROFILED"
    assert files["笔记/会议纪要.txt"]["status"] == "PROFILED"
    assert files["重复/会议纪要副本.txt"]["status"] == "PROFILED"
    assert files["笔记/会议纪要.txt"]["id"] != files["重复/会议纪要副本.txt"]["id"]
    assert files["笔记/会议纪要.txt"]["sha256"] == files["重复/会议纪要副本.txt"]["sha256"]
    assert files["扫描件/扫描合同.pdf"]["status"] == "PROFILED"
    assert files["归档/资料.zip"]["status"] == "PROFILED"
    assert files["程序/sample.exe"]["status"] == "PROFILED"
    assert files["代码/calc.py"]["status"] == "PROFILED"
    assert files["未知/blob.xyz"]["status"] == "PROFILED"
    assert files["坏件/broken.docx"]["status"] == "ERROR"
    assert files["坏件/broken.docx"]["error"].startswith("EXTRACT_FAILED:")
    assert files["链接.txt"]["status"] == "EXCLUDED"
    assert files["链接.txt"]["skip_reason"] == "SYMLINK"
    assert files["Demo.app"]["status"] == "SKIPPED"
    assert files["Demo.app"]["skip_reason"] == "PACKAGE_DIRECTORY"

    # extraction routing
    scan_ex = store.get_extraction(files["扫描件/扫描合同.pdf"]["id"])
    assert scan_ex["extraction_method"] == "paddleocr" and scan_ex["extraction_status"] == "SUCCESS"
    assert ocr.calls == ["扫描合同.pdf"]
    zip_ex = store.get_extraction(files["归档/资料.zip"]["id"])
    assert zip_ex["extraction_method"] == "metadata" and zip_ex["extraction_status"] == "METADATA_ONLY"
    assert zip_ex["segments"] == []
    unk_ex = store.get_extraction(files["未知/blob.xyz"]["id"])
    assert unk_ex["extraction_status"] == "UNKNOWN"
    broken_ex = store.get_extraction(files["坏件/broken.docx"]["id"])
    assert broken_ex["extraction_status"] == "FAILED"

    # profiles: metadata-only/unknown still get explicit profiles with basis METADATA + needs_review
    zip_prof = store.get_profile(files["归档/资料.zip"]["id"])["profile"]
    assert zip_prof["basis"] == "METADATA" and zip_prof["needs_review"] is True
    contract_prof = store.get_profile(files["合同/设备采购合同.docx"]["id"])["profile"]
    assert contract_prof["identifiers"]["contract_number"] == "HT-2026-001"
    assert contract_prof["evidence"]
    assert store.get_profile(files["坏件/broken.docx"]["id"]) is None

    # counts are consistent
    c = res.counts
    assert c["files_total"] == len(files) == 11
    assert c["by_status"]["EXCLUDED"] == 1 and c["by_status"]["SKIPPED"] == 1
    assert c["by_status"]["ERROR"] == 1
    assert c["profiles"] == 8
    assert c["llm"]["real_calls"] == 8 and c["llm"]["cached_calls"] == 0
    assert len(provider.calls) == 8


def test_t18_no_consent_pauses_before_any_remote_call(tmp_path):
    src, cfg, store = _setup(tmp_path)
    ocr = FakeOCR()
    provider = FakeProvider()
    task = create_task(store, cfg, src, consent_remote=False)
    res = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=ocr)
    assert res.state == "PAUSED" and res.blocked_reason == "REMOTE_CONSENT_REQUIRED"
    assert provider.calls == [] and ocr.calls == []
    assert store.task_counts(task["id"])["profiles"] == 0
    files = _by_rel(store, task["id"])
    scan_ex = store.get_extraction(files["扫描件/扫描合同.pdf"]["id"])
    assert scan_ex["extraction_status"] == "METADATA_ONLY"
    assert "OCR_NOT_CONSENTED" in scan_ex["warnings"]
    # local extraction still done
    assert store.get_extraction(files["笔记/会议纪要.txt"]["id"])["extraction_status"] == "SUCCESS"

    # resume with consent: OCR retried for the scanned pdf, then all files profiled
    res2 = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=ocr, consent_remote=True)
    assert res2.state == "REVIEW_READY"
    assert ocr.calls == ["扫描合同.pdf"]
    scan_ex2 = store.get_extraction(files["扫描件/扫描合同.pdf"]["id"])
    assert scan_ex2["extraction_method"] == "paddleocr" and scan_ex2["extraction_status"] == "SUCCESS"
    assert len(provider.calls) == 8


def test_t18_missing_api_key_pauses_without_fake_profiles(tmp_path):
    src, cfg, store = _setup(tmp_path)
    provider = FakeProvider(available=False)
    task = create_task(store, cfg, src)
    res = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=FakeOCR(), consent_remote=True)
    assert res.state == "PAUSED" and res.blocked_reason == "LLM_API_KEY_MISSING"
    assert provider.calls == []
    c = res.counts
    assert c["profiles"] == 0 and c["by_extraction"].get("SUCCESS", 0) > 0
    assert store.task_summary if hasattr(store, "task_summary") else True


def test_t18_provider_errors_are_recorded_not_fabricated(tmp_path):
    src, cfg, store = _setup(tmp_path)

    def fail(payload, schema, n):
        raise LLMResponseError("rate limited", code="http_429", retryable=True)

    provider = FakeProvider(fail)
    task = create_task(store, cfg, src)
    res = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=FakeOCR(), consent_remote=True)
    assert res.state == "REVIEW_READY"
    c = res.counts
    assert c["profiles"] == 0
    assert c["by_status"]["ERROR"] == 9  # 8 extractable + broken.docx
    assert c["llm"]["failed_calls"] == 8 and c["llm"]["real_calls"] == 8
    files = _by_rel(store, task["id"])
    for rel in ("合同/设备采购合同.docx", "笔记/会议纪要.txt", "扫描件/扫描合同.pdf"):
        assert files[rel]["error"].startswith("MODEL_FAILED:http_429")
        assert store.get_profile(files[rel]["id"]) is None


def test_t18_ocr_failure_degrades_explicitly(tmp_path):
    src, cfg, store = _setup(tmp_path)
    ocr = FakeOCR(error=OCRCloudError("unavailable", code="OCR_CLOUD_TIMEOUT"))
    provider = FakeProvider()
    task = create_task(store, cfg, src)
    res = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=ocr, consent_remote=True)
    assert res.state == "REVIEW_READY"
    files = _by_rel(store, task["id"])
    ex = store.get_extraction(files["扫描件/扫描合同.pdf"]["id"])
    assert ex["extraction_status"] == "METADATA_ONLY"
    assert "OCR_FAILED:OCR_CLOUD_TIMEOUT" in ex["warnings"]
    assert ex["segments"] == []
    prof = store.get_profile(files["扫描件/扫描合同.pdf"]["id"])["profile"]
    assert prof["basis"] == "METADATA" and prof["needs_review"] is True


def test_t16_cancel_mid_run_and_resume_without_duplicate_calls(tmp_path):
    src, cfg, store = _setup(tmp_path)
    # "no calls after cancel" is only exact with a single worker; in-flight
    # parallel calls finish before the pool stops.
    cfg.llm.max_concurrency = 1
    holder = {}

    def responder(payload, schema, n):
        if n == 1:
            store.request_cancel(holder["task_id"])
        return default_profile(payload)

    provider = FakeProvider(responder)
    task = create_task(store, cfg, src)
    holder["task_id"] = task["id"]
    res1 = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=FakeOCR(), consent_remote=True)
    assert res1.state == "PAUSED" and res1.blocked_reason == "CANCELLED_BY_USER"
    assert len(provider.calls) == 1
    assert store.task_counts(task["id"])["profiles"] == 1

    res2 = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=FakeOCR(), consent_remote=True)
    assert res2.state == "REVIEW_READY"
    assert len(provider.calls) == 8  # 1 before cancel + 7 after resume, no repeats
    called_file_ids = [c["payload"]["file_id"] for c in provider.calls]
    assert len(called_file_ids) == len(set(called_file_ids))
    assert store.task_counts(task["id"])["profiles"] == 8


def test_t16_crash_mid_run_resumes_from_checkpoint(tmp_path):
    src, cfg, store = _setup(tmp_path)
    # Deterministic "crash on call #2" semantics require one worker; parallel
    # profiling is covered by test_parallel_profiling_profiles_every_file_once.
    cfg.llm.max_concurrency = 1

    def crash_on_second(payload, schema, n):
        if n == 2:
            raise KeyboardInterrupt("simulated process kill")
        return default_profile(payload)

    provider = FakeProvider(crash_on_second)
    task = create_task(store, cfg, src)
    with pytest.raises(KeyboardInterrupt):
        analyze_task(store, cfg, task["id"], provider=provider, ocr_client=FakeOCR(), consent_remote=True)
    assert store.get_task(task["id"])["state"] == "ANALYZING"
    assert store.task_counts(task["id"])["profiles"] == 1

    provider2 = FakeProvider()
    res = analyze_task(store, cfg, task["id"], provider=provider2, ocr_client=FakeOCR(), consent_remote=True)
    assert res.state == "REVIEW_READY"
    assert len(provider.calls) == 2  # 1 completed + 1 interrupted mid-call
    assert len(provider2.calls) == 7  # the already-profiled file is not called again
    all_ids = [c["payload"]["file_id"] for c in provider.calls + provider2.calls]
    assert len(set(all_ids)) == 8  # only the interrupted file was retried
    assert store.task_counts(task["id"])["profiles"] == 8
    # re-running a completed task is a no-op with no extra calls
    res3 = analyze_task(store, cfg, task["id"], provider=provider2, ocr_client=FakeOCR())
    assert res3.state == "REVIEW_READY" and len(provider2.calls) == 7


def test_parallel_profiling_profiles_every_file_once(tmp_path):
    src, cfg, store = _setup(tmp_path)
    cfg.llm.max_concurrency = 4
    cfg.extraction.max_workers = 4
    provider = FakeProvider()
    ocr = FakeOCR(["医疗设备采购合同 编号 HT-2026-001"])
    before = snapshot_tree(src)

    task = create_task(store, cfg, src, goal="整理医疗设备采购资料")
    res = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=ocr, consent_remote=True)

    assert res.state == "REVIEW_READY"
    assert res.counts["profiles"] == 8
    # each profiled file is sent exactly once even under concurrency
    ids = [c["payload"]["file_id"] for c in provider.calls if c["task"] == "document_profile"]
    assert len(ids) == 8 and len(set(ids)) == 8
    # per-thread SQLite connections: every profile is persisted and readable
    files = store.list_files(task["id"])
    profiled = [f for f in files if f["status"] == "PROFILED"]
    assert len(profiled) == 8
    for f in profiled:
        assert store.get_profile(f["id"]) is not None
    assert snapshot_tree(src) == before


def test_empty_source_directory(tmp_path):
    src = tmp_path / "empty"
    src.mkdir()
    cfg = make_cfg(tmp_path)
    store = Store(cfg.db_path)
    provider = FakeProvider()
    task = create_task(store, cfg, src)
    res = analyze_task(store, cfg, task["id"], provider=provider, ocr_client=FakeOCR(), consent_remote=True)
    assert res.state == "REVIEW_READY"
    assert res.counts["files_total"] == 0 and res.counts["profiles"] == 0
    assert provider.calls == []


def test_create_task_rejects_bad_roots(tmp_path):
    cfg = make_cfg(tmp_path)
    store = Store(cfg.db_path)
    with pytest.raises(TaskError) as e1:
        create_task(store, cfg, tmp_path / "missing")
    assert e1.value.code == "SOURCE_NOT_FOUND"

    f = write_file(tmp_path, "file.txt", "x")
    with pytest.raises(TaskError) as e2:
        create_task(store, cfg, f)
    assert e2.value.code == "SOURCE_NOT_DIRECTORY"

    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    with pytest.raises(TaskError) as e3:
        create_task(store, cfg, cfg.data_dir)
    assert e3.value.code == "SOURCE_IN_APP_DATA"

    src = tmp_path / "outer"
    src.mkdir()
    cfg.data_dir = src / "private"
    with pytest.raises(TaskError) as e4:
        create_task(store, cfg, src)
    assert e4.value.code == "APP_DATA_INSIDE_SOURCE"

    real_src = tmp_path / "real_src"
    real_src.mkdir()
    link = tmp_path / "link_src"
    os.symlink(real_src, link)
    cfg.data_dir = tmp_path / "appdata2"
    with pytest.raises(TaskError) as e5:
        create_task(store, cfg, link)
    assert e5.value.code == "SOURCE_IS_SYMLINK"


def test_cli_local_only_flow_never_calls_network(tmp_path, monkeypatch, capsys):
    src = _build_tree(tmp_path / "src")
    data_dir = tmp_path / "cli_data"
    monkeypatch.setenv("ORGANIZER_DATA_DIR", str(data_dir))
    monkeypatch.delenv("MINIMAX_API_KEY", raising=False)
    before = snapshot_tree(src)

    rc = cli_main(["analyze", "--source", str(src), "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == "PAUSED" and out["blocked_reason"] == "REMOTE_CONSENT_REQUIRED"
    assert out["counts"]["profiles"] == 0
    tid = out["task_id"]
    assert snapshot_tree(src) == before  # SEC-01: CLI analysis only touched app data dir

    assert cli_main(["status", "--task", tid, "--json"]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["state"] == "PAUSED" and summary["blocked_reason"] == "REMOTE_CONSENT_REQUIRED"

    assert cli_main(["files", "--task", tid, "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    by_rel = {r["relative_path"]: r for r in rows}
    assert by_rel["合同/设备采购合同.docx"]["extraction_status"] == "SUCCESS"
    assert by_rel["扫描件/扫描合同.pdf"]["extraction_status"] == "METADATA_ONLY"
    assert by_rel["坏件/broken.docx"]["status"] == "ERROR"
    assert by_rel["链接.txt"]["status"] == "EXCLUDED"

    fid = by_rel["合同/设备采购合同.docx"]["id"]
    assert cli_main(["profile", "--task", tid, "--file-id", fid, "--json"]) == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["profile"] is None
    assert detail["extraction"]["extraction_status"] == "SUCCESS"

    assert cli_main(["cancel", "--task", tid]) == 0
    capsys.readouterr()
    store = Store(data_dir / "organizer.sqlite")
    assert store.cancel_requested(tid) is True
    store.close()

    assert cli_main(["prompts"]) == 0
    assert "P01_profile@" in capsys.readouterr().out
    assert snapshot_tree(src) == before
