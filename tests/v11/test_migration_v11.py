"""V1.1 database migration 004: additive tables, rollback and re-apply."""
from __future__ import annotations

import sqlite3

from backend.storage import Store
from tests.p1.util import make_cfg


def _tables(conn):
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def test_migration_004_is_additive_and_reapplies_after_rollback(tmp_path) -> None:
    cfg = make_cfg(tmp_path)
    store = Store(cfg.db_path)
    assert "004_v11" in store.applied_migrations
    tables = _tables(store.conn)
    assert {"file_relations", "global_validations"} <= tables
    # existing core tables remain untouched
    assert {"tasks", "files", "profiles", "decisions", "plans", "executions"} <= tables
    task = store.create_task(source_root=str(tmp_path), goal="mig", config_digest="x")
    # repository methods round-trip
    rel = {
        "id": "r1", "task_id": task["id"], "relation_type": "same_organization",
        "file_a": "a", "file_b": "b", "fingerprint": "fp1", "summary": "同一企业",
        "evidence": [{"file_id": "a", "source": "TEXT_SEGMENT", "quote": "某公司"}],
        "detail": {"anchor": "某公司", "metrics": {}},
    }
    # file FK requires real files; insert two minimal file rows first
    store.conn.execute("INSERT INTO files (id, task_id, original_name, relative_path, kind, status, size, created_at, updated_at) VALUES ('a', ?, 'a.txt', 'a.txt', 'file', 'PROFILED', 1, 't', 't')", (task["id"],))
    store.conn.execute("INSERT INTO files (id, task_id, original_name, relative_path, kind, status, size, created_at, updated_at) VALUES ('b', ?, 'b.txt', 'b.txt', 'file', 'PROFILED', 1, 't', 't')", (task["id"],))
    store.conn.commit()
    store.replace_file_relations(task["id"], 1, [rel])
    got = store.list_file_relations(task["id"], "a")
    assert len(got) == 1 and got[0]["relation_type"] == "same_organization"
    assert got[0]["evidence"][0]["quote"] == "某公司"
    store.save_global_validation(task["id"], "tax1", {"version": "global-v1", "issues": []}, 1)
    assert store.latest_global_validation(task["id"])["payload"]["version"] == "global-v1"
    # relations are replaced atomically, never duplicated
    store.replace_file_relations(task["id"], 1, [rel])
    assert len(store.list_file_relations(task["id"])) == 1

    # documented rollback: drop only the two V1.1 tables and remove migration record
    rollback = [
        "DROP TABLE IF EXISTS file_relations;",
        "DROP TABLE IF EXISTS global_validations;",
        "DELETE FROM schema_migrations WHERE version = '004_v11';",
    ]
    for sql in rollback:
        store.conn.execute(sql)
    store.conn.commit()
    assert not ({"file_relations", "global_validations"} & _tables(store.conn))
    # core data survives rollback
    assert store.get_task(task["id"])["id"] == task["id"]
    assert {f["id"] for f in store.list_files(task["id"])} == {"a", "b"}

    # reopening re-applies the migration cleanly and is idempotent
    store2 = Store(cfg.db_path)
    assert "004_v11" in store2.applied_migrations
    assert {"file_relations", "global_validations"} <= _tables(store2.conn)
    store3 = Store(cfg.db_path)
    assert "004_v11" not in store3.applied_migrations  # already applied, not re-run
    assert store3.conn.execute("SELECT COUNT(*) FROM schema_migrations WHERE version = '004_v11'").fetchone()[0] == 1
