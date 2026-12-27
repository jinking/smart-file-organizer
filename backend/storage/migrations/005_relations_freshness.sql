-- P1 fix: relations / global validation freshness tracking.
-- Additive only (one nullable column on tasks).  No data is rewritten; an
-- existing task keeps its stored relations until something invalidates them,
-- at which point relations_dirty is set to 1 and the next read recomputes
-- (and re-persists) once.  NULL/0 means "stored rows are current".
ALTER TABLE tasks ADD COLUMN relations_dirty INTEGER NOT NULL DEFAULT 0;
