"""Repository layer: all SQL lives here. No file-system access outside SQLite."""
from __future__ import annotations

import json
import threading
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
        # One SQLite connection per thread: analysis workers run in a thread
        # pool and must not share a sqlite3 connection (check_same_thread).
        self._local = threading.local()
        self.applied_migrations = migrate(self.conn)

    @property
    def conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = connect(self.db_path)
            self._local.conn = conn
        return conn

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:  # pragma: no cover - defensive
                pass
            self._local.conn = None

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

    def list_tasks(self, limit: int = 200) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM tasks ORDER BY created_at DESC, rowid DESC LIMIT ?", (int(limit),)
        ).fetchall()
        return [dict(r) for r in rows]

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
        return self._profile_row(row)

    def get_profiles(self, file_ids: list[str]) -> dict[str, dict[str, Any] | None]:
        """Batch profile fetch for view builders (avoids one query per file)."""
        out: dict[str, dict[str, Any] | None] = {fid: None for fid in file_ids}
        ids = list(dict.fromkeys(file_ids))
        # SQLite has a parameter limit; chunk to stay well below it.
        for start in range(0, len(ids), 500):
            chunk = ids[start : start + 500]
            rows = self.conn.execute(
                f"SELECT * FROM profiles WHERE file_id IN ({','.join('?' for _ in chunk)})", chunk
            ).fetchall()
            for r in rows:
                out[r["file_id"]] = self._profile_row(r)
        return out

    @staticmethod
    def _profile_row(row: Any) -> dict[str, Any]:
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
    def get_taxonomy_cache(self, digest: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM taxonomy_cache WHERE digest = ?", (digest,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        return {
            "digest": d["digest"],
            "taxonomy": json.loads(d["taxonomy_json"]),
            "model": d["model"],
            "prompt_version": d["prompt_version"],
            "schema_version": d["schema_version"],
            "created_at": d["created_at"],
        }

    def put_taxonomy_cache(
        self,
        digest: str,
        taxonomy: dict[str, Any],
        *,
        model: str,
        prompt_version: str,
        schema_version: str,
    ) -> None:
        self.conn.execute(
            """INSERT INTO taxonomy_cache (digest, taxonomy_json, model, prompt_version, schema_version, created_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(digest) DO UPDATE SET
                 taxonomy_json=excluded.taxonomy_json,
                 model=excluded.model,
                 prompt_version=excluded.prompt_version,
                 schema_version=excluded.schema_version,
                 created_at=excluded.created_at""",
            (digest, json.dumps(taxonomy, ensure_ascii=False), model, prompt_version, schema_version, utc_now()),
        )
        self.conn.commit()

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

    # ------------------------------------------------------------- P2 helpers
    def bump_task_revision(self, task_id: str, phase: str | None = None) -> int:
        """Increment the task revision for any change that affects the plan."""
        now = utc_now()
        if phase is not None:
            self.conn.execute(
                "UPDATE tasks SET revision = revision + 1, phase = ?, updated_at = ? WHERE id = ?",
                (phase, now, task_id),
            )
        else:
            self.conn.execute(
                "UPDATE tasks SET revision = revision + 1, updated_at = ? WHERE id = ?", (now, task_id)
            )
        self.conn.commit()
        row = self.conn.execute("SELECT revision FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return int(row["revision"]) if row else 0

    def set_task_phase(self, task_id: str, phase: str) -> None:
        self.conn.execute(
            "UPDATE tasks SET phase = ?, updated_at = ? WHERE id = ?", (phase, utc_now(), task_id)
        )
        self.conn.commit()

    # ------------------------------------------------------------- taxonomies
    def save_taxonomy(
        self,
        *,
        taxonomy_id: str,
        task_id: str,
        version: int,
        status: str,
        taxonomy: dict[str, Any],
        input_digest: str = "",
        validation: dict[str, Any] | None = None,
        model: str = "",
        prompt_version: str = "",
        schema_version: str = "",
    ) -> dict[str, Any]:
        now = utc_now()
        self.conn.execute(
            """INSERT INTO taxonomies (id, task_id, version, status, primary_dimension, rationale,
                                       taxonomy_json, input_digest, validation_json, model,
                                       prompt_version, schema_version, created_at, confirmed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                taxonomy_id,
                task_id,
                version,
                status,
                taxonomy.get("primary_dimension", ""),
                taxonomy.get("rationale", ""),
                json.dumps(taxonomy, ensure_ascii=False),
                input_digest,
                json.dumps(validation or {}, ensure_ascii=False),
                model,
                prompt_version,
                schema_version,
                now,
                now if status == "CONFIRMED" else None,
            ),
        )
        self.conn.commit()
        return self.get_taxonomy(taxonomy_id)  # type: ignore[return-value]

    def _taxonomy_row(self, row: Any) -> dict[str, Any] | None:
        d = _row(row)
        if d is None:
            return None
        return {
            "id": d["id"],
            "task_id": d["task_id"],
            "version": d["version"],
            "status": d["status"],
            "primary_dimension": d["primary_dimension"],
            "rationale": d["rationale"],
            "taxonomy": json.loads(d["taxonomy_json"]),
            "input_digest": d["input_digest"],
            "validation": json.loads(d["validation_json"]),
            "model": d["model"],
            "prompt_version": d["prompt_version"],
            "schema_version": d["schema_version"],
            "created_at": d["created_at"],
            "confirmed_at": d["confirmed_at"],
        }

    def get_taxonomy(self, taxonomy_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM taxonomies WHERE id = ?", (taxonomy_id,)).fetchone()
        return self._taxonomy_row(row)

    def get_taxonomy_version(self, task_id: str, version: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM taxonomies WHERE task_id = ? AND version = ?", (task_id, version)
        ).fetchone()
        return self._taxonomy_row(row)

    def latest_taxonomy(self, task_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM taxonomies WHERE task_id = ? ORDER BY version DESC LIMIT 1", (task_id,)
        ).fetchone()
        return self._taxonomy_row(row)

    def confirmed_taxonomy(self, task_id: str) -> dict[str, Any] | None:
        latest = self.latest_taxonomy(task_id)
        if latest is not None and latest["status"] == "CONFIRMED":
            return latest
        return None

    def list_taxonomies(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM taxonomies WHERE task_id = ? ORDER BY version", (task_id,)
        ).fetchall()
        return [self._taxonomy_row(r) for r in rows]  # type: ignore[misc]

    def supersede_taxonomies(self, task_id: str, *, keep_version: int | None = None) -> None:
        sql = "UPDATE taxonomies SET status = 'SUPERSEDED' WHERE task_id = ? AND status != 'SUPERSEDED'"
        params: list[Any] = [task_id]
        if keep_version is not None:
            sql += " AND version != ?"
            params.append(keep_version)
        self.conn.execute(sql, params)
        self.conn.commit()

    def confirm_taxonomy_row(self, taxonomy_id: str) -> None:
        self.conn.execute(
            "UPDATE taxonomies SET status = 'CONFIRMED', confirmed_at = ? WHERE id = ?",
            (utc_now(), taxonomy_id),
        )
        self.conn.commit()

    # --------------------------------------------------------------- decisions
    def upsert_decision(self, decision: dict[str, Any]) -> None:
        now = utc_now()
        self.conn.execute(
            """INSERT INTO decisions (id, task_id, taxonomy_id, taxonomy_version, file_id, category_id,
                                       candidates_json, rationale, evidence_refs_json, needs_review,
                                       review_reasons_json, review_state, source, server_fields_json,
                                       model, prompt_version, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(taxonomy_id, file_id) DO UPDATE SET
                 category_id=excluded.category_id,
                 candidates_json=excluded.candidates_json,
                 rationale=excluded.rationale,
                 evidence_refs_json=excluded.evidence_refs_json,
                 needs_review=excluded.needs_review,
                 review_reasons_json=excluded.review_reasons_json,
                 review_state=excluded.review_state,
                 source=excluded.source,
                 server_fields_json=excluded.server_fields_json,
                 model=excluded.model,
                 prompt_version=excluded.prompt_version,
                 updated_at=excluded.updated_at""",
            (
                decision.get("id") or new_id(),
                decision["task_id"],
                decision["taxonomy_id"],
                decision["taxonomy_version"],
                decision["file_id"],
                decision.get("category_id"),
                json.dumps(decision.get("candidates", []), ensure_ascii=False),
                decision.get("rationale", ""),
                json.dumps(decision.get("evidence_refs", []), ensure_ascii=False),
                1 if decision.get("needs_review") else 0,
                json.dumps(decision.get("review_reasons", []), ensure_ascii=False),
                decision.get("review_state", "NEEDS_REVIEW"),
                decision.get("source", "RULE"),
                json.dumps(decision.get("server_fields", {}), ensure_ascii=False),
                decision.get("model", ""),
                decision.get("prompt_version", ""),
                now,
                now,
            ),
        )
        self.conn.commit()

    def _decision_row(self, row: Any) -> dict[str, Any] | None:
        d = _row(row)
        if d is None:
            return None
        return {
            "id": d["id"],
            "task_id": d["task_id"],
            "taxonomy_id": d["taxonomy_id"],
            "taxonomy_version": d["taxonomy_version"],
            "file_id": d["file_id"],
            "category_id": d["category_id"],
            "candidates": json.loads(d["candidates_json"]),
            "rationale": d["rationale"],
            "evidence_refs": json.loads(d["evidence_refs_json"]),
            "needs_review": bool(d["needs_review"]),
            "review_reasons": json.loads(d["review_reasons_json"]),
            "review_state": d["review_state"],
            "source": d["source"],
            "server_fields": json.loads(d["server_fields_json"]),
            "model": d["model"],
            "prompt_version": d["prompt_version"],
            "created_at": d["created_at"],
            "updated_at": d["updated_at"],
        }

    def get_decision(self, taxonomy_id: str, file_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM decisions WHERE taxonomy_id = ? AND file_id = ?", (taxonomy_id, file_id)
        ).fetchone()
        return self._decision_row(row)

    def list_decisions(self, task_id: str, taxonomy_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM decisions WHERE task_id = ? AND taxonomy_id = ? ORDER BY file_id",
            (task_id, taxonomy_id),
        ).fetchall()
        return [self._decision_row(r) for r in rows]  # type: ignore[misc]

    # ---------------------------------------------------------- naming policies
    def _naming_row(self, row: Any) -> dict[str, Any] | None:
        d = _row(row)
        if d is None:
            return None
        return {
            "id": d["id"],
            "task_id": d["task_id"],
            "version": d["version"],
            "templates": json.loads(d["templates_json"]),
            "separator": d["separator"],
            "fallback_rules": json.loads(d["fallback_rules_json"]),
            "limits": json.loads(d["limits_json"]),
            "created_at": d["created_at"],
        }

    def save_naming_policy(self, policy: dict[str, Any]) -> dict[str, Any]:
        self.conn.execute(
            """INSERT INTO naming_policies (id, task_id, version, templates_json, separator,
                                             fallback_rules_json, limits_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                policy.get("id") or new_id(),
                policy["task_id"],
                policy["version"],
                json.dumps(policy["templates"], ensure_ascii=False),
                policy["separator"],
                json.dumps(policy.get("fallback_rules", {}), ensure_ascii=False),
                json.dumps(policy.get("limits", {}), ensure_ascii=False),
                utc_now(),
            ),
        )
        self.conn.commit()
        return self.get_naming_policy(policy["task_id"], policy["version"])  # type: ignore[return-value]

    def get_naming_policy(self, task_id: str, version: int) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM naming_policies WHERE task_id = ? AND version = ?", (task_id, version)
        ).fetchone()
        return self._naming_row(row)

    def latest_naming_policy(self, task_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM naming_policies WHERE task_id = ? ORDER BY version DESC LIMIT 1", (task_id,)
        ).fetchone()
        return self._naming_row(row)

    # ------------------------------------------------------------------ reviews
    def add_review(
        self,
        *,
        task_id: str,
        taxonomy_id: str | None,
        subject_id: str,
        action: str,
        before: dict[str, Any],
        after: dict[str, Any],
        actor: str,
        revision: int,
    ) -> str:
        review_id = new_id()
        self.conn.execute(
            """INSERT INTO reviews (id, task_id, taxonomy_id, subject_id, action, before_json,
                                    after_json, actor, revision, timestamp)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                review_id,
                task_id,
                taxonomy_id,
                subject_id,
                action,
                json.dumps(before, ensure_ascii=False),
                json.dumps(after, ensure_ascii=False),
                actor,
                revision,
                utc_now(),
            ),
        )
        self.conn.commit()
        return review_id

    def list_reviews(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM reviews WHERE task_id = ? ORDER BY timestamp, rowid", (task_id,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            out.append(
                {
                    "id": d["id"],
                    "task_id": d["task_id"],
                    "taxonomy_id": d["taxonomy_id"],
                    "subject_id": d["subject_id"],
                    "action": d["action"],
                    "before": json.loads(d["before_json"]),
                    "after": json.loads(d["after_json"]),
                    "actor": d["actor"],
                    "revision": d["revision"],
                    "timestamp": d["timestamp"],
                }
            )
        return out

    # -------------------------------------------------------------------- plans
    def insert_plan(self, plan: dict[str, Any]) -> None:
        self.conn.execute(
            """INSERT INTO plans (id, task_id, revision, taxonomy_version, naming_version,
                                  plan_json, digest, validation_status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                plan["plan_id"],
                plan["task_id"],
                plan["revision"],
                plan["taxonomy_version"],
                plan["naming_version"],
                json.dumps(plan, ensure_ascii=False),
                plan["digest"],
                plan["validation_status"],
                utc_now(),
            ),
        )
        self.conn.commit()

    def _plan_row(self, row: Any) -> dict[str, Any] | None:
        d = _row(row)
        if d is None:
            return None
        return {
            "id": d["id"],
            "task_id": d["task_id"],
            "revision": d["revision"],
            "taxonomy_version": d["taxonomy_version"],
            "naming_version": d["naming_version"],
            "plan": json.loads(d["plan_json"]),
            "plan_json": d["plan_json"],
            "digest": d["digest"],
            "validation_status": d["validation_status"],
            "created_at": d["created_at"],
        }

    def get_plan(self, plan_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM plans WHERE id = ?", (plan_id,)).fetchone()
        return self._plan_row(row)

    def list_plans(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM plans WHERE task_id = ? ORDER BY created_at, rowid", (task_id,)
        ).fetchall()
        return [self._plan_row(r) for r in rows]  # type: ignore[misc]

    def latest_plan(self, task_id: str) -> dict[str, Any] | None:
        rows = self.list_plans(task_id)
        return rows[-1] if rows else None

    # ---------------------------------------------------------- P3 approvals
    def _approval_row(self, row: Any) -> dict[str, Any] | None:
        d = _row(row)
        return d

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        return self._approval_row(
            self.conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
        )

    def get_approval_by_plan(self, plan_id: str) -> dict[str, Any] | None:
        return self._approval_row(
            self.conn.execute("SELECT * FROM approvals WHERE plan_id = ?", (plan_id,)).fetchone()
        )

    def list_approvals(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM approvals WHERE task_id = ? ORDER BY confirmed_at, rowid", (task_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def claim_execution(
        self,
        *,
        approval: dict[str, Any],
        execution: dict[str, Any],
        items: list[dict[str, Any]],
        audit: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically create approval (already consumed by this execution), execution and items.

        Single-use guarantee: an approval row is unique per plan_id and the whole
        claim runs under BEGIN IMMEDIATE, so concurrent confirm requests cannot
        create two executions. Raises ValueError("PLAN_ALREADY_APPROVED:<id>")
        when an approval for the plan already exists.
        """
        conn = self.conn
        conn.commit()  # make sure no implicit transaction is open
        conn.execute("BEGIN IMMEDIATE")
        try:
            existing = conn.execute(
                "SELECT id, consumed_by_execution_id FROM approvals WHERE plan_id = ?",
                (approval["plan_id"],),
            ).fetchone()
            if existing is not None:
                raise ValueError(f"PLAN_ALREADY_APPROVED:{existing['consumed_by_execution_id'] or ''}")
            conn.execute(
                """INSERT INTO approvals (id, task_id, plan_id, revision, digest, session_id, actor,
                                           channel, confirmed_at, consumed_at, consumed_by_execution_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    approval["id"],
                    approval["task_id"],
                    approval["plan_id"],
                    approval["revision"],
                    approval["digest"],
                    approval["session_id"],
                    approval.get("actor", "local-user"),
                    approval.get("channel", "fixed_ui"),
                    approval["confirmed_at"],
                    approval.get("consumed_at"),
                    approval.get("consumed_by_execution_id"),
                ),
            )
            conn.execute(
                """INSERT INTO executions (id, task_id, plan_id, approval_id, state, outcome, error,
                                            recovery_required, cancel_requested, files_total, copy_total,
                                            skip_total, bytes_planned, bytes_written, started_at,
                                            finished_at, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    execution["id"],
                    execution["task_id"],
                    execution["plan_id"],
                    execution["approval_id"],
                    execution["state"],
                    execution.get("outcome"),
                    execution.get("error"),
                    1 if execution.get("recovery_required") else 0,
                    1 if execution.get("cancel_requested") else 0,
                    execution.get("files_total", 0),
                    execution.get("copy_total", 0),
                    execution.get("skip_total", 0),
                    execution.get("bytes_planned", 0),
                    execution.get("bytes_written", 0),
                    execution.get("started_at"),
                    execution.get("finished_at"),
                    execution["created_at"],
                    execution["updated_at"],
                ),
            )
            conn.executemany(
                """INSERT INTO execution_items (id, execution_id, plan_id, seq, file_id, source_rel,
                                                target_rel, operation, skip_reason, expected_sha256,
                                                size, state, error, actual_sha256, bytes_written,
                                                temp_ref, owned_output_ref, published_at, verified_at,
                                                created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        it["id"],
                        it["execution_id"],
                        it["plan_id"],
                        it["seq"],
                        it["file_id"],
                        it["source_rel"],
                        it.get("target_rel"),
                        it["operation"],
                        it.get("skip_reason"),
                        it.get("expected_sha256"),
                        int(it.get("size") or 0),
                        it["state"],
                        it.get("error"),
                        it.get("actual_sha256"),
                        int(it.get("bytes_written") or 0),
                        it.get("temp_ref"),
                        it.get("owned_output_ref"),
                        it.get("published_at"),
                        it.get("verified_at"),
                        it["created_at"],
                        it["updated_at"],
                    )
                    for it in items
                ],
            )
            if audit is not None:
                conn.execute(
                    """INSERT INTO reviews (id, task_id, taxonomy_id, subject_id, action, before_json,
                                            after_json, actor, revision, timestamp)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        new_id(),
                        audit["task_id"],
                        audit.get("taxonomy_id"),
                        audit["subject_id"],
                        audit["action"],
                        json.dumps(audit.get("before", {}), ensure_ascii=False),
                        json.dumps(audit.get("after", {}), ensure_ascii=False),
                        audit.get("actor", "local-user"),
                        audit["revision"],
                        audit["timestamp"],
                    ),
                )
            conn.execute(
                "UPDATE tasks SET phase = 'ORGANIZE', state = 'EXECUTING', updated_at = ? WHERE id = ?",
                (execution["updated_at"], execution["task_id"]),
            )
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return self.get_execution(execution["id"])  # type: ignore[return-value]

    # --------------------------------------------------------- P3 executions
    def _execution_row(self, row: Any) -> dict[str, Any] | None:
        d = _row(row)
        if d is not None:
            d["recovery_required"] = bool(d.get("recovery_required"))
            d["cancel_requested"] = bool(d.get("cancel_requested"))
        return d

    def get_execution(self, execution_id: str) -> dict[str, Any] | None:
        return self._execution_row(
            self.conn.execute("SELECT * FROM executions WHERE id = ?", (execution_id,)).fetchone()
        )

    def get_execution_by_plan(self, plan_id: str) -> dict[str, Any] | None:
        return self._execution_row(
            self.conn.execute("SELECT * FROM executions WHERE plan_id = ?", (plan_id,)).fetchone()
        )

    def list_executions(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM executions WHERE task_id = ? ORDER BY created_at, rowid", (task_id,)
        ).fetchall()
        return [self._execution_row(r) for r in rows]  # type: ignore[misc]

    def latest_execution(self, task_id: str) -> dict[str, Any] | None:
        rows = self.list_executions(task_id)
        return rows[-1] if rows else None

    def update_execution(self, execution_id: str, **fields: Any) -> None:
        if not fields:
            return
        if "recovery_required" in fields:
            fields["recovery_required"] = 1 if fields["recovery_required"] else 0
        if "cancel_requested" in fields:
            fields["cancel_requested"] = 1 if fields["cancel_requested"] else 0
        fields["updated_at"] = utc_now()
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE executions SET {cols} WHERE id = ?", [*fields.values(), execution_id])
        self.conn.commit()

    def request_cancel_execution(self, execution_id: str) -> None:
        self.conn.execute(
            "UPDATE executions SET cancel_requested = 1, updated_at = ? WHERE id = ?",
            (utc_now(), execution_id),
        )
        self.conn.commit()

    def cancel_execution_requested(self, execution_id: str) -> bool:
        row = self.conn.execute(
            "SELECT cancel_requested FROM executions WHERE id = ?", (execution_id,)
        ).fetchone()
        return bool(row and row["cancel_requested"])

    def _exec_item_row(self, row: Any) -> dict[str, Any] | None:
        return _row(row)

    def list_execution_items(self, execution_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM execution_items WHERE execution_id = ? ORDER BY seq", (execution_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_execution_item(self, execution_id: str, file_id: str) -> dict[str, Any] | None:
        return self._exec_item_row(
            self.conn.execute(
                "SELECT * FROM execution_items WHERE execution_id = ? AND file_id = ?",
                (execution_id, file_id),
            ).fetchone()
        )

    def update_execution_item(self, item_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = utc_now()
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE execution_items SET {cols} WHERE id = ?", [*fields.values(), item_id])
        self.conn.commit()

    # --------------------------------------------------- relations / validation
    def replace_file_relations(self, task_id: str, taxonomy_version: int, relations: list[dict[str, Any]]) -> int:
        """Replace all discovered relations for a task atomically (app DB only)."""
        self.conn.execute("DELETE FROM file_relations WHERE task_id = ?", (task_id,))
        for rel in relations:
            self.conn.execute(
                """INSERT OR REPLACE INTO file_relations
                   (id, task_id, taxonomy_version, relation_type, file_a, file_b, fingerprint,
                    summary, evidence_json, detail_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    rel["id"],
                    task_id,
                    int(taxonomy_version),
                    rel["relation_type"],
                    rel["file_a"],
                    rel["file_b"],
                    rel["fingerprint"],
                    rel.get("summary") or "",
                    json.dumps(rel.get("evidence") or [], ensure_ascii=False),
                    json.dumps(rel.get("detail") or {}, ensure_ascii=False),
                    rel.get("created_at") or utc_now(),
                ),
            )
        self.conn.commit()
        return len(relations)

    def list_file_relations(self, task_id: str, file_id: str | None = None) -> list[dict[str, Any]]:
        if file_id:
            rows = self.conn.execute(
                "SELECT * FROM file_relations WHERE task_id = ? AND (file_a = ? OR file_b = ?) ORDER BY relation_type, file_a, file_b",
                (task_id, file_id, file_id),
            ).fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM file_relations WHERE task_id = ? ORDER BY relation_type, file_a, file_b",
                (task_id,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            out.append(
                {
                    "id": d["id"],
                    "task_id": d["task_id"],
                    "taxonomy_version": d["taxonomy_version"],
                    "relation_type": d["relation_type"],
                    "file_a": d["file_a"],
                    "file_b": d["file_b"],
                    "files": [d["file_a"], d["file_b"]],
                    "fingerprint": d["fingerprint"],
                    "summary": d["summary"],
                    "evidence": json.loads(d["evidence_json"] or "[]"),
                    "detail": json.loads(d["detail_json"] or "{}"),
                    "created_at": d["created_at"],
                }
            )
        return out

    def save_global_validation(self, task_id: str, taxonomy_id: str, payload: dict[str, Any], taxonomy_version: int = 0) -> str:
        vid = new_id()
        self.conn.execute(
            """INSERT INTO global_validations (id, task_id, taxonomy_id, taxonomy_version, payload_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (vid, task_id, taxonomy_id, int(taxonomy_version), json.dumps(payload, ensure_ascii=False), utc_now()),
        )
        self.conn.commit()
        return vid

    def latest_global_validation(self, task_id: str) -> dict[str, Any] | None:
        row = self.conn.execute(
            "SELECT * FROM global_validations WHERE task_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
            (task_id,),
        ).fetchone()
        if row is None:
            return None
        d = dict(row)
        return {
            "id": d["id"],
            "task_id": d["task_id"],
            "taxonomy_id": d["taxonomy_id"],
            "taxonomy_version": d["taxonomy_version"],
            "payload": json.loads(d["payload_json"] or "{}"),
            "created_at": d["created_at"],
        }

    # ------------------------------------------- relations freshness (P1 fix)
    def mark_relations_dirty(self, task_id: str) -> None:
        """Invalidate stored relations + global validation for a task.

        Called whenever a write changes their inputs (classification decisions,
        confirmed taxonomy, profiles).  Reads never compute or write on their
        own: they only recompute once when the flag is set.  DELETE + flag in a
        single commit so a crash in between cannot leave stale rows marked clean.
        """
        self.conn.execute("DELETE FROM file_relations WHERE task_id = ?", (task_id,))
        self.conn.execute("DELETE FROM global_validations WHERE task_id = ?", (task_id,))
        self.conn.execute("UPDATE tasks SET relations_dirty = 1 WHERE id = ?", (task_id,))
        self.conn.commit()

    def relations_dirty(self, task_id: str) -> bool:
        row = self.conn.execute("SELECT relations_dirty FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return bool(row and row["relations_dirty"])

    def clear_relations_dirty(self, task_id: str) -> None:
        self.conn.execute("UPDATE tasks SET relations_dirty = 0 WHERE id = ?", (task_id,))
        self.conn.commit()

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
