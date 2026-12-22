# 10｜P3 安全执行内核验收记录

日期：2026-12-22 · 范围：P3（不可变 OperationPlan 确认 → ApprovalRecord 单次消费 → COPY-only 执行 → 不覆盖发布 → 校验 → 取消 → 崩溃对账与剩余计划 → 报告）
结论：**PASS**（后端可测部分：自动化测试 31 项 + 验收脚本 10/10 检查项；T-15/17/20 与 SEC-01—16 中后端可测部分通过。真实可视化确认按钮、HTTP 会话/CSRF 层与浏览器 E2E 属 P4，本阶段以测试专用会话夹具走真实网关代码路径验证）

## 1. 实际环境与锁定参数

| 项 | 值 |
|---|---|
| 代码基线 | 真实验收运行于 P3 工作树（HEAD `5e6ffec`，P3 未提交）；提交哈希见 `git log` 首条 |
| 平台 | macOS x86_64，Python 3.12.13；路径安全原语 `backend/security/safe_fs.py`（ctypes libc `openat/mkdirat/unlinkat/linkat`，逐级 `O_NOFOLLOW`） |
| 数据库迁移 | `003_p3.sql`：`approvals`（`plan_id UNIQUE`）、`executions`（`plan_id UNIQUE`）、`execution_items`（`(execution_id, file_id)` 唯一） |
| 会话参数 | `LocalSessionStore(ttl_s=3600)`；仅 `channel=fixed_ui` 可建会话；仅回环 `http://127.0.0.1\|localhost\|[::1][:port]`；CSRF 常量时间比较 |
| 执行参数 | 分块 1 MiB；临时文件 `target_root/.sfo-tmp-<execution16>-<file16>.part`（独占创建 0644，fsync 后校验再发布）；发布 `linkat`（目标存在即 `EEXIST`）+ `unlinkat` 临时名 |
| 目标根 | 必须不存在；父目录存在且可写；不得与源目录/应用数据目录相等、嵌套或链接重叠；仅在确认且重新校验后 `mkdirat` 排他创建 |
| 错误码 | `APPROVAL_REQUIRED`、`APPROVAL_STALE`、`APPROVAL_CONSUMED`、`REVISION_CONFLICT`、`UNRESOLVED_REVIEW`、`TARGET_EXISTS`、`PATH_OUT_OF_SCOPE`、`INSUFFICIENT_SPACE`、`SOURCE_CHANGED`、`INVALID_SCHEMA`、`INVALID_EXECUTION_STATE`、`RECOVERY_REQUIRED`、`IO_ERROR:<ERRNO>`、`VERIFY_FAILED` |

## 2. 实现清单

| 模块 | 说明 |
|---|---|
| `backend/storage/migrations/003_p3.sql` | `approvals`、`executions`、`execution_items` 及索引 |
| `backend/storage/repository.py` | `claim_execution`（`BEGIN IMMEDIATE` 内原子写入 approval+execution+items+审计+任务状态，重复审批抛 `PLAN_ALREADY_APPROVED`）；approval/execution/item 查询与更新；执行取消标记；`busy_timeout=5000` |
| `backend/security/safe_fs.py` | 新增 `create_dir_exclusive`（严格 `mkdirat`，已存在即 `TargetExistsError`）、`unlink_beneath`、`hash_file_beneath`、`_mkdirat_strict` |
| `backend/security/session.py` | `LocalSessionStore` / `LocalSession`：回环 Origin 规范化、固定 UI 通道、TTL、CSRF 校验、撤销 |
| `backend/execution/errors.py` | `ExecutionError(code, message, details)` |
| `backend/execution/approval.py` | 唯一网关 `confirm_and_start`：校验会话/CSRF/Origin/显式确认 → 计划最新性/修订/摘要/评审完成/目标只读预检/空间 → 原子创建已消费的 approval + execution + items |
| `backend/execution/executor.py` | `run_execution`（授权校验、只读重验、排他建根、流式复制、临时校验、不覆盖发布、发布后校验、取消/失败停止）、`reconcile_execution`、`remaining_plan`、`cleanup_outputs`、`execution_report` |
| `backend/domain/models.py` | `TaskState` 增加 `PLAN_READY / EXECUTING / COMPLETED / PARTIAL / FAILED / STALE` |
| `backend/cli/main.py` | 仅新增只读 `executions`、`execution-report`；无 `organize/execute/confirm/approve/run/cleanup` 子命令，`--yes/--force/--auto-approve` 均被 argparse 拒绝 |
| `tests/p3/` | 31 项测试：`test_approval.py`（6）、`test_executor.py`（6）、`test_security.py`（10）、`test_recovery.py`（9，含 7 个参数化用例） |
| `scripts/p3_verify.py` | 隔离临时目录真实验收：全量复制、无操作、崩溃恢复、源篡改四场景 |

## 3. 关键行为与决策（P3 锁定）

1. **唯一授权入口**：只有 `confirm_and_start` 能创建 `ApprovalRecord` 与 `Execution`；必须同时满足：`confirmation is True`、会话有效且未过期、会话通道为 `fixed_ui`、CSRF 一致、Origin 与会话绑定且为回环地址。生产 CLI 无任何确认/执行/清理命令；测试夹具只创建临时目录与测试会话，不绕过网关。
2. **确认与消费原子化**：`BEGIN IMMEDIATE` 单事务内写入 approval（`consumed_at`/`consumed_by_execution_id` 即已绑定本次 execution）、execution、全部 items、`APPROVAL_CONFIRMED` 审计并把任务置为 `EXECUTING`。`approvals.plan_id UNIQUE` + `executions.plan_id UNIQUE` + 事务内重复检查，保证并发/双击/重放至多产生一个执行；重复确认返回 `APPROVAL_CONSUMED` 并携带原 `execution_id`。
3. **确认前置校验**：Schema、提供 revision 与计划 revision 一致（否则 `REVISION_CONFLICT`）、计划仍为该任务最新计划、任务 revision 未变化、重新计算的 canonical digest 与冻结摘要一致（否则 `APPROVAL_STALE`）、计划状态必须 `DRAFT`（`INVALID`→`UNRESOLVED_REVIEW`）、评审完成、源根一致、目标只读预检（存在→`TARGET_EXISTS`；嵌套/应用数据/父目录缺失→`PATH_OUT_OF_SCOPE`）、剩余空间足够。确认阶段不创建目标目录。
4. **执行器授权绑定**：`run_execution` 重新校验 approval 存在、已消费、`consumed_by_execution_id == execution_id`、通道为 `fixed_ui`、未撤销、plan/task/revision/digest 与冻结计划一致且冻结计划内容重新计算的摘要一致；否则 `APPROVAL_REQUIRED` / `APPROVAL_STALE`，不写任何文件。
5. **执行前只读重验**：建目标根之前重新对每个 COPY 源做 `normalize_relpath` + 不跟随符号链接的流式 SHA-256/大小比对，并重跑目标预检；任一不符立即失败（`SOURCE_CHANGED` 时任务置 `STALE`），**不创建目标根**。取消标记若在开写前出现，直接 `CANCELLED`，不建目标根。
6. **COPY only 与源只读**：源只以 `O_RDONLY|O_NOFOLLOW` 打开；复制过程对源只做 `read/fstat`，无任何写/改/移/删路径；`SOURCE_CHANGED` 检测覆盖：开写前摘要变化、复制中 `fstat`（size/mtime_ns/ino/dev）变化、读取字节摘要/长度与计划不符。
7. **不覆盖发布**：内容先写入目标根内独占临时文件 → fsync → 重新读取临时文件校验摘要 → `linkat` 原子发布（目标存在即 `EEXIST`→`TARGET_EXISTS`，不覆盖任何已有文件）→ `unlinkat` 临时名 → 重新读取已发布文件校验摘要 → `VERIFIED`。每步落库日志：`PENDING → COPYING → TEMP_WRITTEN → PUBLISHED → VERIFIED`（失败为 `FAILED`/`NOT_RUN`/`CANCELLED`/`RECOVERY_REQUIRED`，SKIP 为 `SKIPPED`）。
8. **失败即停**：任一安全冲突或 IO 失败停止后续复制，剩余项 `NOT_RUN`，已完成结果保留；状态 `PARTIAL`（已有 VERIFIED）或 `FAILED`（零 VERIFIED）；仅清理本次创建的未发布临时文件。
9. **恢复不自动续跑**：`reconcile_execution` 仅做只读对账（可清理本次拥有的未发布临时文件）：`TEMP_WRITTEN/PUBLISHED` 且目标存在、摘要与计划一致的输出按日志认领为 `VERIFIED`（不重写）；目标缺失/摘要不符/路径不安全 → `RECOVERY_REQUIRED`，不删除不覆盖；`COPYING/TEMP_WRITTEN` 且目标不存在的清理自有临时文件并置 `NOT_RUN`。`run_execution` 对 `EXECUTING` 抛 `RECOVERY_REQUIRED`，对终态抛 `INVALID_EXECUTION_STATE`。
10. **剩余计划重新确认**：`remaining_plan` 生成新冻结 DRAFT：已 `VERIFIED` 的项 `SKIP/ALREADY_VERIFIED`，失败或需恢复的项 `SKIP/PREVIOUS_ATTEMPT_UNRESOLVED`（使计划 `INVALID`，阻止确认），未执行项 `COPY`；目标为新且不存在的目录（默认下一个空闲同级名，不复用已有输出根）；需重新走 `confirm_and_start`。
11. **显式清理**：`cleanup_outputs` 需显式确认 + 有效会话；只遍历本执行 `VERIFIED` 且记录为自有输出的条目，目标摘要与计划不一致（被修改）→ 拒绝并保留，仅删除未修改的自有副本；非递归、不接受任意路径；不暴露于 CLI。
12. **报告闭合**：`execution_report` 输出逐项状态、计数闭合（`copy_planned == verified+failed+not_run+recovery_required+cleaned+in_flight`）、计划/实际字节、耗时、审批绑定、源完整性（对 COPY 源重新哈希）、输出完整性（对 VERIFIED 目标重新哈希）；不包含任何文件正文或密钥。

## 4. 验收结果

### 4.1 自动化测试（本地，不联网）

命令：`.venv/bin/python -m pytest -q` → **164 passed, 4 deselected**（exit 0；其中 `tests/p3` **31 passed**）
证据：`artifacts/acceptance/p3_20261222/test_results_default.txt`、`test_results_p3.txt`

| 测试 ID | 覆盖 | 测试用例 | 结果 |
|---|---|---|---|
| T-15 | 全量 COPY：源目录快照不变、副本 SHA 一致、无临时残留、报告闭合；重名/Unicode 目标 | `tests/p3/test_executor.py::test_t15_full_copy_originals_unchanged_and_report_closed`、`test_t15_duplicate_content_and_unicode_names_both_copied` | PASS |
| T-17 | 取消（开写前/项间）、保留已校验项、剩余计划新确认、崩溃后不自动续跑、对账与恢复 | `test_executor.py::test_cancel_*`、`tests/p3/test_recovery.py`（9 项） | PASS |
| T-20 | 零 COPY 计划 → `COMPLETED/NO_OPERATION`，不建目标根；部分失败计数闭合 | `test_executor.py::test_t20_no_operation_plan_completes_without_creating_target`、`tests/p3/test_recovery.py::test_crash_then_tampered_target_*` | PASS |
| SEC-01 | CLI 只读命令不改变源/目标；无 `organize/execute/--yes` 等绕过 | `test_executor.py::test_cli_is_read_only_and_has_no_execute_shortcuts` | PASS |
| SEC-02 | 无会话/错 CSRF/非回环 Origin/未显式确认/过期会话/非固定 UI 通道均拒绝，零写入 | `tests/p3/test_approval.py::test_confirm_requires_valid_session_csrf_origin_and_explicit_confirmation` | PASS |
| SEC-03 | 伪造 approval/计划额外字段/模型通道/无审批执行均拒绝 | `tests/p3/test_security.py::test_sec03_forged_approval_or_non_ui_channel_cannot_execute` | PASS |
| SEC-04 | 改 digest/revision/评审后旧计划过期、非最新计划、INVALID 计划拒绝 | `tests/p3/test_approval.py::test_confirm_rejects_stale_plan_digest_revision_and_invalid_plans` | PASS |
| SEC-05 | 单次消费、重复确认返回原执行、4 线程并发确认仅 1 个执行 | `test_confirm_is_single_use_and_second_confirm_returns_consumed`、`test_concurrent_confirm_starts_at_most_one_execution` | PASS |
| SEC-06 | 同大小同 mtime 内容变化（开写前摘要）、复制中 `fstat` 变化、字节不符 → 停止且不发布 | `test_security.py::test_sec06_*`（2 项） | PASS |
| SEC-07 | `../`、绝对路径、混合分隔、源穿越 → `PATH_OUT_OF_SCOPE`，不越界 | `test_sec07_traversal_and_absolute_paths_are_rejected` | PASS |
| SEC-08 | 源被替换为符号链接、目标目录组件被替换为符号链接 → 拒绝，不跟随不越界 | `test_sec08_symlink_source_or_target_component_is_rejected` | PASS |
| SEC-09 | 目标文件已存在/竞态出现目标根 → `TARGET_EXISTS`，不覆盖，外来文件保留 | `test_sec09_existing_destination_is_never_overwritten` | PASS |
| SEC-10 | `ENOSPC` 注入、源不可读 `EACCES` → 停止、清理自有临时文件、源不变 | `test_sec10_io_failure_stops_and_reports_without_touching_source` | PASS |
| SEC-11 | 崩溃点：开写前/临时写完/发布前/发布后（日志前）/发布后（日志后）/校验后；目标被篡改；日志称已发布但目标缺失；QUEUED 中断 | `tests/p3/test_recovery.py`（9 项） | PASS |
| SEC-12 | 清理需确认+会话；已修改副本拒绝并保留；非本次/外部文件不动 | `test_sec12_cleanup_refuses_modified_and_non_owned_copies` | PASS |
| SEC-13/15 | 含注入文本/二进制内容按字节原样复制、不执行不解析、报告不含正文；`ENOSPC` 见 SEC-10 | `test_sec13_15_content_is_opaque_and_report_leaks_no_file_text` | PASS |
| SEC-16 | 仅回环 Origin；跨域/非法 Origin/错误端口/`0.0.0.0` 拒绝（HTTP 层在 P4） | `test_sec16_loopback_only_origins` + `test_approval.py` | PASS |

### 4.2 真实验收脚本（`scripts/p3_verify.py --run-id p3_20261222`）

结论：**PASS**（10/10 检查项）。证据：`artifacts/acceptance/p3_20261222/`（`p3_report.{json,md}`、`plan_full_copy.json`、`execution_report_full_copy.json`、`execution_report_recovery.json`、`evidence_summary.json`、`test_results_*.txt`）；日志 `artifacts/acceptance/p3_20261222_live.log`。

- 数据集：合成夹具 4 个场景（全量复制 7 对象、无操作 1 对象、崩溃恢复 3 对象、源篡改 1 对象），均为真实文件与真实文件系统操作，位于 `artifacts/acceptance/p3_20261222/tmp/`（已 gitignore）。
- 分析步骤用确定性进程内 provider（不调用远程 LLM/OCR）；授权用测试专用 `LocalSessionStore` 会话经真实网关 `confirm_and_start`。

| 检查 | 结果 | 关键数据 |
|---|---|---|
| pre_confirmation_readonly | PASS | 错 CSRF→`CSRF_INVALID`、非回环 Origin→`ORIGIN_REJECTED`、未显式确认→`APPROVAL_REQUIRED`、未知执行→`EXECUTION_NOT_FOUND`；approvals/executions 为空、目标不存在、源快照一致 |
| approval_bound_and_single_use_pending | PASS | `QUEUED`；approval 已绑定本次 execution、channel=`fixed_ui`；确认后目标目录仍不存在；任务 `EXECUTING` |
| full_copy_verified_and_closed | PASS | 7 对象：COPY 5 / SKIP 2（`PACKAGE_DIRECTORY` 1、`USER_SKIPPED` 1）；verified 5、failed 0、not_run 0、closed=true；bytes 37,392 = 计划字节；5 个副本 SHA-256 全等于计划；无 `.sfo-tmp-*` 残留；输出/源完整性均通过 |
| source_unchanged_and_target_only_new_files | PASS | 源快照逐文件（SHA/大小/mtime/符号链接）一致；同级仅新增 `dataset_organized` |
| replay_rejected_single_execution | PASS | 再次确认→`APPROVAL_CONSUMED`；重跑执行→`INVALID_EXECUTION_STATE`；executions=1、approvals=1；输出未增加 |
| cli_readonly_report | PASS | `execution-report --json` rc=0（verified=5）、`plan-show --json` rc=0；源/目标快照不变 |
| t20_no_operation_no_target_dir | PASS | 零 COPY 的 DRAFT 计划确认执行后 `COMPLETED / NO_OPERATION`，closed=true，目标目录未创建，源不变，无新增同级目录 |
| t17_crash_reconcile_no_auto_resume | PASS | 首项发布后模拟断电：执行停在 `EXECUTING`、目标仅 1 个文件；再次 `run_execution`→`RECOVERY_REQUIRED`；对账后 `PARTIAL/INTERRUPTED`，verified 1 / not_run 2，closed=true，源不变 |
| t17_remaining_plan_reconfirmed_and_completed | PASS | 对账幂等；剩余计划 DRAFT：COPY 2 + `ALREADY_VERIFIED` 1，新目标 `dataset_organized_2`；重新确认执行 → `COMPLETED`，verified 2；两个输出根合计 3 个唯一文件，源不变 |
| sec06_source_changed_same_size_same_mtime_stops | PASS | 同大小同 mtime 改写源 → `FAILED / SOURCE_CHANGED`，零复制、目标未创建、任务 `STALE`、源保持被改后内容（未被我方触碰） |

全量复制计划关键值：`plan_id=f12fa18205144e27aa88d97db28f620c`，`revision=6`，`validation_status=DRAFT`，`digest=29e3935fede0954a6c240470a2eb8b7f33cb4ef3b92b901f9ccc47f12f3dfcf7`；命名示例：`合同/设备采购合同.docx → 合同/医疗设备采购合同_HT-2026-001.docx`、`检测报告/超声诊断仪检测报告.txt → 检测报告/产品检测报告.txt`、`资质/营业执照.txt → 企业资质/营业执照.txt`。

## 5. 已知限制

- **P3 不提供真实确认入口**：固定可视化按钮与 HTTP 会话/CSRF/Origin 中间件属 P4；P3 的 `LocalSessionStore` 是服务端会话原语，验收脚本/测试用其构造测试会话走真实网关代码，生产 CLI 无法确认或执行。
- **合成夹具**：验收为合成数据 + 进程内 provider；真实文件质量与盲测属 P5。
- **恢复需显式触发**：`reconcile_execution`/`remaining_plan` 目前由调用方（P4 启动/接口）触发，P3 无后台任务队列；`QUEUED` 中断按失败处理，不自动开始。
- **剩余计划使用新目标根**：为保持“目标根必须不存在”的 V1 规则，剩余项复制到新目录（默认 `<源>_organized` 的下一个空闲名），不复用已有输出根；已校验输出保留在原目标根。
- **故障注入替代 OS 级断电**：崩溃用 `SimulatedCrash` 在日志节点抛出，`ENOSPC` 用注入 `OSError`；未做真实拔电/磁盘写满实验。
- **清理不删除空目录**：`cleanup_outputs` 只删除未修改的自有副本文件，不递归删目录。
- **原件保留结论边界**：报告只声明对计划 COPY 源文件重新哈希一致，不声称能证明外部进程未修改源。

## 6. 下一步

进入 P4（固定可视化工作台，MVP 必需）：FastAPI 同源回环服务 + React/TypeScript 三栏审核界面、分类树编辑、批量确认、命名规则、完整整理预览、固定「确认并开始整理」按钮（接入 `confirm_and_start`）、执行进度与报告；真实浏览器 E2E 覆盖 T-13/14/15/17 与 SEC-01—16 全部条目。等待用户确认后开始。
