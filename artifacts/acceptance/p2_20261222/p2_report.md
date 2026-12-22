# P2 验收报告（p2_20261222，合成开发集 + 真实模型）

- 结论：**PASS**
- 模型：MiniMax-M3.1-Flash @ https://api.minimaxi.com/v1
- 数据集：18 个合成对象（开发集，非盲测；真值仅用于开发集对照，不用于调参）
- git commit：99f05389e8acdc1c52234c14cda96c895f4be00b
- 聚类阈值：0.62；规则基线阈值：score≥0.15、margin≥0.12
- Embedding 默认启用：False（远程状态：NOT_RUN / EMBEDDING_DISABLED）

## 检查项

| 检查 | 结果 | 摘要 |
|---|---|---|
| analysis_ready | PASS | `{"state": "REVIEW_READY", "by_status": {"SKIPPED": 1, "PROFILED": 15, "ERROR": 1, "EXCLUDED": 1}, "counts": {"files_total": 18, "by_status": {"SKIPPED": 1, "PROFILED": 15, "ERROR": 1, "EXCLUDED": 1}, "by_kind": {"package_dir": 1, "file": 16, "symlink": 1}, "by_extraction": {"FAILED": 1, "METADATA_ON` |
| taxonomy_contract | PASS | `{"version": 3, "categories": 7, "primary_dimension": "文档类型", "schema_errors": [], "business_errors": [], "corrections": [], "model": "MiniMax-M3.1-Flash", "prompt_version": "P02_taxonomy@85ed0b18c98d", "phase": "REVIEW", "unresolved_file_ids": ["45f1d21e1a4340579670b1e2eed46785", "6916c80424694a01b7` |
| taxonomy_confirm_idempotent | PASS | `{"taxonomy_status": "CONFIRMED", "revision_after_confirm": 33, "already_confirmed_second": true}` |
| labels_and_clusters_cover_all | PASS | `{"clustering_method": "structured-cosine-average-v1", "coverage": {"total": 15, "in_clusters": 10, "isolated": 5, "unclustered": 0}, "cluster_count": 2, "label_normalization_changes": 3, "profiled_files": 15, "unavailable_files": 3}` |
| decision_contract_all_files | PASS | `{"decisions": 18, "scanned_files": 18, "by_review_state": {"PROPOSED": 10, "SKIPPED": 2, "NEEDS_REVIEW": 6}, "by_source": {"RULE": 12, "SYSTEM": 3, "MODEL": 3}, "run": {"rule": 12, "model": 3, "model_sent": 3, "model_failed": 0, "system": 3, "kept_user": 0}}` |
| review_batch_and_exceptions | PASS | `{"proposed_before": 10, "batch_result": {"task_id": "1c7e1d16b1d44d3b9a796d82f28c3bb2", "confirmed": 10, "noop_already_confirmed": 0, "revision": 37}, "exceptions_before": 6, "content_exceptions_needing_explicit_choice": 2, "explicit_set_category_used": true, "resolution_log": [{"relative_path": "合同` |
| naming_and_plan_draft | PASS | `{"plan_id": "af6879d7363149f987bd98a2dca37e54", "digest": "e00db0109e98ca45e64f19ea6895378b3a65f7a98b1a7849033c9369bb6ced65", "validation_status": "DRAFT", "outcome": "PARTIAL", "expected_outcome": "PARTIAL", "files_total": 18, "copy_count": 12, "skip_count": 6, "skip_by_reason": {"PACKAGE_DIRECTORY` |
| preview_read_only_no_side_effects | PASS | `{"source_unchanged": true, "siblings_unchanged": true, "target_root": "/Users/huangjinjin/WorkBuddy/spaces/2026_12_22_11-45-07/smart-file-organizer-v1/artifacts/acceptance/p2_20261222/tmp/dataset_organized", "target_exists": false, "cli_plan_show_rc": 0, "cli_digest_match": true}` |
| embedding_gate_default_disabled | PASS | `{"enabled": false, "remote_status": {"status": "NOT_RUN", "reason": "EMBEDDING_DISABLED"}, "decision": {"embedding_enabled_default": false, "remote_reason": "EMBEDDING_DISABLED", "structured_pairwise_f1": 0.5854, "local_hash_pairwise_f1": 0.5854, "structured_purity_classified": 0.7, "local_hash_puri` |

## 分类树

- primary_dimension：文档类型
- rationale：默认以文档类型为一级维度，合并采购合同同义标签。会议纪要与采购公告仅由簇级标签提示存在，暂无单文件对应证据，代表留空；5个未画像簇成员、3个仅元数据孤立文件和3个不可用文件列入待复核。若改按产品、主体或采购阶段检索，可在补齐映射后重分。

- 产品检测报告 (`doc.product_test_report`)
- 会议纪要 (`doc.meeting_minutes`)
- 医疗器械经营许可证 (`doc.medical_device_operating_license`)
- 维保服务合同 (`doc.maintenance_contract`)
- 营业执照 (`doc.business_license`)
- 采购公告 (`doc.procurement_announcement`)
- 采购合同 (`doc.purchase_contract`)

## 逐文件映射（模型分类 + 审核后）

| 源路径 | 真值组 | 类别 | 审核状态 | 来源 | 审核原因 | 证据引用 |
|---|---|---|---|---|---|---|
| Demo.app | package | - | SKIPPED | SYSTEM | NOT_CLASSIFIED:PACKAGE_DIRECTORY | - |
| 会议纪要/周例会纪要.txt | meeting_minutes | 会议纪要 | USER_CONFIRMED | RULE | - | title,s1,original_name,document_type,domain,business_purpose,topics,entities.organizations |
| 会议纪要/项目启动会纪要.txt | meeting_minutes | 会议纪要 | USER_CONFIRMED | RULE | - | title,original_name,document_type,s1,summary,domain,business_purpose,topics |
| 合同/维保服务合同.txt | contract | 维保服务合同 | USER_CONFIRMED | RULE | - | title,s1,document_type,domain,business_purpose,entities.organizations,entities.products,dates.expiry_date |
| 合同/设备采购合同.docx | contract | 采购合同 | USER_CONFIRMED | RULE | - | title,s1,document_type,domain,business_purpose,s4,summary,s3 |
| 合同/设备采购合同.pdf | contract | 采购合同 | USER_CONFIRMED | RULE | - | title,s1,document_type,identifiers.contract_number,s2,entities.organizations,s3,s4 |
| 坏件/broken.docx | broken | - | SKIPPED | SYSTEM | - | - |
| 归档/资料.zip | other | - | SKIPPED | MODEL | - | title,document_type,summary |
| 扫描件/扫描合同.pdf | contract | 采购合同 | USER_CONFIRMED | RULE | - | title,s1,document_type,domain,business_purpose,entities.projects,entities.products,entities.models |
| 旧版/legacy_zh.doc | contract | - | SKIPPED | MODEL | - | evidence[0],evidence[1],evidence[2] |
| 未知/blob.xyz | unknown | - | SKIPPED | MODEL | - | title,document_type |
| 检测报告/监护仪检测报告.txt | test_report | 产品检测报告 | USER_CONFIRMED | RULE | - | document_type,original_name,business_purpose,s1,relative_path,entities.organizations,entities.products,entities.models |
| 检测报告/超声诊断仪检测报告.txt | test_report | 产品检测报告 | USER_CONFIRMED | RULE | - | title,s1,summary,document_type,domain,entities.organizations,entities.products,entities.models |
| 资质/医疗器械经营许可证.txt | qualification | 医疗器械经营许可证 | USER_CONFIRMED | RULE | - | title,s1,document_type,original_name,entities.organizations,entities.persons,business_purpose,dates.issue_date |
| 资质/营业执照.txt | qualification | 营业执照 | USER_CONFIRMED | RULE | - | title,s1,original_name,document_type,domain,relative_path,summary,business_purpose |
| 采购/招标公告.txt | procurement | 采购公告 | USER_CONFIRMED | RULE | - | title,s1,document_type,original_name,domain,relative_path,business_purpose,entities.organizations |
| 重复/设备采购合同副本.docx | contract | 采购合同 | USER_CONFIRMED | RULE | - | title,s1,document_type,domain,identifiers.contract_number,s2,entities.organizations,s3 |
| 链接.txt | symlink | - | SKIPPED | SYSTEM | NOT_CLASSIFIED:SYMLINK | - |

## 命名对照

| 源路径 | 原名 | 目标相对路径 | 模板 | 使用字段 | 回退 | 冲突改名 |
|---|---|---|---|---|---|---|
| 会议纪要/周例会纪要.txt | 周例会纪要.txt | 会议纪要/2026-12-08_会议纪要_周例会纪要.txt | meeting_minutes | date,document_type,title | False | 否 |
| 会议纪要/项目启动会纪要.txt | 项目启动会纪要.txt | 会议纪要/2026-12-01_会议纪要_项目启动会纪要.txt | meeting_minutes | date,document_type,title | False | 否 |
| 合同/维保服务合同.txt | 维保服务合同.txt | 维保服务合同/维保服务合同_北京星河科技有限公司_HT-2026-002.txt | contract | document_type,organization,document_number | False | 否 |
| 合同/设备采购合同.docx | 设备采购合同.docx | 采购合同/采购合同_北京星河科技有限公司_HT-2026-001.docx | contract | document_type,organization,document_number | False | 否 |
| 合同/设备采购合同.pdf | 设备采购合同.pdf | 采购合同/设备采购合同_北京星河科技有限公司_HT-2026-001.pdf | contract | document_type,organization,document_number | False | 否 |
| 扫描件/扫描合同.pdf | 扫描合同.pdf | 采购合同/采购合同_HT-2026-001.pdf | contract | document_type,document_number | False | 否 |
| 检测报告/监护仪检测报告.txt | 监护仪检测报告.txt | 产品检测报告/2026-11-18_产品检测报告_PM-200.txt | test_report | date,document_type,product_model | False | 否 |
| 检测报告/超声诊断仪检测报告.txt | 超声诊断仪检测报告.txt | 产品检测报告/2026-11-05_产品检测报告_XH-9000.txt | test_report | date,document_type,product_model | False | 否 |
| 资质/医疗器械经营许可证.txt | 医疗器械经营许可证.txt | 医疗器械经营许可证/上海明远医疗设备有限公司_医疗器械经营许可证.txt | qualification | organization,document_type | False | 否 |
| 资质/营业执照.txt | 营业执照.txt | 营业执照/北京星河科技有限公司_营业执照.txt | qualification | organization,document_type | False | 否 |
| 采购/招标公告.txt | 招标公告.txt | 采购公告/公开招标公告_公开招标公告.txt | document | document_type,title | False | 否 |
| 重复/设备采购合同副本.docx | 设备采购合同副本.docx | 采购合同/采购合同_北京星河科技有限公司_HT-2026-001_02.docx | contract | document_type,organization,document_number | False | 是（采购合同_北京星河科技有限公司_HT-2026-001_02.docx） |

## 指标（分类对照：仅规则基线 vs 规则+模型）

分母：12 个内容可解析主组文件（status=PROFILED、profile.basis≠METADATA、真值属于 5 个主组）；元数据类主组文件 1 个（旧版/legacy_zh.doc）单列，不计入该分母

| 方案 | 建议覆盖率 | 审核前自动归类准确率（PROPOSED 正确/分母） | 审核前 PROPOSED 数 | 待审（分母内） | 建议正确（含待审建议） |
|---|---|---|---|---|---|
| rule_only | 1.0 | 0.8333 | 10 | 2 | 10 / 12 |
| model_assisted | 1.0 | 0.8333 | 10 | 2 | 10 / 12 |

审核后（普通项批量确认 + 异常显式 set_category/skip）：确认正确 12/12 = 1.0

说明：类别→真值组的映射按类别名称关键词自动完成（映射表见 `p2_report.json` 各方案 `per_file`），可能低估或高估语义准确率。

## 指标（聚类对照：结构化特征 vs 本地哈希 Embedding vs 远程 Embedding）

| 方案 | pairwise precision | pairwise recall | pairwise F1 | purity（已归类项） | 覆盖 |
|---|---|---|---|---|---|
| structured | 0.4138 | 1.0 | 0.5854 | 0.7 | {"total": 15, "in_clusters": 10, "isolated": 5, "unclustered": 0} |
| local_hash | 0.4138 | 1.0 | 0.5854 | 0.7 | {"total": 15, "in_clusters": 10, "isolated": 5, "unclustered": 0} |

远程 Embedding：NOT_RUN / EMBEDDING_DISABLED（未配置模型且默认 enabled=false，需明确同意后才会运行）

Embedding 决策：**KEEP_EMBEDDING_DISABLED** — {"embedding_enabled_default": false, "remote_reason": "EMBEDDING_DISABLED", "structured_pairwise_f1": 0.5854, "local_hash_pairwise_f1": 0.5854, "structured_purity_classified": 0.7, "local_hash_purity_classified": 0.7, "decision": "KEEP_EMBEDDING_DISABLED"}

## 错误与异常分析

- 非 PROFILED 文件：`{"Demo.app": {"status": "SKIPPED", "error": null, "skip_reason": "PACKAGE_DIRECTORY"}, "坏件/broken.docx": {"status": "ERROR", "error": "EXTRACT_FAILED:EXTRACTOR_ERROR:FileConversionException:File conversion failed after 1 attempts:\n - DocxConverter threw BadZipFile with message: File is not a zip file\n", "skip_reason": null}, "链接.txt": {"status": "EXCLUDED", "error": null, "skip_reason": "SYMLINK"}}`
- 审核前 NEEDS_REVIEW：`[{"relative_path": "合同/设备采购合同.docx", "review_reasons": ["NAME_COLLISION"], "category_id": "doc.purchase_contract"}, {"relative_path": "坏件/broken.docx", "review_reasons": ["PARSE_FAILED"], "category_id": null}, {"relative_path": "归档/资料.zip", "review_reasons": ["仅有压缩包名称、文件类型和概要，没有内部文件清单、标题或正文，无法核验分类条件。", "候选规则命中内容为泛化词，不能证明检测报告、会议纪要或采购公告属性。", "压缩包内容可能包含多个异质文档，当前无法确定整体主类别或主要文档类型。", "METADATA_ONLY_INFERENCE", "NO_RELIABLE_CATEGORY"], "category_id": null}, {"relative_path": "旧版/legacy_zh.doc", "review_reasons": ["缺少可读取的正文、页面预览或内容提取结果。", "现有元数据及通用文件名无法识别文档具体业务属性。", "候选匹配未提供各纳入规则所需的实质内容，现有证据不足以确认或排除相应类别。", "METADATA_ONLY_INFERENCE", "NO_RELIABLE_CATEGORY"], "category_id": null}, {"relative_path": "未知/blob.xyz", "review_reasons": ["文件类型检测结果为 unknown，且没有可分析正文。", "原始标题“blob.xyz”不包含可识别的文档类型或业务语义。", "候选评分依赖通用词，未提供满足任一类别纳入规则的具体证据。", "METADATA_ONLY_INFERENCE", "LOW_EVIDENCE", "NO_RELIABLE_CATEGORY"], "category_id": null}, {"relative_path": "重复/设备采购合同副本.docx", "review_reasons": ["NAME_COLLISION"], "category_id": "doc.purchase_contract"}]`
- 模型失败：`[]`
- 证据引用被丢弃：`[]`
- 规则与模型分歧：`[{"relative_path": "归档/资料.zip", "rule_category": "doc.product_test_report", "rule_state": "NEEDS_REVIEW", "model_category": null, "model_state": "NEEDS_REVIEW"}, {"relative_path": "旧版/legacy_zh.doc", "rule_category": "doc.product_test_report", "rule_state": "NEEDS_REVIEW", "model_category": null, "model_state": "NEEDS_REVIEW"}, {"relative_path": "未知/blob.xyz", "rule_category": "doc.product_test_report", "rule_state": "NEEDS_REVIEW", "model_category": null, "model_state": "NEEDS_REVIEW"}]`
- 元数据类主组文件（不计入主指标分母）：`["旧版/legacy_zh.doc"]`
- 本次脚本调用 LLM 统计：`{"this_invocation": {"since_utc": "2026-12-22T06:08:09+00:00", "by_kind": {"taxonomy": {"calls": 1, "ok": 1, "failed": 0, "prompt_tokens": 4460, "completion_tokens": 4846, "total_tokens": 9306, "latency_s_total": 194.3, "latency_s_max": 194.3}, "classify_file": {"calls": 3, "ok": 3, "failed": 0, "prompt_tokens": 5976, "completion_tokens": 4564, "total_tokens": 10540, "latency_s_total": 46.7, "latency_s_max": 19.7}}, "errors": []}}`

## 已知限制

- 本报告是合成开发集上的对照，不是盲测或真实文件验收（Q-01—10 盲测属 P5）。
- 分类准确率的“类别→真值组”映射基于类别名称关键词，映射表随报告输出，可能低估或高估真实语义准确率。
- 仅执行了分析、审核与计划草稿预览，未创建目标目录、未复制/修改/删除任何源文件（P3 安全执行内核尚未实现）。
