# 14｜V1.1 数据库迁移与回滚说明

版本：V1.1 · 2026-12-23

## 1. 迁移文件

`backend/storage/migrations/004_v11.sql`，前序迁移为 `001_init.sql`、`002_p2.sql`、`003_p3.sql`。

`backend/storage/db.py::migrate()` 按文件名顺序执行未应用的 SQL，并在 `schema_migrations(version, applied_at)` 中记录 `004_v11`。迁移为**纯增量**：不修改、不重命名、不删除任何 V1.0 表或列。

### 新增表

| 表 | 主键 | 关键字段 | 约束与索引 | 用途 |
|---|---|---|---|---|
| `file_relations` | `id` | `task_id`, `taxonomy_version`, `relation_type`, `file_a`, `file_b`, `fingerprint`, `summary`, `evidence_json`, `detail_json`, `created_at` | `UNIQUE(task_id, fingerprint)`；`file_a`/`file_b` 外键 `files(id) ON DELETE CASCADE`；`task_id` 外键 `tasks(id) ON DELETE CASCADE`；索引 `idx_file_relations_task/_a/_b` | 持久化 6 类带证据的跨文件关系 |
| `global_validations` | `id` | `task_id`, `taxonomy_id`, `taxonomy_version`, `payload_json`, `created_at` | `task_id` 外键 `tasks(id) ON DELETE CASCADE`；索引 `idx_global_validations_task(task_id, created_at)` | 持久化全局分类校验结果（含 issue 明细、计数、`single_primary_location`） |

`evidence_json` 保存证据数组，每条证据含 `file_id`、`source`（`TEXT_SEGMENT`/`OCR`/`FILENAME_INFERENCE`/`METADATA`/`USER_CONFIRMATION`）、`quote`、`locator`；`validate_global_classification` 会拒绝无证据关系（`UNSUPPORTED_RELATION`），因此库中每条关系都可追溯。

## 2. 升级步骤

1. 备份数据库文件（SQLite 单文件，例如 `cp organizer.sqlite organizer.sqlite.backup_before_v11`）。
2. 启动应用或调用 `Store(cfg.db_path)`；`migrate()` 自动应用 `004_v11`。
3. 确认迁移记录：

```sql
SELECT version, applied_at FROM schema_migrations WHERE version = '004_v11';
SELECT COUNT(*) FROM file_relations;
SELECT COUNT(*) FROM global_validations;
```

4. 已有任务无需重跑分析即可继续使用；在审核工作台查看关系与全局校验时，`backend/api/service.py::_ensure_relations` 会按需刷新当前任务的关系与校验结果。

## 3. 回滚步骤

如需退回 V1.0 表结构，**在应用停止状态下**执行：

```sql
DROP TABLE IF EXISTS file_relations;
DROP TABLE IF EXISTS global_validations;
DELETE FROM schema_migrations WHERE version = '004_v11';
```

回滚只删除 V1.1 新增的两张表及其迁移记录；`tasks`、`files`、`extractions`、`profiles`、`decisions`、`naming_policies`、`reviews`、`plans`、`approvals`、`executions`、`execution_items` 等 V1.0 核心数据与冻结计划全部保留。重新启动应用后 `migrate()` 可幂等重新应用 `004_v11`。

## 4. 验证

`tests/v11/test_migration_v11.py::test_migration_004_is_additive_and_reapplies_after_rollback` 覆盖：

- `004_v11` 自动应用且两张新表存在；
- V1.0 核心表未受影响；
- `replace_file_relations` 幂等替换、不产生重复；`save_global_validation`/`latest_global_validation` 读写正常；
- 按上述 SQL 回滚后核心任务与文件数据仍在；
- 重开 `Store` 可重新应用迁移，第三次打开不重复执行。

执行结果：`tests/v11` 共 **27 passed**（全量 pytest **238 passed, 4 deselected**）。
