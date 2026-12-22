-- P1 initial schema: tasks, files, extractions, profiles, LLM cache/calls, consents.

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    source_root TEXT NOT NULL,
    target_root TEXT,
    goal TEXT NOT NULL DEFAULT '',
    phase TEXT NOT NULL DEFAULT 'ANALYZE',
    state TEXT NOT NULL DEFAULT 'NEW',
    revision INTEGER NOT NULL DEFAULT 1,
    config_digest TEXT NOT NULL DEFAULT '',
    consent_remote INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    scanned_at TEXT,
    blocked_reason TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS files (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    original_name TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'file',
    detected_type TEXT,
    detected_mime TEXT,
    detected_confidence REAL,
    size INTEGER NOT NULL DEFAULT 0,
    mtime_ns INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT,
    status TEXT NOT NULL DEFAULT 'DISCOVERED',
    skip_reason TEXT,
    error TEXT,
    duplicate_group TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (task_id, relative_path)
);
CREATE INDEX IF NOT EXISTS idx_files_task_status ON files(task_id, status);

CREATE TABLE IF NOT EXISTS extractions (
    file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    extraction_method TEXT NOT NULL,
    extraction_status TEXT NOT NULL,
    segments_json TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    warnings_json TEXT NOT NULL,
    extractor_version TEXT NOT NULL,
    input_digest TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS profiles (
    file_id TEXT PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
    profile_json TEXT NOT NULL,
    raw_response TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    schema_version TEXT NOT NULL DEFAULT '',
    cache_key TEXT NOT NULL DEFAULT '',
    basis TEXT,
    needs_review INTEGER NOT NULL DEFAULT 0,
    review_reasons_json TEXT NOT NULL DEFAULT '[]',
    request_meta_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_cache (
    cache_key TEXT PRIMARY KEY,
    profile_json TEXT NOT NULL,
    raw_response TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    schema_version TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    file_id TEXT REFERENCES files(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    cache_key TEXT NOT NULL DEFAULT '',
    cached INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    total_tokens INTEGER,
    latency_s REAL,
    attempts INTEGER,
    repaired INTEGER,
    error TEXT,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_task ON llm_calls(task_id);

CREATE TABLE IF NOT EXISTS consents (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    scope TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    granted_at TEXT NOT NULL,
    revoked_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_consents_task ON consents(task_id);
