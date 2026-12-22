-- P2 classification, review, naming and OperationPlan draft schema.
-- Every table is task-scoped; taxonomies and plans are immutable versions
-- (new rows, never in-place edits).

CREATE TABLE IF NOT EXISTS taxonomies (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'DRAFT', -- DRAFT | CONFIRMED | SUPERSEDED
    primary_dimension TEXT NOT NULL,
    rationale TEXT NOT NULL,
    taxonomy_json TEXT NOT NULL,
    input_digest TEXT NOT NULL DEFAULT '',
    validation_json TEXT NOT NULL DEFAULT '{}',
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    schema_version TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    confirmed_at TEXT,
    UNIQUE (task_id, version)
);
CREATE INDEX IF NOT EXISTS idx_taxonomies_task ON taxonomies(task_id, version);

CREATE TABLE IF NOT EXISTS decisions (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    taxonomy_id TEXT NOT NULL REFERENCES taxonomies(id) ON DELETE CASCADE,
    taxonomy_version INTEGER NOT NULL,
    file_id TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    category_id TEXT,
    candidates_json TEXT NOT NULL DEFAULT '[]',
    rationale TEXT NOT NULL DEFAULT '',
    evidence_refs_json TEXT NOT NULL DEFAULT '[]',
    needs_review INTEGER NOT NULL DEFAULT 0,
    review_reasons_json TEXT NOT NULL DEFAULT '[]',
    review_state TEXT NOT NULL DEFAULT 'NEEDS_REVIEW', -- PROPOSED | NEEDS_REVIEW | USER_CONFIRMED | SKIPPED
    source TEXT NOT NULL DEFAULT 'RULE', -- RULE | MODEL | SYSTEM
    server_fields_json TEXT NOT NULL DEFAULT '{}',
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (taxonomy_id, file_id)
);
CREATE INDEX IF NOT EXISTS idx_decisions_task ON decisions(task_id, taxonomy_id);

CREATE TABLE IF NOT EXISTS naming_policies (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    templates_json TEXT NOT NULL,
    separator TEXT NOT NULL DEFAULT '_',
    fallback_rules_json TEXT NOT NULL DEFAULT '{}',
    limits_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    UNIQUE (task_id, version)
);

CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    taxonomy_id TEXT,
    subject_id TEXT NOT NULL,
    action TEXT NOT NULL,
    before_json TEXT NOT NULL DEFAULT '{}',
    after_json TEXT NOT NULL DEFAULT '{}',
    actor TEXT NOT NULL DEFAULT 'local-user',
    revision INTEGER NOT NULL,
    timestamp TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_reviews_task ON reviews(task_id);

CREATE TABLE IF NOT EXISTS plans (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    taxonomy_version INTEGER NOT NULL,
    naming_version INTEGER NOT NULL,
    plan_json TEXT NOT NULL,
    digest TEXT NOT NULL,
    validation_status TEXT NOT NULL DEFAULT 'DRAFT',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_plans_task ON plans(task_id, created_at);
