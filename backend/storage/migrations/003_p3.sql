-- P3 execution kernel schema: approvals, executions, execution_items.
-- Plans stay immutable (frozen snapshots); approvals are single-use and bound
-- to plan_id + revision + digest + session. One execution per plan.

CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    plan_id TEXT NOT NULL UNIQUE REFERENCES plans(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    digest TEXT NOT NULL,
    session_id TEXT NOT NULL,
    actor TEXT NOT NULL DEFAULT 'local-user',
    channel TEXT NOT NULL DEFAULT 'fixed_ui',
    confirmed_at TEXT NOT NULL,
    consumed_at TEXT,
    consumed_by_execution_id TEXT,
    revoked_at TEXT,
    revoke_reason TEXT
);
CREATE INDEX IF NOT EXISTS idx_approvals_task ON approvals(task_id, plan_id);

CREATE TABLE IF NOT EXISTS executions (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    plan_id TEXT NOT NULL UNIQUE REFERENCES plans(id) ON DELETE CASCADE,
    approval_id TEXT NOT NULL REFERENCES approvals(id),
    state TEXT NOT NULL,            -- QUEUED | EXECUTING | COMPLETED | PARTIAL | FAILED | CANCELLED
    outcome TEXT,                   -- ALL_COPY | NO_OPERATION | PARTIAL | FAILED | CANCELLED
    error TEXT,
    recovery_required INTEGER NOT NULL DEFAULT 0,
    cancel_requested INTEGER NOT NULL DEFAULT 0,
    files_total INTEGER NOT NULL DEFAULT 0,
    copy_total INTEGER NOT NULL DEFAULT 0,
    skip_total INTEGER NOT NULL DEFAULT 0,
    bytes_planned INTEGER NOT NULL DEFAULT 0,
    bytes_written INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    finished_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_executions_task ON executions(task_id, created_at);

CREATE TABLE IF NOT EXISTS execution_items (
    id TEXT PRIMARY KEY,
    execution_id TEXT NOT NULL REFERENCES executions(id) ON DELETE CASCADE,
    plan_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    file_id TEXT NOT NULL,
    source_rel TEXT NOT NULL,
    target_rel TEXT,
    operation TEXT NOT NULL,        -- COPY | SKIP
    skip_reason TEXT,
    expected_sha256 TEXT,
    size INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL,            -- COPY: PENDING|COPYING|TEMP_WRITTEN|PUBLISHED|VERIFIED|FAILED|CANCELLED|NOT_RUN|RECOVERY_REQUIRED|CLEANED ; SKIP: SKIPPED
    error TEXT,
    actual_sha256 TEXT,
    bytes_written INTEGER NOT NULL DEFAULT 0,
    temp_ref TEXT,
    owned_output_ref TEXT,
    published_at TEXT,
    verified_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (execution_id, file_id)
);
CREATE INDEX IF NOT EXISTS idx_exec_items_exec ON execution_items(execution_id, seq);
