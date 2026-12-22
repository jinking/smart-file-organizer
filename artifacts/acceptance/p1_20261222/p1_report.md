# P1 验收报告（p1_20261222）

- 结论：**PASS**
- 模型：MiniMax-M3.1-Flash @ https://api.minimaxi.com/v1
- 提示词版本：P01_profile=P01_profile@5fd087ba33c9，P02_taxonomy=P02_taxonomy@e32bfb171fe1，P03_classify=P03_classify@d691e3199a3b，P04_supplement=P04_supplement@11b07b168809
- Schema 版本：71d31ab7704c；uv.lock SHA-256：fed8ed8daad3d14c1da4a5118694932013a4124dd75b59654f836bc8f286adba
- git commit：795be6d9723ccb51de3d7c32266f215057bf3cbd

## 检查项

| 检查 | 结果 | 说明 |
|---|---|---|
| source_unchanged | PASS | `{"files": 11, "dirs": 9}` |
| no_target_or_extra_siblings | PASS | `{"siblings": ["data", "dataset", "dataset_changed_path"]}` |
| cache_hit_same_source | PASS | `{"task_b_real_calls": 0, "task_b_cached_calls": 8, "expected_profiles": 8, "task_b_state": "REVIEW_READY"}` |
| cache_miss_changed_path | PASS | `{"task_c_real_calls": 1, "task_c_cached_calls": 0, "cache_key_task_a": "1e98c45b63b3a702fd7da9a18ece6c204d858fe02df44f75b1cf5a6546a94d41", "cache_key_task_c": "3eeec8a2bb0564a1d31516ec57f2def94a153900af5e80a65986df8a9db3a390", "state": "REVIEW_READY"}` |
| scan_coverage | PASS | `{"files_total": 11, "by_kind": {"package_dir": 1, "file": 9, "symlink": 1}, "by_status": {"SKIPPED": 1, "PROFILED": 8, "ERROR": 1, "EXCLUDED": 1}}` |
| extraction_routes | PASS | `{"methods": {"合同/设备采购合同.docx": "markitdown", "合同/设备采购合同.pdf": "markitdown", "坏件/broken.docx": "markitdown", "归档/资料.zip": "metadata", "扫描件/扫描合同.pdf": "paddleocr", "扫描件/扫描图片.png": "paddleocr", "旧版/legacy.doc": "metadata", "未知/blob.xyz": "metadata", "笔记/会议纪要.txt"` |
| profile_contract | PASS | `{"profiles": 8, "needs_review": 8, "llm": {"calls": 8, "cached_calls": 0, "failed_calls": 0, "prompt_tokens": 10603, "completion_tokens": 20493, "total_tokens": 31096, "latency_total_s": 126.56700000000001, "repaired_calls": 0, "real_calls": 8}}` |
| contract_number_extracted | PASS | `{"docx": "HT-2026-001", "scanned_pdf": "HT-2026-001"}` |

## 逐文件结果（任务 A）

| 路径 | 文件状态 | 解析 | 画像 | 标题 | 合同号 | 待审 |
|---|---|---|---|---|---|---|
| Demo.app | SKIPPED | -/- | - | - | - | - |
| 合同/设备采购合同.docx | PROFILED | markitdown/SUCCESS | 有 | 医疗设备采购合同 | HT-2026-001 | True |
| 合同/设备采购合同.pdf | PROFILED | markitdown/SUCCESS | 有 | 设备采购合同 | HT-2026-001 | True |
| 坏件/broken.docx | ERROR | markitdown/FAILED | - | - | - | - |
| 归档/资料.zip | PROFILED | metadata/METADATA_ONLY | 有 | 资料.zip | - | True |
| 扫描件/扫描合同.pdf | PROFILED | paddleocr/SUCCESS | 有 | 医疗设备采购合同 | HT-2026-001 | True |
| 扫描件/扫描图片.png | PROFILED | paddleocr/SUCCESS | 有 | 医疗设备采购合同 | HT-2026-001 | True |
| 旧版/legacy.doc | PROFILED | metadata/METADATA_ONLY | 有 | - | - | True |
| 未知/blob.xyz | PROFILED | metadata/UNKNOWN | 有 | blob.xyz | - | True |
| 笔记/会议纪要.txt | PROFILED | text/SUCCESS | 有 | 医疗设备采购项目启动会会议纪要 | - | True |
| 链接.txt | EXCLUDED | -/- | - | - | - | - |

## 缓存与 LLM 统计

- 任务 A：{"calls": 8, "cached_calls": 0, "failed_calls": 0, "prompt_tokens": 10603, "completion_tokens": 20493, "total_tokens": 31096, "latency_total_s": 126.56700000000001, "repaired_calls": 0, "real_calls": 8}
- 任务 B（同源）：real=0 cached=8
- 任务 C（同内容不同路径）：real=1 cached=0
