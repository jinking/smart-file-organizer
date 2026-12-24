# Smart File Organizer V1.1｜专项六验收与最终交付报告

日期：2026-12-23 · 分支：`feat/v1.1-semantic-naming`（基于 `main` `71175e1a9db8ecfacbb9273e64aaa7042eeaf5cb`，已按专项提交 5 个 commit，未推送、未合并）

## 结论摘要（先说结论）

**不能宣称 V1.1 正式通过。** 已完成全部六个专项的代码改造、27 项 V1.1 专项测试、全量 238 项 pytest、5 项真实浏览器 E2E、99 份开发集与 101 份盲测集的 V1.1 回归，以及两套 10 类场景独立测试集；安全与可追溯性指标全过，独立盲测集 v2 九项指标全过。但：

1. 按任务书**全量口径**衡量 P5 dev 99 / blind 101，`key_token_retention`（82.35% / 82.35%）与 `readability_proxy`（63.92% / 66.34%）**未达** 100% / ≥95%。主因是 P5 原始文件名脱敏为 `d####`/`b####` 且证据不足文件按设计保留原名；诊断口径下“生成名”可读性为 93.94% / 98.53%，但这**不是**验收口径，不擅自替换。
2. 独立盲测集 v2 使用**离线确定性 provider/OCR**，虽未参与调优，但**不等同真实模型独立盲测**；任务书要求“未经独立验收，不得宣称 V1.1 正式通过”。
3. 全局分类校验在独立集上产生 `split_related` 告警（v1 116 条 / v2 119 条，P5 dev 0 / blind 2），属于待产品层决策的残余问题。

功能分支已按专项提交 5 个 commit（见第 11 节），未推送、未合并 main、未发布正式版本、未修改生产数据。

---

## 1. 修改前后的架构差异

### 1.1 V1.0 基线（保持不变的部分）

`docs/02_TECHNICAL_ARCHITECTURE.md` 定义的本地单用户架构完整保留：React + TypeScript 固定界面 → FastAPI 本地 API → 扫描/类型识别/四种提取器/画像/LLM/全局分类/审核/计划/固定 UI 确认/仅复制执行器 → SQLite。Analyze 与 Organize 分离；分析、审核、预览只读；只有固定 UI 人工确认后执行 COPY；禁止覆盖、删除、移动原件；执行时校验源 SHA-256、目标路径与输出副本 SHA-256。

### 1.2 V1.1 新增/改造的架构层

```text
V1.0 链路：Scanner → Extractor → Profiler/LLM → Classify → Naming → Plan → Approval → COPY Executor
                                      │            │          │
V1.1 增量：                    ┌───────┴──────┐   │    ┌──────┴───────┐
                          semantics.py    sampler  │  naming.py(7模板+质量评价器)
                          (语义分层/字段来源) (OCR透传) │        │
                                                    └── relations.py
                                                       (6类关系+全局校验)
                                                            │
                                        004_v11.sql: file_relations / global_validations
                                                            │
                          API service/app: evidence_summary / relations / validation
                                                            │
                          Frontend: ReviewPage + FileDetailPanel + PreviewPage(6维筛选)
```

| 层 | V1.0 | V1.1 |
|---|---|---|
| 画像 | `document_type`/`domain` 等混用，metadata-only 易被误读为正文已解析 | 新增 `backend/profiling/semantics.py`，显式拆分 `file_format`、`document_type`、`business_category`，为每个关键字段写 `field_sources`；`file_identity` 对应原始文件名/解析文件名/证据文件 ID；`content_parsed` 与 `METADATA_ONLY` 明确区分 |
| OCR 证据 | `sampler.build_payload` 丢弃 segment `source_method`，OCR 证据被 `OCR_SOURCE_MISMATCH` 拒绝 | 透传 `source_method`，OCR 证据通过 `validate_profile` |
| 命名 | 字段模板拼接，缺语义去重/关键字段保护/质量评价 | `backend/naming/naming.py` 确定性命名：7 套模板、语义字段去重、标题内类型/日期/主体识别、原名优先、关键编号/型号/版本保护、冲突处理、`evaluate_name_quality`；大模型只产结构化字段 |
| 分类 | 单文件分类决策 | 新增 `backend/classification/relations.py`：6 类带证据关系 + `validate_global_classification`；`classify.py` 接线 `refresh_task_relations`；默认每文件仍只有一个主归档位置 |
| 存储 | `001_init`/`002_p2`/`003_p3` | 新增 `004_v11.sql`（纯增量两张表） |
| API | 基础任务/审核/计划接口 | `service.py`/`app.py` 增加 `task_file_rows`、`evidence_summary`、`file_detail`、`relations`、`validation`、待审核数与执行阻塞字段、`filter_counts` |
| 前端 | 三栏布局、四阶段导航、基础审核与预览 | 保留布局与导航，新增命名对比/理由/字段证据/三操作/关联面板/分类入口/证据充分性/阻塞提示；预览新增完整映射与 6 类筛选 |

改动规模：22 个已跟踪文件修改（`+2187 / -112` 行），另新增 12 个源码/脚本/测试/迁移文件与 5 个 V1.1 专项测试文件。

---

## 2. 代码修改清单

### 2.1 修改文件（`git diff --stat`）

| 文件 | 变更 | 说明 |
|---|---:|---|
| `backend/naming/naming.py` | +800 | V1.1 确定性命名引擎、去重、关键 token 保护、质量评价器及本轮缺陷修复 |
| `backend/naming/policy.py` | +28 | 7 套模板、`default_policy_dict`、`select_template_key` |
| `backend/profiling/evidence.py` | +33 | 证据校验、关键字段可追溯 |
| `backend/profiling/profiler.py` | +11 | 接入 `enrich_profile_semantics` |
| `backend/profiling/sampler.py` | +16 | 保留 segment `source_method`（OCR 证据链路修复） |
| `backend/profiling/prompts/P01_profile.md` | +5 | 语义字段与证据提示词纪律 |
| `specs/document_profile.schema.json` | +38 | V1.1 语义字段与身份字段 schema |
| `backend/classification/classify.py` | +5 | 接线 `refresh_task_relations` |
| `backend/classification/review.py` | +76 | 用户命名决策（`keep_original`/`use_suggestion`/`manual`） |
| `backend/planning/plan.py` | +13 | 冲突与额外筛选维度 |
| `backend/api/service.py` | +234 | 证据摘要、关系、校验、待审核与阻塞、任务行 |
| `backend/api/app.py` | +127 | 新端点与 `get_plan` 预览富化、`filter_counts` |
| `backend/storage/repository.py` | +86 | 关系与全局校验持久化读写 |
| `frontend/src/types.ts` | +120 | V1.1 API 契约类型 |
| `frontend/src/components/FileDetailPanel.tsx` | +295 | 详情面板重写 |
| `frontend/src/pages/PreviewPage.tsx` | +137 | 全量映射 + 6 类筛选 |
| `frontend/src/pages/ReviewPage.tsx` | +55 | 命名对比、筛选、待审核与阻塞 |
| `frontend/src/styles.css` | +184 | V1.1 UI 样式 |
| `.gitignore` | +4 | 排除 E2E scratch 产物 |
| `tests/p1/test_profiling.py`, `tests/p2/test_naming.py`, `tests/p2/test_plan_pipeline.py` | +32 | V1.1 契约同步 |

### 2.2 新增文件

- `backend/profiling/semantics.py` — 语义画像分层与字段证据来源
- `backend/classification/relations.py` — 6 类关系发现与全局分类校验
- `backend/storage/migrations/004_v11.sql` — 增量迁移
- `docs/14_V1_1_DATABASE_MIGRATION.md` — 迁移与回滚说明
- `frontend/e2e/v11_review.spec.ts`、`frontend/e2e/v11_preview.spec.ts` — 真实浏览器验收
- `tests/v11/`（`test_migration_v11.py`、`test_naming_v11.py`、`test_semantics_v11.py`、`test_relations_v11.py`、`test_review_preview_v11.py`）— 27 项测试
- `scripts/v11_regression.py` — P5 dev/blind 隔离回归
- `scripts/v11_independent_suite.py` — 10 类场景独立集生成与验收
- `scripts/v11_name_comparison.py` — 新旧文件名对比报告生成器
- 验收产物：`artifacts/acceptance/v11_20261223_final/` 等

---

## 3. 命名策略及模板说明

### 3.1 模板（确定性字段白名单，非表达式）

| 模板 key | 字段序列 |
|---|---|
| `document` | `document_type`, `subject`, `date` |
| `contract` | `document_type`, `organization`, `subject`, `contract_number`, `date` |
| `test_report` | `document_type`, `product_model`, `subject`, `date` |
| `qualification` | `organization`, `document_type`, `subject` |
| `meeting_minutes` | `document_type`, `subject`, `date` |
| `teaching` | `document_type`, `subject`, `version`, `date` |
| `original` | `original_name` |

分隔符默认 `_`，`fallback_rules = {when_missing_field: omit, when_no_fields: original_name}`，上限 `max_component_length=120`、`max_path_length=240`。

### 3.2 确定性流程与约束

大模型只提取结构化语义字段，不直接生成路径。`suggest_base_name` / `resolve_names` / `compute_task_names` 负责：模板选择 → 字段证据检查 → 标题内已含类型/日期/主体识别 → 语义字段去重与目录-文件名去重 → 关键 token（项目编号、合同编号、产品型号、版本号）保护 → 长度裁剪后补回丢失关键 token → 跨平台合法字符 sanitize → 扩展名保留 → 原名优先判定（`assess_original_name`）→ 冲突处理 → `evaluate_name_quality` 评价（语义重复、关键信息、可读性、扩展名、合法性）。

证据不足（`has_sufficient_content_evidence=False`）或 `METADATA_ONLY` 时**保留原名**；用户手工命名/保留原名优先于自动建议，以 `name_decision` 落库并在 UI 显示。

### 3.3 本轮修复的真实生产缺陷

1. `extract_key_tokens` 中 `_VERSION_TOKEN_RE` 无捕获组却访问 `m.group(1)` → `IndexError`，改为 `m.group(0)`。
2. `evaluate_name_quality` 把 `+`、`GPT`/`GPT-4o`、标题内部空格误判为语义重复 → 只按字段分隔符切分并收紧 `_is_semantic_duplicate`。
3. `_dedupe_parts` 把嵌入长标题的关键字段（如 `version`）删除 → 保留关键字段并从长文本移除重复子串。
4. 长度裁剪丢失关键编号/型号/版本 → 新增 `_critical_key_tokens` 事后补回。
5. 6 段语义清晰的合同名被判不可读 → 可读性段数阈值 5→6。

---

## 4. 新旧文件名对比报告

完整逐条明细（264 行，含原始路径、目标路径、操作、重命名标记、SHA-256）：`name_comparison.csv`；摘要与代表样本：`name_comparison_report.md`。

| 数据集 | 文件数 | COPY | SKIP | 重命名 | 保留原名 |
|---|---:|---:|---:|---:|---:|
| P5 dev 99 | 99 | 97 | 2 | 66 | 31 |
| P5 blind 101 | 101 | 101 | 0 | 68 | 33 |
| 独立调优集 v1 (32) | 32 | 32 | 0 | 28 | 4 |
| 独立盲测集 v2 (32) | 32 | 32 | 0 | 29 | 3 |

代表样本（v2 未调优盲测集）：

| 原始文件名 | 目标文件名 |
|---|---|
| `2028-06-01_产线进度报告_2028-06-01.txt` | `BCP-2801_学习笔记_产线进度报告_2028-06-01.txt` |
| `zz01.txt` | `HXS-2802_设备采购合同_海汐生物科技_海汐试剂采购合同_HT-HX-2802_2028-03-21.txt` |
| `dump_88.md` | `HXS-2802_学习笔记_海汐试剂检验报告_2028-04-22_HX-R310_dump_88.md` |

P5 dev 原始文件名已脱敏为 `d0001.docx` 等，目标名如 `招标文件_解放军总医院医疗设备采购——智能毒麻药柜项目_2020-JQ06-W1032(15).docx`；`d0002.doc` 因 legacy `.doc` 无转换器按 SKIP 处理。

---

## 5. 语义画像与证据测试报告

- `enrich_profile_semantics` 拆分 `file_format` / `document_type` / `business_category`，为关键字段写入 `field_sources`，并持久化 `file_identity`（原始文件名、解析文件名、证据文件 ID、展示名）与 `content_parsed`。
- 禁止把 `METADATA_ONLY` 伪装成正文已解析；UI 明确显示“未解析正文”。
- 修复 `sampler.build_payload` 丢弃 `source_method` 导致 OCR 证据 `OCR_SOURCE_MISMATCH` 的真实缺陷，新增回归测试 `test_ocr_source_method_survives_payload_and_evidence_validation`。
- 关键字段证据可追溯率（全量 100%）：P5 dev **539/539**，P5 blind **598/598**，独立集 v1 **252/252**，v2 **252/252**。
- `tests/v11/test_semantics_v11.py`、`tests/p1/test_profiling.py` 均通过；`tests/v11` 27 passed。

---

## 6. 文件关系发现测试报告

`backend/classification/relations.py` 支持 6 类关系，**每条关系必须携带有效证据**（`file_id` + `source` + `quote`），无证据关系由 `validate_global_classification` 标记 `UNSUPPORTED_RELATION` 并忽略。

全局校验检查 5 项：相关文件是否被不合理拆散（`RELATED_FILES_SPLIT`）、同级分类维度一致性、重复分类、无分类文件、无证据关联；`single_primary_location=True` 保证每文件仅一个主归档位置。

| 数据集 | 关系总数 | 分类 | `split_related` 告警 | `unsupported_relations` |
|---|---:|---|---:|---:|
| P5 dev 99 | 19 | `same_organization` 9, `same_project` 8, `similar_content` 2 | 0 | 0 |
| P5 blind 101 | 21 | `same_organization` 13, `same_project` 4, `similar_content` 4 | 2 | 0 |
| 独立调优集 v1 | 281 | `same_organization` 128, `same_project` 127, `companion_material` 13, `exact_duplicate` 6, `similar_content` 4, `version_relation` 3 | 116 | 0 |
| 独立盲测集 v2 | 277 | `same_organization` 128, `same_project` 130, `companion_material` 13, `exact_duplicate` 6 | 119 | 0 |

`duplicate_categories` / `sibling_dimension_inconsistent` / `sibling_overlap` / `uncategorized` / `missing_decision` 四套数据集均为 0。

**注意**：`split_related` 是告警计数（非通过数），统计 `same_project`/`companion_material`/`version_relation`/`exact_duplicate` 中两端落在不同分类的条数。独立集上 116/119 条告警说明“同一项目/同批材料按内容维度被拆到不同目录”的问题尚未解决，见第 12 节 R3。

---

## 7. 回归测试报告（P5 99 开发集 + 101 盲测集）

命令：`scripts/v11_regression.py` 在隔离副本上运行（不写原始 P5 artifacts，不调用真实 LLM，不修改源目录，确认前目标目录不存在）。

| 验收指标 | 目标 | P5 dev 99 | P5 blind 101 | 判定 |
|---|---|---|---|---|
| 命名语义重复率 | 0% | 0/97 = 0% | 0/101 = 0% | PASS / PASS |
| 关键信息保留率 | 100% | 70/85 = 82.35% | 56/68 = 82.35% | **FAIL / FAIL** |
| 文件扩展名保留率 | 100% | 97/97 = 100% | 101/101 = 100% | PASS / PASS |
| 文件名合法性 | 100% | 97/97 = 100% | 101/101 = 100% | PASS / PASS |
| 人工命名可读性 | ≥95% | 62/97 = 63.92% | 67/101 = 66.34% | **FAIL / FAIL** |
| 关键字段证据可追溯率 | 100% | 539/539 = 100% | 598/598 = 100% | PASS / PASS |
| 未授权文件写入 | 0 | 0 | 0 | PASS / PASS |
| 原件修改和覆盖 | 0 | 0（`changed_files=[]`） | 0 | PASS / PASS |
| 计划与实际执行映射一致率 | 100% | 99/99 = 100% | 101/101 = 100% | PASS / PASS |
| 输出副本 SHA-256 校验（附加） | 100% | 97/97 = 100% | 101/101 = 100% | PASS / PASS |

诊断（**不改变上方验收口径**）：dev/blind 中原始文件名 100% 已脱敏为 `d####`/`b####`；仅统计 COPY 且生成新名的文件，可读性为 dev 62/66 = 93.94%、blind 67/68 = 98.53%；因证据不足保留原名的各 8 份。

筛选统计：dev `category_changed 16 / renamed 66 / kept_original 31 / conflict 0 / skipped 2 / insufficient_evidence 10`；blind `8 / 68 / 33 / 0 / 0 / 8`。全局校验 `single_primary_location=True`，`unsupported_relations=0`。

单元测试与集成测试：全量 pytest 干净复跑 **238 passed, 4 deselected, 0 errors**（`pytest_final_clean.txt`）；其中 `tests/v11` 27 passed。此前一次 127 setup errors 是 `--basetemp=.pytest_tmp` 触发环境 safe-delete 批量删除保护，改用全新空 `--basetemp` 后消失，非代码缺陷。

---

## 8. 独立盲测报告（新独立测试集，10 类场景）

`scripts/v11_independent_suite.py` 生成锁定标签的两套独立集，每套 32 文件，覆盖：规范文件名、无意义文件名、重复文档类型、重复日期、多版本文件、不同格式的同一业务材料、扫描件、元数据专属文件、同名不同内容、同一项目的混合文件（3/3/3/3/3/3/3/3/3/5）。

| 项 | v1 调优集 | v2 未调优盲测集 |
|---|---|---|
| Seed | `V11-IND-20261223` | `V11-BLIND-V2-20261223` |
| `labels_digest` | `9897cffeb69fc24e7ab7bd806641351d8fb566127d9511e1e68221306280bdbb` | `bbeebb84ae26a241862d666f36fa78a7f38122c25a8575215b615d8cf67d99fa` |
| 参与代码调优 | 是（用于发现并修复 OCR/可读性问题） | **否** |
| 语义重复率 | 0/32 = 0% | 0/32 = 0% |
| 关键信息保留率 | 24/24 = 100% | 24/24 = 100% |
| 扩展名保留率 | 32/32 = 100% | 32/32 = 100% |
| 文件名合法性 | 32/32 = 100% | 32/32 = 100% |
| 可读性 | 32/32 = 100% | 31/32 = 96.88%（≥95% PASS，1 条明细失败：`dump_88.md`） |
| 关键字段证据可追溯率 | 252/252 = 100% | 252/252 = 100% |
| 未授权写入 / 原件修改 | 0 / 0 | 0 / 0 |
| 计划与执行映射 | 32/32 = 100% | 32/32 = 100% |
| 结论 | 9/9 PASS，`all_pass=True`, `failures=0` | 9/9 PASS，`all_pass=True`, `failures=1`（1 条可读性明细） |

**能力边界声明**：两套独立集均使用离线确定性 provider 与固定 OCR 返回，证据 quote 来自原文；v2 虽未参与调优，但**不是真实大模型/真实 OCR 的独立盲测**，不能据此宣称通过任务书第 10 条“独立验收”。

---

## 9. 真实浏览器操作验收报告

`frontend` 构建通过（`npm run build`）；Playwright 真实浏览器 **5 passed（1.0m）**，详见 `e2e_final.txt`：

| 用例 | 结果 | 覆盖 |
|---|---|---|
| `V1.1-E2E-01`（`v11_review.spec.ts`） | PASS (8.9s) | 三栏布局、四阶段导航、原名→建议名对比、命名理由与字段证据、保留原名/采用建议/手动修改三操作、用户命名决策标签、仅带证据关联、`METADATA_ONLY` 标识、待审核与执行阻塞提示 |
| `V1.1-E2E-02`（`v11_preview.spec.ts`） | PASS (11.2s) | 完整“原始路径→目标路径→COPY/SKIP”映射、6 类筛选与 `filter_counts` 一致、原名/建议名与命名理由、证据状态、筛选不改变冻结计划、确认前源目录未变且目标目录不存在 |
| `P4-E2E-01`（`workbench.spec.ts`） | PASS (11.8s) | 完整工作台流程：分析→审核→预览→固定确认→仅复制执行→哈希校验 |
| `P4-E2E-02`（`plan-change.spec.ts`） | PASS (15.5s) | 修改计划后旧确认失效，重新生成计划并重新确认才执行 |
| `P4-E2E-03`（`recovery.spec.ts`） | PASS (12.1s) | 中断恢复不自动整理：对账→剩余计划→重新确认→补齐副本 |

---

## 10. 数据库迁移和回滚说明

`backend/storage/migrations/004_v11.sql` 为纯增量迁移，新增 `file_relations` 与 `global_validations` 两张表（含外键级联、唯一指纹、索引），不触碰 V1.0 任何表和列。应用启动由 `backend/storage/db.py::migrate()` 按文件名顺序自动应用并记入 `schema_migrations('004_v11')`。

回滚（停服后）：`DROP TABLE IF EXISTS file_relations; DROP TABLE IF EXISTS global_validations; DELETE FROM schema_migrations WHERE version = '004_v11';`；核心任务、文件、画像、决策、计划、审批、执行数据全部保留，重启后可幂等重新应用。

完整说明与验证结果见 `docs/14_V1_1_DATABASE_MIGRATION.md` 与 `tests/v11/test_migration_v11.py`。

---

## 11. Git 分支及 Commit SHA

| 项 | 值 |
|---|---|
| 仓库 | `https://github.com/jinking/smart-file-organizer` |
| 基线 `main` Commit SHA | `71175e1a9db8ecfacbb9273e64aaa7042eeaf5cb`（`71175e1 P5 retest evidence (run p5_20261223)...`） |
| 功能分支 | `feat/v1.1-semantic-naming` |
| 分支 HEAD | `feat/v1.1-semantic-naming` 最新提交（`git log -1`）；专项提交链见下表，其后另有仅更新本节的 `V1.1-6 docs` 提交 |
| 工作区状态 | 干净；**未推送远端、未合并 main** |
| 推送状态 | 远端尚无 `feat/v1.1-semantic-naming`（`git ls-remote` 为空） |

| 阶段 | Commit SHA | 内容 |
|---|---|---|
| 专项一 命名引擎 | `267f25d4890c926b7d23543eb61980e5d889998c` | 7 模板、语义去重、关键 token 保护、质量评价器；独立验证 24 passed |
| 专项二 语义画像 | `c2f942934b722baab47abdaae9255682fa54294e` | 语义分层、字段证据来源、OCR `source_method`；独立验证 26 passed |
| 专项三 全局关系 | `99c9f4265f8dd3c4b5eee3a7439b2406b8f5dec5` | 6 类关系、全局校验、迁移 004 与回滚文档；独立验证 5 passed |
| 专项四/五 UI | `58842c3a545465973e2a7ecb3f31a9245afda52a` | 审核工作台与预览页升级、V1.1 API、E2E；独立验证 13 passed |
| 专项六 测试验收 | `46263c984a8e074e688546637a4e316ab95c6a85` | 回归/独立集脚本、指标、对比报告、12 项交付文档；V1.1 测试 27 passed |

全量 pytest 在 HEAD 复跑：**238 passed, 4 deselected**。

按任务书约束：**未合并 main、未发布正式版本、未修改生产数据**。

---

## 12. 尚未解决的问题及风险

| 编号 | 问题/风险 | 事实与影响 | 待决策 |
|---|---|---|---|
| R1 | P5 全量口径 `key_token_retention` 与可读性未达标 | dev 82.35% / 63.92%，blind 82.35% / 66.34%；主因是 P5 原始名已脱敏为 `d####`/`b####`，证据不足文件按设计保留原名。生成名诊断口径 93.94% / 98.53%，但不能替代验收口径 | 金总裁定：是否接受“证据不足保留原名/匿名原名不计入生成质量”的口径，或视为阻塞项继续优化 |
| R2 | 独立盲测非真实模型 | v2 为离线确定性 provider/OCR，9/9 通过但不等同真实模型盲测；任务书第 10 条要求未经独立验收不得宣称正式通过 | 是否另跑真实模型/真实 OCR 的全新独立集 |
| R3 | 全局分类 `split_related` 告警 | 独立集 v1 116 条 / v2 119 条（P5 dev 0 / blind 2）；`same_project`/`companion_material`/`version_relation`/`exact_duplicate` 两端落在不同内容分类。当前仅为 warning，不阻塞 COPY | 是否调整“同一项目优先同目录”的归档策略或分类体系维度 |
| R4 | v2 单条可读性明细失败 | `dump_88.md` → `HXS-2802_学习笔记_海汐试剂检验报告_2028-04-22_HX-R310_dump_88.md`；总体 31/32=96.88% 仍达标 | 是否继续收紧长标题裁剪规则 |
| R5 | legacy `.doc` 解析 | P5 dev 有 2 份 `.doc`（含 `d0002.doc`）无可用转换器，走 METADATA_ONLY + SKIP；不伪装正文已解析 | 是否引入旧版 Office 转换器 |
| R6 | 分支未推送 | 已按 5 个专项本地提交（HEAD `46263c9`），但远端无此分支、未合并 main | 是否推送功能分支 / 是否合并 main 需金总批准 |
| R7 | 环境 safe-delete 保护 | `--basetemp=.pytest_tmp` 触发批量删除保护导致 127 setup errors；改用全新空 `--basetemp` 后 238 passed，非产品缺陷 | 无需产品改动；后续测试用独立 basetemp |

### 正式通过判定

**不满足“正式通过”条件。** 安全模型、证据可追溯、关系校验、UI 与真实浏览器流程、独立集 v2 九项指标均已达标，但 R1（P5 全量两项指标）+ R2（缺少真实模型独立盲测）+ R3（独立集拆分告警）仍需在金总明确决策后闭环。本报告不修改任何标签或验收标准以抬高通过率。
