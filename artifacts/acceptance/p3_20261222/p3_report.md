# P3 验收报告（p3_20261222，合成夹具 + 真实文件系统执行）

- 结论：**PASS**
- 时间：2026-12-22T07:24:35+00:00
- 授权方式：测试专用会话夹具（`LocalSessionStore`，回环 Origin `http://127.0.0.1:8765`）经真实网关 `confirm_and_start`；生产 CLI 无确认/执行命令
- 分析阶段使用确定性进程内 provider（不调用远程 LLM/OCR）；执行阶段为真实文件系统操作（隔离临时目录）

## 检查项

| 检查 | 结果 | 摘要 |
|---|---|---|
| pre_confirmation_readonly | PASS | `{"bad_csrf": "CSRF_INVALID", "bad_origin": "ORIGIN_REJECTED", "no_confirm": "APPROVAL_REQUIRED", "no_exec": "EXECUTION_NOT_FOUND", "target_exists": false}` |
| approval_bound_and_single_use_pending | PASS | `{"execution_id": "a550ddca6ad541cda7ad2a2319669aba", "approval_id": "e9d4c8707ac94948a9d0db7240e22cc3", "channel": "fixed_ui", "target_exists": false}` |
| full_copy_verified_and_closed | PASS | `{"counts": {"files_total": 7, "copy_planned": 5, "skip_total": 2, "verified": 5, "failed": 0, "not_run": 0, "recovery_required": 0, "cleaned": 0, "in_flight": 0, "closed": true, "skip_by_reason": {"PACKAGE_DIRECTORY": 1, "USER_SKIPPED": 1}}, "bytes_planned": 37392, "bytes_written": 37392, "copy_item` |
| source_unchanged_and_target_only_new_files | PASS | `{"source_snapshot_equal": true, "siblings": ["appdata", "dataset", "dataset_organized"]}` |
| replay_rejected_single_execution | PASS | `{"replay": "APPROVAL_CONSUMED", "rerun": "INVALID_EXECUTION_STATE", "executions": 1}` |
| cli_readonly_report | PASS | `{"execution_report_rc": 0, "plan_show_rc": 0, "verified": 5}` |
| t20_no_operation_no_target_dir | PASS | `{"plan_copy_count": 0, "state": "COMPLETED", "outcome": "NO_OPERATION", "skip_by_reason": {"USER_SKIPPED": 1}, "target_exists": false}` |
| t17_crash_reconcile_no_auto_resume | PASS | `{"crash_state": "EXECUTING", "published_after_crash": ["其他资料/说明文档_项目启动会纪要.txt"], "auto_resume": "RECOVERY_REQUIRED", "reconciled_state": "PARTIAL", "counts": {"files_total": 3, "copy_planned": 3, "skip_total": 0, "verified": 1, "failed": 0, "not_run": 2, "recovery_required": 0, "cleaned": 0, "in_fli` |
| t17_remaining_plan_reconfirmed_and_completed | PASS | `{"remaining_copy": 2, "remaining_skip": {"ALREADY_VERIFIED": 1}, "new_target": "/Users/huangjinjin/WorkBuddy/spaces/2026_12_22_11-45-07/smart-file-organizer-v1/artifacts/acceptance/p3_20261222/tmp/run_20261222_152426/recovery/dataset_organized_2", "second_state": "COMPLETED", "second_verified": 2, "` |
| sec06_source_changed_same_size_same_mtime_stops | PASS | `{"state": "FAILED", "error": "SOURCE_CHANGED: source digest/size changed since the plan was built: 合同/设备采购合同.docx", "target_exists": false, "task_state": "STALE"}` |

## 场景摘要

### full_copy

```json
{
  "checks": [
    "pre_confirmation_readonly",
    "approval_bound_and_single_use_pending",
    "full_copy_verified_and_closed",
    "source_unchanged_and_target_only_new_files",
    "replay_rejected_single_execution",
    "cli_readonly_report"
  ],
  "all_pass": true
}
```

### noop

```json
{
  "checks": [
    "t20_no_operation_no_target_dir"
  ],
  "all_pass": true
}
```

### recovery

```json
{
  "checks": [
    "t17_crash_reconcile_no_auto_resume",
    "t17_remaining_plan_reconfirmed_and_completed"
  ],
  "all_pass": true
}
```

### tamper

```json
{
  "checks": [
    "sec06_source_changed_same_size_same_mtime_stops"
  ],
  "all_pass": true
}
```

## 已知限制

- 合成夹具、进程内 provider；不是盲测或真实文件质量验收（P5）。
- 真实可视化确认按钮与浏览器 E2E 属 P4；P3 仅验证网关与执行内核的服务端授权/单次消费语义。
- 执行报告中的“原件保留”仅基于对计划 COPY 源文件的重新哈希，不能排除外部进程修改。
- 未测试断电/磁盘满等 OS 级故障，使用故障注入钩子模拟崩溃与 `OSError(ENOSPC)`。
