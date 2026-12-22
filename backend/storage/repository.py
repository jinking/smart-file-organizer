"""Repository layer: all SQL lives here. No file-system access outside SQLite."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.domain.models import (
    DocumentProfile,
    ExtractionResult,
    FileRecord,
    FileStatus,
    TaskState,
    new_id,
    utc_now,
)
from backend.storage.db import connect, migrate


def _row(row: Any) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


class Store:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.conn = connect(self.db_path)
        self.applied_migrations = migrate(self.conn)

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:  # pragma: no cover - defensive
            pass

    # ------------------------------------------------------------------ tasks
    def create_task(
        self,
        *,
        source_root: str,
        goal: str = "",
        config_digest: str = "",
        consent_remote: bool = False,
        target_root: str | None = None,
    ) -> dict[str, Any]:
        task_id = new_id()
        now = utc_now()
        self.conn.execute(
            """INSERT INTO tasks (id, source_root, target_root, goal, phase, state, revision,
                                  config_digest, consent_remote, cancel_requested, created_at, updated_at)
               VALUES (?, ?, ?, ?, 'ANALYZE', ?, 1, ?, ?, 0, ?, ?)""",
            (
                task_id,
                source_root,
                target_root,
                goal,
                TaskState.NEW.value,
                config_digest,
                1 if consent_remote else 0,
                now,
                now,
            ),
        )
        self.conn.commit()
        return self.get_task(task_id)  # type: ignore[return-value]

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        return _row(self.conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())

    def set_task_state(self, task_id: str, state: str | TaskState, blocked_reason: str | None = None) -> None:
        value = state.value if isinstance(state, TaskState) else state
        self.conn.execute(
            "UPDATE tasks SET state = ?, blocked_reason = ?, updated_at = ? WHERE id = ?",
            (value, blocked_reason, utc_now(), task_id),
        )
        self.conn.commit()

    def request_cancel(self, task_id: str) -> None:
        self.conn.execute(
            "UPDATE tasks SET cancel_requested = 1, updated_at = ? WHERE id = ?", (utc_now(), task_id)
        )
        self.conn.commit()

    def clear_cancel(self, task_id: str) -> None:
        self.conn.execute(
            "UPDATE tasks SET cancel_requested = 0, updated_at = ? WHERE id = ?", (utc_now(), task_id)
        )
        self.conn.commit()

    def cancel_requested(self, task_id: str) -> bool:
        row = self.conn.execute("SELECT cancel_requested FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return bool(row and row["cancel_requested"])

    def set_scanned(self, task_id: str) -> None:
        self.conn.execute(
            "UPDATE tasks SET scanned_at = ?, updated_at = ? WHERE id = ?", (utc_now(), utc_now(), task_id)
        )
        self.conn.commit()

    def set_task_consent(self, task_id: str, granted: bool) -> None:
        self.conn.execute(
            "UPDATE tasks SET consent_remote = ?, updated_at = ? WHERE id = ?",
            (1 if granted else 0, utc_now(), task_id),
        )
        self.conn.commit()

    # --------------------------------------------------------------- consents
    def grant_consent(self, task_id: str, scope: str, policy_version: str) -> str:
        consent_id = new_id()
        self.conn.execute(
            "INSERT INTO consents (id, task_id, scope, policy_version, granted_at) VALUES (?, ?, ?, ?, ?)",
            (consent_id, task_id, scope, policy_version, utc_now()),
        )
        self.conn.execute(
            "UPDATE tasks SET consent_remote = 1, updated_at = ? WHERE id = ?", (utc_now(), task_id)
        )
        self.conn.commit()
        return consent_id

    def revoke_consents(self, task_id: str) -> None:
        self.conn.execute(
            "UPDATE consents SET revoked_at = ? WHERE task_id = ? AND revoked_at IS NULL",
            (utc_now(), task_id),
        )
        self.conn.execute(
            "UPDATE tasks SET consent_remote = 0, updated_at = ? WHERE id = ?", (utc_now(), task_id)
        )
        self.conn.commit()

    def has_consent(self, task_id: str, required_scopes: list[str]) -> bool:
        rows = self.conn.execute(
            "SELECT scope FROM consents WHERE task_id = ? AND revoked_at IS NULL", (task_id,)
        ).fetchall()
        granted: set[str] = set()
        for row in rows:
            granted.update(s.strip() for s in row["scope"].split(",") if s.strip())
        return all(scope in granted for scope in required_scopes)

    def list_consents(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM consents WHERE task_id = ? ORDER BY granted_at", (task_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ files
    def insert_files(self, records: list[FileRecord]) -> None:
        if not records:
            return
        self.conn.executemany(
            """INSERT INTO files (id, task_id, original_name, relative_path, kind, detected_type,
                                   detected_mime, detected_confidence, size, mtime_ns, sha256, status,
                                   skip_reason, error, duplicate_group, created_at, updated_at)
               VALUES (:id, :task_id, :original_name, :relative_path, :kind, :detected_type,
                       :detected_mime, :detected_confidence, :size, :mtime_ns, :sha256, :status,
                       :skip_reason, :error, :duplicate_group, :created_at, :updated_at)""",
            [r.to_dict() for r in records],
        )
        self.conn.commit()

    def list_files(self, task_id: str, statuses: list[str] | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM files WHERE task_id = ?"
        params: list[Any] = [task_id]
        if statuses:
            sql += " AND status IN (%s)" % ",".join("?" for _ in statuses)
            params.extend(statuses)
        sql += " ORDER BY relative_path"
        return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def get_file(self, file_id: str) -> dict[str, Any] | None:
        return _row(self.conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone())

    def update_file(self, file_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = utc_now()
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE files SET {cols} WHERE id = ?", [*fields.values(), file_id])
        self.conn.commit()

    # ------------------------------------------------------------- extractions
    def save_extraction(self, ex: ExtractionResult) -> None:
        d = ex.to_dict()
        self.conn.execute(
            """INSERT INTO extractions (file_id, extraction_method, extraction_status, segments_json,
                                        metadata_json, warnings_json, extractor_version, input_digest, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(file_id) DO UPDATE SET
                 extraction_method=excluded.extraction_method,
                 extraction_status=excluded.extraction_status,
                 segments_json=excluded.segments_json,
                 metadata_json=excluded.metadata_json,
                 warnings_json=excluded.warnings_json,
                 extractor_version=excluded.extractor_version,
                 input_digest=excluded.input_digest,
                 created_at=excluded.created_at""",
            (
                d["file_id"],
                d["extraction_method"],
                d["extraction_status"],
                json.dumps(d["segments"], ensure_ascii=False),
                json.dumps(d["metadata"], ensure_ascii=False),
                json.dumps(d["warnings"], ensure_ascii=False),
                d["extractor_version"],
                d["input_digest"],
                utc_now(),
            ),
        )
        self.conn.commit()

    def get_extraction(self, file_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM extractions WHERE file_id = ?", (file_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        return {
            "file_id": d["file_id"],
            "extraction_method": d["extraction_method"],
            "extraction_status": d["extraction_status"],
            "segments": json.loads(d["segments_json"]),
            "metadata": json.loads(d["metadata_json"]),
            "warnings": json.loads(d["warnings_json"]),
            "extractor_version": d["extractor_version"],
            "input_digest": d["input_digest"],
            "created_at": d["created_at"],
        }

    # ---------------------------------------------------------------- profiles
    def save_profile(self, profile: DocumentProfile) -> None:
        self.conn.execute(
            """INSERT INTO profiles (file_id, profile_json, raw_response, model, prompt_version,
                                     schema_version, cache_key, basis, needs_review,
                                     review_reasons_json, request_meta_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(file_id) DO UPDATE SET
                 profile_json=excluded.profile_json,
                 raw_response=excluded.raw_response,
                 model=excluded.model,
                 prompt_version=excluded.prompt_version,
                 schema_version=excluded.schema_version,
                 cache_key=excluded.cache_key,
                 basis=excluded.basis,
                 needs_review=excluded.needs_review,
                 review_reasons_json=excluded.review_reasons_json,
                 request_meta_json=excluded.request_meta_json,
                 created_at=excluded.created_at""",
            (
                profile.file_id,
                json.dumps(profile.data, ensure_ascii=False),
                profile.raw_response,
                profile.model,
                profile.prompt_version,
                profile.schema_version,
                profile.cache_key,
                profile.basis,
                1 if profile.needs_review else 0,
                json.dumps(profile.review_reasons, ensure_ascii=False),
                json.dumps(profile.request_meta, ensure_ascii=False),
                profile.created_at,
            ),
        )
        self.conn.commit()

    def get_profile(self, file_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM profiles WHERE file_id = ?", (file_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        return {
            "file_id": d["file_id"],
            "profile": json.loads(d["profile_json"]),
            "raw_response": d["raw_response"],
            "model": d["model"],
            "prompt_version": d["prompt_version"],
            "schema_version": d["schema_version"],
            "cache_key": d["cache_key"],
            "basis": d["basis"],
            "needs_review": bool(d["needs_review"]),
            "review_reasons": json.loads(d["review_reasons_json"]),
            "request_meta": json.loads(d["request_meta_json"]),
            "created_at": d["created_at"],
        }

    # ------------------------------------------------------------------- cache
    def get_cache(self, cache_key: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM llm_cache WHERE cache_key = ?", (cache_key,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        return {
            "cache_key": d["cache_key"],
            "profile": json.loads(d["profile_json"]),
            "raw_response": d["raw_response"],
            "model": d["model"],
            "prompt_version": d["prompt_version"],
            "schema_version": d["schema_version"],
            "created_at": d["created_at"],
        }

    def put_cache(
        self,
        cache_key: str,
        profile: dict[str, Any],
        *,
        raw_response: str,
        model: str,
        prompt_version: str,
        schema_version: str,
    ) -> None:
        self.conn.execute(
            """INSERT INTO llm_cache (cache_key, profile_json, raw_response, model, prompt_version,
                                      schema_version, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(cache_key) DO UPDATE SET
                 profile_json=excluded.profile_json,
                 raw_response=excluded.raw_response,
                 model=excluded.model,
                 prompt_version=excluded.prompt_version,
                 schema_version=excluded.schema_version,
                 created_at=excluded.created_at""",
            (
                cache_key,
                json.dumps(profile, ensure_ascii=False),
                raw_response,
                model,
                prompt_version,
                schema_version,
                utc_now(),
            ),
        )
        self.conn.commit()

    # --------------------------------------------------------------- llm calls
    def log_llm_call(
        self,
        *,
        task_id: str,
        file_id: str | None,
        kind: str,
        model: str = "",
        prompt_version: str = "",
        cache_key: str = "",
        cached: bool = False,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        total_tokens: int | None = None,
        latency_s: float | None = None,
        attempts: int | None = None,
        repaired: bool | None = None,
        error: str | None = None,
    ) -> None:
        self.conn.execute(
            """INSERT INTO llm_calls (task_id, file_id, kind, model, prompt_version, cache_key,
                                      cached, prompt_tokens, completion_tokens, total_tokens,
                                      latency_s, attempts, repaired, error, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                task_id,
                file_id,
                kind,
                model,
                prompt_version,
                cache_key,
                1 if cached else 0,
                prompt_tokens,
                completion_tokens,
                total_tokens,
                latency_s,
                attempts,
                None if repaired is None else (1 if repaired else 0),
                error,
                utc_now(),
            ),
        )
        self.conn.commit()

    def llm_call_stats(self, task_id: str) -> dict[str, Any]:
        row = self.conn.execute(
            """SELECT COUNT(*) AS calls,
                      COALESCE(SUM(cached), 0) AS cached_calls,
                      COALESCE(SUM(CASE WHEN error IS NOT NULL THEN 1 ELSE 0 END), 0) AS failed_calls,
                      COALESCE(SUM(prompt_tokens), 0) AS prompt_tokens,
                      COALESCE(SUM(completion_tokens), 0) AS completion_tokens,
                      COALESCE(SUM(total_tokens), 0) AS total_tokens,
                      COALESCE(SUM(latency_s), 0.0) AS latency_total_s,
                      COALESCE(SUM(repaired), 0) AS repaired_calls
               FROM llm_calls WHERE task_id = ?""",
            (task_id,),
        ).fetchone()
        d = dict(row)
        d["real_calls"] = d["calls"] - d["cached_calls"]
        return d

    # ------------------------------------------------------------------ counts
    def task_counts(self, task_id: str) -> dict[str, Any]:
        files = self.list_files(task_id)
        by_status: dict[str, int] = {}
        by_extraction: dict[str, int] = {}
        by_kind: dict[str, int] = {}
        for f in files:
            by_status[f["status"]] = by_status.get(f["status"], 0) + 1
            by_kind[f["kind"]] = by_kind.get(f["kind"], 0) + 1
        ex_rows = self.conn.execute(
            """SELECT e.extraction_status AS s, COUNT(*) AS c
               FROM extractions e JOIN files f ON f.id = e.file_id
               WHERE f.task_id = ? GROUP BY e.extraction_status""",
            (task_id,),
        ).fetchall()
        for r in ex_rows:
            by_extraction[r["s"]] = r["c"]
        prof = self.conn.execute(
            """SELECT COUNT(*) AS total,
                      COALESCE(SUM(CASE WHEN p.needs_review = 1 THEN 1 ELSE 0 END), 0) AS needs_review
               FROM profiles p JOIN files f ON f.id = p.file_id WHERE f.task_id = ?""",
            (task_id,),
        ).fetchone()
        calls = self.llm_call_stats(task_id)
        return {
            "files_total": len(files),
            "by_status": by_status,
            "by_kind": by_kind,
            "by_extraction": by_extraction,
            "profiles": int(prof["total"]),
            "profiles_needs_review": int(prof["needs_review"]),
            "llm": calls,
        }
