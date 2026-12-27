"""Recursive scanner: ordinary files only, deterministic order, SHA-256, Magika.

Rules (docs/03 §2):
- never follow symlinks (recorded as excluded with reason)
- non-regular objects (FIFO/socket/device) recorded as excluded
- ``.app`` / ``.bundle`` directories are recorded as SKIPPED package objects and not recursed
- unreadable files are recorded with ERROR, not silently dropped
- SHA-256 is streamed; size/mtime are checked before and after reading, one retry on change
"""
from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path

from backend.domain.models import FileRecord, FileStatus, new_id, utc_now

PACKAGE_DIR_SUFFIXES = (".app", ".bundle")

# OS / tool metadata files that are not user documents: never organized.
# Matched by lowercase basename (exact) plus dot-prefixed hidden files.
SYSTEM_FILE_NAMES = {
    ".ds_store",
    ".localized",
    "thumbs.db",
    "desktop.ini",
    "$recycle.bin",
    ".spotlight-v100",
    ".documentrevisions-v100",
    ".trashes",
    ".fseventsd",
    ".temporaryitems",
    ".apdisk",
    ".vol",
    ".com.apple.timemachine.donotpresent",
}
_CHUNK = 1024 * 1024
_magika_instance = None


def is_system_file(name: str) -> bool:
    """True for OS/tool metadata files that should be skipped, not organized."""
    low = (name or "").strip().lower()
    if not low:
        return False
    if low in SYSTEM_FILE_NAMES:
        return True
    # dot-prefixed hidden files/dirs are config/state, not user documents
    if low.startswith(".") and low not in (".", ".."):
        return True
    return False


def _magika():
    global _magika_instance
    if _magika_instance is None:
        from magika import Magika

        _magika_instance = Magika()
    return _magika_instance


def detect_type(path: str | Path) -> tuple[str | None, str | None, float | None]:
    try:
        res = _magika().identify_path(str(path))
        out = res.output
        return out.label, out.mime_type, float(res.score)
    except Exception:
        return None, None, None


def hash_file(path: str | Path) -> tuple[str | None, int, int, str | None]:
    """Stream SHA-256 with before/after stat check. Returns (sha, size, mtime_ns, error)."""
    last_error: str | None = None
    st_after: os.stat_result | None = None
    for _attempt in range(2):
        try:
            st1 = os.lstat(path)
        except OSError as exc:
            return None, 0, 0, f"STAT_ERROR:{exc.errno}"
        digest = hashlib.sha256()
        total = 0
        try:
            with open(path, "rb") as fh:
                while True:
                    chunk = fh.read(_CHUNK)
                    if not chunk:
                        break
                    digest.update(chunk)
                    total += len(chunk)
        except OSError as exc:
            return None, st1.st_size, st1.st_mtime_ns, f"READ_ERROR:{exc.errno}"
        try:
            st2 = os.lstat(path)
        except OSError as exc:
            return None, st1.st_size, st1.st_mtime_ns, f"STAT_ERROR:{exc.errno}"
        st_after = st2
        same = (
            st1.st_size == st2.st_size
            and st1.st_mtime_ns == st2.st_mtime_ns
            and st1.st_ino == st2.st_ino
            and total == st1.st_size
        )
        if same:
            return digest.hexdigest(), st2.st_size, st2.st_mtime_ns, None
        last_error = "SOURCE_UNSTABLE"
    return None, (st_after.st_size if st_after else 0), (st_after.st_mtime_ns if st_after else 0), last_error


@dataclass
class ScanOutcome:
    records: list[FileRecord] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def scan_source(
    source_root: str | Path,
    task_id: str,
    *,
    exclude_dirs: list[str | Path] | None = None,
    exclude_dir_names: list[str] | None = None,
) -> ScanOutcome:
    root = Path(source_root)
    excluded = {os.path.realpath(str(p)) for p in (exclude_dirs or [])}
    excluded_names = {str(n).strip().lower() for n in (exclude_dir_names or []) if str(n).strip()}
    outcome = ScanOutcome()
    now = utc_now()

    def add(rec: FileRecord) -> None:
        outcome.records.append(rec)

    def walk(dirpath: Path, rel_parts: tuple[str, ...]) -> None:
        try:
            entries = sorted(os.scandir(dirpath), key=lambda e: e.name)
        except OSError as exc:
            outcome.warnings.append(f"DIR_READ_ERROR:{'/'.join(rel_parts) or '.'}:{exc.errno}")
            return
        for entry in entries:
            name = entry.name
            rel = "/".join((*rel_parts, name))
            full = Path(entry.path)
            try:
                if entry.is_symlink():
                    st = os.lstat(full)
                    add(
                        FileRecord(
                            id=new_id(), task_id=task_id, original_name=name, relative_path=rel,
                            kind="symlink", size=st.st_size, mtime_ns=st.st_mtime_ns,
                            status=FileStatus.EXCLUDED.value, skip_reason="SYMLINK",
                            created_at=now, updated_at=now,
                        )
                    )
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if name.lower().endswith(PACKAGE_DIR_SUFFIXES):
                        add(
                            FileRecord(
                                id=new_id(), task_id=task_id, original_name=name, relative_path=rel,
                                kind="package_dir", detected_type="package_directory",
                                size=0, mtime_ns=full.lstat().st_mtime_ns,
                                status=FileStatus.SKIPPED.value, skip_reason="PACKAGE_DIRECTORY",
                                created_at=now, updated_at=now,
                            )
                        )
                        continue
                    if os.path.realpath(str(full)) in excluded:
                        add(
                            FileRecord(
                                id=new_id(), task_id=task_id, original_name=name, relative_path=rel,
                                kind="dir", size=0, mtime_ns=full.lstat().st_mtime_ns,
                                status=FileStatus.EXCLUDED.value, skip_reason="APP_PRIVATE_DATA",
                                created_at=now, updated_at=now,
                            )
                        )
                        continue
                    if name.lower() in excluded_names:
                        add(
                            FileRecord(
                                id=new_id(), task_id=task_id, original_name=name, relative_path=rel,
                                kind="dir", size=0, mtime_ns=full.lstat().st_mtime_ns,
                                status=FileStatus.EXCLUDED.value, skip_reason="USER_EXCLUDED_DIR",
                                created_at=now, updated_at=now,
                            )
                        )
                        continue
                    walk(full, (*rel_parts, name))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    add(
                        FileRecord(
                            id=new_id(), task_id=task_id, original_name=name, relative_path=rel,
                            kind="special", status=FileStatus.EXCLUDED.value, skip_reason="NON_REGULAR",
                            created_at=now, updated_at=now,
                        )
                    )
                    continue
                if is_system_file(name):
                    st = full.lstat()
                    add(
                        FileRecord(
                            id=new_id(), task_id=task_id, original_name=name, relative_path=rel,
                            kind="file", size=st.st_size, mtime_ns=st.st_mtime_ns,
                            status=FileStatus.SKIPPED.value, skip_reason="SYSTEM_FILE",
                            created_at=now, updated_at=now,
                        )
                    )
                    continue
                sha, size, mtime_ns, err = hash_file(full)
                label, mime, conf = detect_type(full) if err is None else (None, None, None)
                add(
                    FileRecord(
                        id=new_id(), task_id=task_id, original_name=name, relative_path=rel,
                        kind="file", detected_type=label, detected_mime=mime, detected_confidence=conf,
                        size=size, mtime_ns=mtime_ns, sha256=sha,
                        status=FileStatus.ERROR.value if err else FileStatus.DISCOVERED.value,
                        error=err, created_at=now, updated_at=now,
                    )
                )
            except OSError as exc:
                outcome.warnings.append(f"SCAN_ENTRY_ERROR:{rel}:{exc.errno}")
                add(
                    FileRecord(
                        id=new_id(), task_id=task_id, original_name=name, relative_path=rel,
                        kind="file", status=FileStatus.ERROR.value, error=f"SCAN_ERROR:{exc.errno}",
                        created_at=now, updated_at=now,
                    )
                )

    walk(root, ())
    return outcome
