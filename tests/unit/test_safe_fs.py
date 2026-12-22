from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from backend.security import safe_fs
from backend.security.safe_fs import (
    PathSafetyError,
    TargetExistsError,
    create_exclusive_file_beneath,
    normalize_relpath,
    open_file_beneath,
    open_root_fd,
    preflight_target,
    publish_no_overwrite,
)


def _snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes()
        for p in sorted(root.rglob("*"))
        if p.is_file() and not p.is_symlink()
    }


@pytest.mark.parametrize(
    "bad",
    ["", "/etc/passwd", "../x", "a/../b", "a//b", "./a", "a/./b", "a\\b", "C:foo", "a\x00b"],
)
def test_normalize_relpath_rejects_unsafe(bad):
    with pytest.raises(PathSafetyError):
        normalize_relpath(bad)


def test_normalize_relpath_accepts_unicode_and_spaces():
    assert normalize_relpath("目录/子目录/合同 2026.pdf") == ("目录", "子目录", "合同 2026.pdf")


def test_open_file_beneath_reads_nested_chinese(tmp_path):
    root = tmp_path / "源目录"
    f = root / "子 目录" / "合同 2026.txt"
    f.parent.mkdir(parents=True)
    f.write_text("设备采购合同", encoding="utf-8")
    fd, st = open_file_beneath(root, "子 目录/合同 2026.txt")
    try:
        assert os.read(fd, 100).decode("utf-8") == "设备采购合同"
        assert st.st_size == len("设备采购合同".encode("utf-8"))
    finally:
        os.close(fd)


def test_open_file_beneath_rejects_symlink_file_and_dir(tmp_path):
    root = tmp_path / "src"
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret")
    root.mkdir()
    (root / "link.txt").symlink_to(outside / "secret.txt")
    (root / "linkdir").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PathSafetyError):
        open_file_beneath(root, "link.txt")
    with pytest.raises(PathSafetyError):
        open_file_beneath(root, "linkdir/secret.txt")
    with pytest.raises(PathSafetyError):
        open_file_beneath(root, "../outside/secret.txt")


def test_create_exclusive_and_no_overwrite(tmp_path):
    root = tmp_path / "target"
    root.mkdir()
    fd = create_exclusive_file_beneath(root, "a/b/file.txt", mode=0o600)
    os.write(fd, b"one")
    os.close(fd)
    with pytest.raises(TargetExistsError):
        create_exclusive_file_beneath(root, "a/b/file.txt")
    assert (root / "a/b/file.txt").read_bytes() == b"one"


def test_publish_no_overwrite_and_refuse_existing(tmp_path):
    root = tmp_path / "target"
    root.mkdir()
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    (tmp_dir / "tmp1").write_bytes(b"new-content")
    (root / "dest.txt").write_bytes(b"existing")
    tmp_fd = os.open(tmp_dir, os.O_RDONLY)
    try:
        with pytest.raises(TargetExistsError):
            publish_no_overwrite(tmp_fd, "tmp1", root, "dest.txt")
        # existing untouched, temp kept for safe cleanup
        assert (root / "dest.txt").read_bytes() == b"existing"
        assert (tmp_dir / "tmp1").read_bytes() == b"new-content"

        (tmp_dir / "tmp2").write_bytes(b"published")
        publish_no_overwrite(tmp_fd, "tmp2", root, "分类/新文件.txt")
        assert (root / "分类/新文件.txt").read_bytes() == b"published"
        assert not (tmp_dir / "tmp2").exists()
    finally:
        os.close(tmp_fd)


def test_publish_rejects_symlink_target_component(tmp_path):
    root = tmp_path / "target"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (root / "evil").symlink_to(outside, target_is_directory=True)
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    (tmp_dir / "t").write_bytes(b"x")
    tmp_fd = os.open(tmp_dir, os.O_RDONLY)
    try:
        with pytest.raises(PathSafetyError):
            publish_no_overwrite(tmp_fd, "t", root, "evil/pwn.txt")
        assert not (outside / "pwn.txt").exists()
        assert (tmp_dir / "t").exists()
    finally:
        os.close(tmp_fd)


def test_publish_concurrent_race_only_one_wins(tmp_path):
    root = tmp_path / "target"
    root.mkdir()
    results: list[str] = []
    barrier = threading.Barrier(2)

    def worker(name: str):
        tmp_dir = tmp_path / f"tmp_{name}"
        tmp_dir.mkdir()
        (tmp_dir / "t").write_bytes(name.encode())
        fd = os.open(tmp_dir, os.O_RDONLY)
        try:
            barrier.wait()
            try:
                publish_no_overwrite(fd, "t", root, "same.txt")
                results.append(f"ok:{name}")
            except TargetExistsError:
                results.append(f"exists:{name}")
        finally:
            os.close(fd)

    threads = [threading.Thread(target=worker, args=(n,)) for n in ("a", "b")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len([r for r in results if r.startswith("ok:")]) == 1
    assert len([r for r in results if r.startswith("exists:")]) == 1
    assert (root / "same.txt").read_bytes() in (b"a", b"b")


def test_preflight_target_readonly_and_nesting(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.txt").write_text("data")
    before = _snapshot(source)

    target = tmp_path / "organized"
    pf = preflight_target(source, target)
    assert pf.target_root == str(target.resolve())
    assert not target.exists()  # preflight must not create target
    assert _snapshot(source) == before

    # existing target refused
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(TargetExistsError):
        preflight_target(source, existing)

    # nested target inside source refused
    with pytest.raises(PathSafetyError):
        preflight_target(source, source / "nested")
    # source inside target refused
    with pytest.raises(PathSafetyError):
        preflight_target(source, tmp_path)
    # app data nesting refused
    with pytest.raises(PathSafetyError):
        preflight_target(source, tmp_path / "appdata" / "out", app_data_dir=tmp_path / "appdata")
    # missing parent refused
    with pytest.raises(PathSafetyError):
        preflight_target(source, tmp_path / "missing" / "out")


def test_open_root_fd_rejects_non_directory(tmp_path):
    f = tmp_path / "f.txt"
    f.write_text("x")
    with pytest.raises(PathSafetyError):
        open_root_fd(f)
