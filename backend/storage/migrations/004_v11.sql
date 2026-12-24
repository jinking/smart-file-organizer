-- V1.1: evidence-backed cross-file relations and global classification validation.
-- Additive only: existing tables and data are untouched; rollback drops these
-- two tables (see docs/14_V1_1_DATABASE_MIGRATION.md).

CREATE TABLE IF NOT EXISTS file_relations (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    taxonomy_version INTEGER NOT NULL DEFAULT 0,
    relation_type TEXT NOT NULL,
    file_a TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    file_b TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    detail_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE (task_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS idx_file_relations_task ON file_relations(task_id);
CREATE INDEX IF NOT EXISTS idx_file_relations_a ON file_relations(file_a);
CREATE INDEX IF NOT EXISTS idx_file_relations_b ON file_relations(file_b);

CREATE TABLE IF NOT EXISTS global_validations (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    taxonomy_id TEXT NOT NULL DEFAULT '',
    taxonomy_version INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_global_validations_task ON global_validations(task_id, created_at);
