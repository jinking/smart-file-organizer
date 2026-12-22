"""Platform path-safety primitives (macOS/Linux via libc *at syscalls).

Python's ``os`` module on macOS does not expose ``dir_fd`` for
open/link/unlink/mkdir, so this module calls the POSIX ``*at`` syscalls through
ctypes. Every path traversal below an authorized root is performed one
component at a time with O_NOFOLLOW, and final publication uses linkat()
which is atomic and fails with EEXIST instead of overwriting.

This module never creates the target root directory and never writes to a
source tree.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import os
import shutil
import stat
import sys
from dataclasses import dataclass
from typing import Iterable

AT_FDCWD = -2 if sys.platform == "darwin" else -100
_LIBC = None


class PathSafetyError(Exception):
    code = "PATH_OUT_OF_SCOPE"

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        if code:
            self.code = code


class TargetExistsError(PathSafetyError):
    code = "TARGET_EXISTS"


class UnsupportedPlatformError(PathSafetyError):
    code = "UNSUPPORTED_PLATFORM"


def _libc():
    global _LIBC
    if _LIBC is not None:
        return _LIBC
    name = ctypes.util.find_library("c")
    if not name:
        raise UnsupportedPlatformError("libc not found")
    lib = ctypes.CDLL(name, use_errno=True)
    lib.openat.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    lib.openat.restype = ctypes.c_int
    lib.mkdirat.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint16]
    lib.mkdirat.restype = ctypes.c_int
    lib.unlinkat.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    lib.unlinkat.restype = ctypes.c_int
    lib.linkat.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
    lib.linkat.restype = ctypes.c_int
    for fn in ("openat", "mkdirat", "unlinkat", "linkat"):
        if not hasattr(lib, fn):
            raise UnsupportedPlatformError(f"libc missing {fn}")
    _LIBC = lib
    return lib


def _raise_errno(err: int, what: str, name: str | None = None) -> None:
    if err in (errno.ELOOP, errno.ENOTDIR):
        raise PathSafetyError(f"{what}: symlink or non-directory component rejected ({name!r})")
    raise OSError(err, os.strerror(err), name)


def _b(name: str) -> bytes:
    try:
        return os.fsencode(name)
    except Exception as exc:  # pragma: no cover - defensive
        raise PathSafetyError(f"invalid path component: {exc}") from exc


def _openat(dir_fd: int, name: str, flags: int, mode: int = 0) -> int:
    lib = _libc()
    ctypes.set_errno(0)
    fd = lib.openat(dir_fd, _b(name), flags, mode)
    if fd < 0:
        err = ctypes.get_errno()
        _raise_errno(err, "openat", name)
    return fd


def _mkdirat(dir_fd: int, name: str, mode: int = 0o755) -> None:
    lib = _libc()
    ctypes.set_errno(0)
    rc = lib.mkdirat(dir_fd, _b(name), mode)
    if rc != 0:
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            return
        _raise_errno(err, "mkdirat", name)


def _mkdirat_strict(dir_fd: int, name: str, mode: int = 0o755) -> None:
    lib = _libc()
    ctypes.set_errno(0)
    rc = lib.mkdirat(dir_fd, _b(name), mode)
    if rc != 0:
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise TargetExistsError(f"directory already exists: {name!r}")
        _raise_errno(err, "mkdirat", name)


def _unlinkat(dir_fd: int, name: str) -> None:
    lib = _libc()
    ctypes.set_errno(0)
    rc = lib.unlinkat(dir_fd, _b(name), 0)
    if rc != 0:
        _raise_errno(ctypes.get_errno(), "unlinkat", name)


def _linkat(src_dir_fd: int, src_name: str, dst_dir_fd: int, dst_name: str) -> None:
    lib = _libc()
    ctypes.set_errno(0)
    rc = lib.linkat(src_dir_fd, _b(src_name), dst_dir_fd, _b(dst_name), 0)
    if rc != 0:
        err = ctypes.get_errno()
        if err == errno.EEXIST:
            raise TargetExistsError(f"destination already exists: {dst_name!r}")
        _raise_errno(err, "linkat", dst_name)


def normalize_relpath(rel: str) -> tuple[str, ...]:
    """Validate a relative path below an authorized root. Rejects traversal."""
    if not isinstance(rel, str) or rel == "":
        raise PathSafetyError("relative path must be a non-empty string")
    if "\x00" in rel:
        raise PathSafetyError("relative path contains NUL")
    if rel.startswith(("/", "\\")):
        raise PathSafetyError("absolute paths are not allowed")
    if len(rel) >= 2 and rel[1] == ":":
        raise PathSafetyError("drive-letter paths are not allowed")
    parts = rel.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise PathSafetyError(f"invalid path component {part!r} in {rel!r}")
        if "\\" in part:
            raise PathSafetyError(f"backslash not allowed in component {part!r}")
    return tuple(parts)


def canonicalize_root(path: str | os.PathLike[str]) -> str:
    """Resolve an authorized root once (symlinks in the root prefix are resolved)."""
    raw = os.path.expanduser(os.fspath(path))
    if not raw or "\x00" in raw:
        raise PathSafetyError("invalid root path")
    real = os.path.realpath(raw)
    if not os.path.isdir(real):
        raise PathSafetyError(f"root is not a directory: {raw!r}")
    return real


def open_root_fd(root: str | os.PathLike[str]) -> int:
    real = canonicalize_root(root)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    return _openat(AT_FDCWD, real, flags)


def _dup_root(root_fd_or_path: int | str | os.PathLike[str]) -> tuple[int, bool]:
    if isinstance(root_fd_or_path, int):
        return os.dup(root_fd_or_path), True
    return open_root_fd(root_fd_or_path), True


def _open_dir_chain(root_fd: int, parts: Iterable[str], *, create: bool) -> int:
    fd = os.dup(root_fd)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
    try:
        for part in parts:
            if create:
                _mkdirat(fd, part)
            try:
                next_fd = _openat(fd, part, flags)
            except PathSafetyError:
                raise
            except OSError as exc:
                if exc.errno == errno.ENOENT:
                    raise PathSafetyError(f"path component missing: {part!r}") from exc
                raise
            os.close(fd)
            fd = next_fd
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_file_beneath(root: int | str | os.PathLike[str], rel: str) -> tuple[int, os.stat_result]:
    """Open a regular file below root without following symlinks at any level.

    Returns (fd, fstat). Raises PathSafetyError for symlinks / non-regular files.
    """
    parts = normalize_relpath(rel)
    root_fd = open_root_fd(root)
    try:
        parent_fd = _open_dir_chain(root_fd, parts[:-1], create=False)
        try:
            fd = _openat(
                parent_fd,
                parts[-1],
                os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0),
            )
        except OSError as exc:
            if exc.errno == errno.ENOENT:
                raise PathSafetyError(f"file not found: {rel!r}") from exc
            raise
        finally:
            os.close(parent_fd)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                raise PathSafetyError(f"not a regular file: {rel!r}")
        except BaseException:
            os.close(fd)
            raise
        return fd, st
    finally:
        os.close(root_fd)


def create_exclusive_file_beneath(
    root: int | str | os.PathLike[str], rel: str, *, mode: int = 0o600
) -> int:
    """Create a new file below root exclusively (O_CREAT|O_EXCL|O_NOFOLLOW)."""
    parts = normalize_relpath(rel)
    root_fd = open_root_fd(root)
    try:
        parent_fd = _open_dir_chain(root_fd, parts[:-1], create=True)
        try:
            try:
                return _openat(
                    parent_fd,
                    parts[-1],
                    os.O_WRONLY
                    | os.O_CREAT
                    | os.O_EXCL
                    | os.O_NOFOLLOW
                    | getattr(os, "O_CLOEXEC", 0),
                    mode,
                )
            except OSError as exc:
                if exc.errno == errno.EEXIST:
                    raise TargetExistsError(f"destination already exists: {rel!r}") from exc
                raise
        finally:
            os.close(parent_fd)
    finally:
        os.close(root_fd)


def publish_no_overwrite(
    src_dir_fd: int, src_name: str, dest_root: int | str | os.PathLike[str], dest_rel: str
) -> None:
    """Atomically publish a file below dest_root without overwriting.

    Uses linkat() (fails with EEXIST if destination exists) then unlinks the
    temporary source name. Parent directories are created component-wise with
    O_NOFOLLOW traversal. src_name must be a single component in src_dir_fd.
    """
    if "/" in src_name or src_name in ("", ".", "..") or "\\" in src_name:
        raise PathSafetyError("invalid temporary file name")
    parts = normalize_relpath(dest_rel)
    root_fd = open_root_fd(dest_root)
    try:
        parent_fd = _open_dir_chain(root_fd, parts[:-1], create=True)
        try:
            _linkat(src_dir_fd, src_name, parent_fd, parts[-1])
            _unlinkat(src_dir_fd, src_name)
            try:
                os.fsync(parent_fd)
            except OSError:
                pass
        finally:
            os.close(parent_fd)
    finally:
        os.close(root_fd)


def create_dir_exclusive(path: str | os.PathLike[str]) -> None:
    """Create a single new directory at ``path``; fails if anything already exists there.

    The parent is opened without following symlinks and mkdirat() is strict:
    EEXIST (file, directory, or symlink) raises TargetExistsError. Never recursive.
    """
    raw = os.path.expanduser(os.fspath(path))
    if not raw or "\x00" in raw:
        raise PathSafetyError("invalid directory path")
    abs_path = os.path.abspath(raw)
    name = os.path.basename(abs_path)
    if name in ("", ".", ".."):
        raise PathSafetyError("invalid directory name")
    if "\\" in name:
        raise PathSafetyError("backslash not allowed in directory name")
    parent = os.path.dirname(abs_path)
    parent_real = canonicalize_root(parent)
    parent_fd = open_root_fd(parent_real)
    try:
        _mkdirat_strict(parent_fd, name)
        try:
            os.fsync(parent_fd)
        except OSError:
            pass
    finally:
        os.close(parent_fd)


def unlink_beneath(root: int | str | os.PathLike[str], rel: str) -> None:
    """Unlink one regular entry below root without following symlinks; never recursive."""
    parts = normalize_relpath(rel)
    root_fd = open_root_fd(root)
    try:
        parent_fd = _open_dir_chain(root_fd, parts[:-1], create=False)
        try:
            _unlinkat(parent_fd, parts[-1])
        finally:
            os.close(parent_fd)
    finally:
        os.close(root_fd)


def hash_file_beneath(root: int | str | os.PathLike[str], rel: str, *, chunk_size: int = 1 << 20) -> tuple[str, int]:
    """Stream-hash a regular file below root (no symlink traversal). Returns (sha256, size)."""
    import hashlib

    fd, st = open_file_beneath(root, rel)
    try:
        h = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(fd, chunk_size)
            if not chunk:
                break
            h.update(chunk)
            total += len(chunk)
        return h.hexdigest(), total
    finally:
        os.close(fd)


@dataclass
class TargetPreflight:
    source_root: str
    target_root: str
    target_parent: str
    free_bytes: int


def preflight_target(
    source_root: str | os.PathLike[str],
    target_root: str | os.PathLike[str],
    app_data_dir: str | os.PathLike[str] | None = None,
) -> TargetPreflight:
    """Read-only preflight for a target root. Never creates any directory.

    V1 requires: target root does not exist; its parent exists and is a
    directory; target is not equal to / nested with source or app data.
    """
    source = canonicalize_root(source_root)
    raw_target = os.path.expanduser(os.fspath(target_root))
    if not raw_target or "\x00" in raw_target:
        raise PathSafetyError("invalid target path")
    abs_target = os.path.abspath(raw_target)
    if abs_target == os.path.sep:
        raise PathSafetyError("target cannot be filesystem root")
    name = os.path.basename(abs_target)
    if name in ("", ".", ".."):
        raise PathSafetyError("invalid target root name")
    parent = os.path.dirname(abs_target)
    if not os.path.isdir(parent):
        raise PathSafetyError("target parent directory does not exist")
    parent_real = os.path.realpath(parent)
    target_real = os.path.join(parent_real, name)
    if os.path.lexists(target_real):
        raise TargetExistsError(f"target already exists: {target_real}")
    if target_real == source or target_real.startswith(source + os.sep):
        raise PathSafetyError("target cannot be inside or equal to source root")
    if source.startswith(target_real + os.sep):
        raise PathSafetyError("source cannot be inside target root")
    if app_data_dir:
        app_real = os.path.realpath(os.path.expanduser(os.fspath(app_data_dir)))
        if target_real == app_real or target_real.startswith(app_real + os.sep):
            raise PathSafetyError("target cannot be inside app data directory")
        if source == app_real or source.startswith(app_real + os.sep):
            raise PathSafetyError("source cannot be inside app data directory")
    if not os.access(parent_real, os.W_OK | os.X_OK):
        raise PathSafetyError("target parent directory is not writable")
    free = shutil.disk_usage(parent_real).free
    return TargetPreflight(
        source_root=source,
        target_root=target_real,
        target_parent=parent_real,
        free_bytes=free,
    )
