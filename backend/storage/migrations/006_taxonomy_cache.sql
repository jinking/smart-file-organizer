-- P2 cache: reuse an LLM taxonomy draft when the exact same P02 input is sent
-- again (same clusters / representative profiles / goal / prompt / model).
-- Additive only: one new table, no existing data touched.
--   digest        = sha256 of the canonical P02 payload + prompt/model/schema
--   taxonomy_json = the validated, server-normalised taxonomy draft
CREATE TABLE IF NOT EXISTS taxonomy_cache (
    digest TEXT PRIMARY KEY,
    taxonomy_json TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    schema_version TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
