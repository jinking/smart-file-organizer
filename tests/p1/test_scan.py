"""T-01 / T-02: recursive scan, exclusions, hashing, duplicates."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from backend.scanner.scanner import hash_file, scan_source
from tests.p1.util import copy_fixture, write_file


def _by_path(outcome):
    return {r.relative_path: r for r in outcome.records}


def test_t01_nested_chinese_and_space_names(tmp_path):
    src = tmp_path / "src"
    copy_fixture(src, "contract_zh.docx", "合同/2026 采购/设备采购合同.docx")
    copy_fixture(src, "notes_zh.txt", "会议 笔记/纪要 2026-12.txt")
    copy_fixture(src, "normal_zh.pdf", "deep/a/b/c/设备 说明.pdf")

    outcome = scan_source(src, "task-1")
    recs = _by_path(outcome)
    assert set(recs) == {
        "合同/2026 采购/设备采购合同.docx",
        "会议 笔记/纪要 2026-12.txt",
        "deep/a/b/c/设备 说明.pdf",
    }
    # deterministic order (sorted by relative path)
    assert [r.relative_path for r in outcome.records] == sorted(recs)
    for rel, rec in recs.items():
        assert rec.status == "DISCOVERED"
        assert rec.original_name == rel.rsplit("/", 1)[-1]
        assert rec.sha256 == hashlib.sha256((src / rel).read_bytes()).hexdigest()
        assert rec.size == (src / rel).stat().st_size
        assert rec.detected_type


def test_t02_duplicate_content_two_records_same_sha(tmp_path):
    src = tmp_path / "src"
    copy_fixture(src, "notes_zh.txt", "a/notes.txt")
    copy_fixture(src, "notes_zh.txt", "b/copy of notes.txt")
    outcome = scan_source(src, "task-2")
    recs = outcome.records
    assert len(recs) == 2
    assert recs[0].id != recs[1].id
    assert recs[0].sha256 == recs[1].sha256
    assert all(r.status == "DISCOVERED" for r in recs)


def test_symlinks_not_followed(tmp_path):
    src = tmp_path / "src"
    outside = tmp_path / "outside"
    write_file(outside, "secret.txt", "outside secret")
    write_file(src, "real.txt", "inside")
    os.symlink(src / "real.txt", src / "link.txt")
    os.symlink(outside, src / "link_dir")

    outcome = scan_source(src, "t")
    recs = _by_path(outcome)
    assert recs["link.txt"].status == "EXCLUDED"
    assert recs["link.txt"].skip_reason == "SYMLINK"
    assert recs["link_dir"].status == "EXCLUDED"
    assert recs["link_dir"].skip_reason == "SYMLINK"
    assert "link_dir/secret.txt" not in recs
    assert recs["real.txt"].status == "DISCOVERED"


def test_package_directory_recorded_not_recursed(tmp_path):
    src = tmp_path / "src"
    write_file(src, "Demo.app/Contents/info.txt", "bundle inner")
    write_file(src, "ok.txt", "ok")
    outcome = scan_source(src, "t")
    recs = _by_path(outcome)
    assert "Demo.app" in recs
    assert recs["Demo.app"].kind == "package_dir"
    assert recs["Demo.app"].status == "SKIPPED"
    assert recs["Demo.app"].skip_reason == "PACKAGE_DIRECTORY"
    assert not any(k.startswith("Demo.app/") for k in recs)


def test_app_private_data_and_non_regular_excluded(tmp_path):
    src = tmp_path / "src"
    private = src / "appdata"
    write_file(private, "db.sqlite", b"x")
    write_file(src, "ok.txt", "ok")
    os.mkfifo(src / "pipe")

    outcome = scan_source(src, "t", exclude_dirs=[private])
    recs = _by_path(outcome)
    assert recs["appdata"].status == "EXCLUDED"
    assert recs["appdata"].skip_reason == "APP_PRIVATE_DATA"
    assert not any(k.startswith("appdata/") for k in recs)
    assert recs["pipe"].status == "EXCLUDED"
    assert recs["pipe"].skip_reason == "NON_REGULAR"


def test_unreadable_file_recorded_as_error(tmp_path):
    src = tmp_path / "src"
    p = write_file(src, "locked.txt", "cannot read me")
    p.chmod(0o000)
    try:
        outcome = scan_source(src, "t")
        rec = _by_path(outcome)["locked.txt"]
        assert rec.status == "ERROR"
        assert rec.error and rec.error.startswith("READ_ERROR")
        assert rec.sha256 is None
    finally:
        p.chmod(0o644)


def test_hash_file_matches_and_reports_missing(tmp_path):
    p = write_file(tmp_path, "x.bin", b"abc" * 1000)
    sha, size, mtime, err = hash_file(p)
    assert err is None and sha == hashlib.sha256(b"abc" * 1000).hexdigest()
    assert size == 3000 and mtime > 0
    sha2, _, _, err2 = hash_file(tmp_path / "missing.bin")
    assert sha2 is None and err2 and err2.startswith("STAT_ERROR")


def test_scan_excludes_dir_names_without_recursing(tmp_path):
    """Configurable directory-name exclusion: matched dir is EXCLUDED and its children are never scanned."""
    src = tmp_path / "src"
    write_file(src, "keep.txt", "keep me")
    write_file(src / "backup_dump", "noise.jsonl", "{}")
    write_file(src / "backup_dump", "secret.txt", "do not scan")
    write_file(src / "nested" / "backup_dump", "deeper.txt", "also skipped")

    outcome = scan_source(src, "t", exclude_dir_names=["backup_dump"])
    recs = _by_path(outcome)
    assert recs["backup_dump"].status == "EXCLUDED"
    assert recs["backup_dump"].skip_reason == "USER_EXCLUDED_DIR"
    assert recs["nested/backup_dump"].status == "EXCLUDED"
    assert "backup_dump/noise.jsonl" not in recs
    assert "backup_dump/secret.txt" not in recs
    assert "nested/backup_dump/deeper.txt" not in recs
    assert recs["keep.txt"].status == "DISCOVERED"
    # case-insensitive name match
    src2 = tmp_path / "src2"
    write_file(src2 / "OpenClaw_Backup", "x.json", "{}")
    outcome2 = scan_source(src2, "t2", exclude_dir_names=["openclaw_backup"])
    assert _by_path(outcome2)["OpenClaw_Backup"].status == "EXCLUDED"


def test_scan_excludes_dir_names_without_recursing(tmp_path):
    """Configurable directory-name exclusion: matched dir is EXCLUDED and its children are never scanned."""
    src = tmp_path / "src"
    write_file(src, "keep.txt", "keep me")
    write_file(src / "backup_dump", "noise.jsonl", "{}")
    write_file(src / "backup_dump", "secret.txt", "do not scan")
    write_file(src / "nested" / "backup_dump", "deeper.txt", "also skipped")

    outcome = scan_source(src, "t", exclude_dir_names=["backup_dump"])
    recs = _by_path(outcome)
    assert recs["backup_dump"].status == "EXCLUDED"
    assert recs["backup_dump"].skip_reason == "USER_EXCLUDED_DIR"
    assert recs["nested/backup_dump"].status == "EXCLUDED"
    assert "backup_dump/noise.jsonl" not in recs
    assert "backup_dump/secret.txt" not in recs
    assert "nested/backup_dump/deeper.txt" not in recs
    assert recs["keep.txt"].status == "DISCOVERED"
    # case-insensitive name match
    src2 = tmp_path / "src2"
    write_file(src2 / "OpenClaw_Backup", "x.json", "{}")
    outcome2 = scan_source(src2, "t2", exclude_dir_names=["openclaw_backup"])
    assert _by_path(outcome2)["OpenClaw_Backup"].status == "EXCLUDED"


def test_system_files_are_skipped_not_discovered(tmp_path):
    """OS/tool metadata files (.DS_Store, .localized, Thumbs.db, hidden dotfiles)
    are marked SKIPPED/SYSTEM_FILE and never enter extraction/profiling."""
    src = tmp_path / "src"
    write_file(src, "keep.txt", "keep me")
    write_file(src, ".DS_Store", "\x00\x01drop")
    write_file(src, ".localized", "")
    write_file(src, "Thumbs.db", "thumbs")
    write_file(src, "desktop.ini", "[.ShellClassInfo]")
    write_file(src, ".hidden-config", "secret")

    outcome = scan_source(src, "t")
    recs = _by_path(outcome)
    for name in (".DS_Store", ".localized", "Thumbs.db", "desktop.ini", ".hidden-config"):
        assert recs[name].status == "SKIPPED", name
        assert recs[name].skip_reason == "SYSTEM_FILE", name
    assert recs["keep.txt"].status == "DISCOVERED"
    # system files are not hashed / type-detected (cheap skip before I/O work)
    assert recs[".DS_Store"].detected_type is None


def test_system_files_are_skipped_not_discovered(tmp_path):
    """OS/tool metadata files (.DS_Store, .localized, Thumbs.db, hidden dotfiles)
    are marked SKIPPED/SYSTEM_FILE and never enter extraction/profiling."""
    src = tmp_path / "src"
    write_file(src, "keep.txt", "keep me")
    write_file(src, ".DS_Store", "\x00\x01drop")
    write_file(src, ".localized", "")
    write_file(src, "Thumbs.db", "thumbs")
    write_file(src, "desktop.ini", "[.ShellClassInfo]")
    write_file(src, ".hidden-config", "secret")

    outcome = scan_source(src, "t")
    recs = _by_path(outcome)
    for name in (".DS_Store", ".localized", "Thumbs.db", "desktop.ini", ".hidden-config"):
        assert recs[name].status == "SKIPPED", name
        assert recs[name].skip_reason == "SYSTEM_FILE", name
    assert recs["keep.txt"].status == "DISCOVERED"
    # system files are not hashed / type-detected (cheap skip before I/O work)
    assert recs[".DS_Store"].detected_type is None
