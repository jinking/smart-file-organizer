# V1.1 变更说明（合并至 main）

| 项目 | 内容 |
|---|---|
| 变更范围 | Smart File Organizer V1.1「智能语义整理与高质量命名升级」 |
| 合并前 main | `71175e1a9db8ecfacbb9273e64aaa7042eeaf5cb`（P5 retest evidence） |
| 合并后 main | `affd8ed54105424edf2b11abea32d7d334cdd861`（快进合并，无冲突） |
| 合入提交 | 6 个（`267f25d` → `affd8ed`） |
| 差异规模 | 48 个文件：22 修改 + 26 新增，+8323 / −112 行 |
| 版本号 | `pyproject.toml` / `frontend/package.json` 仍为 `0.1.0`，未发正式版本、未打 tag |
| 安全边界 | 保留只读分析、固定 UI 人工确认、仅 COPY 不覆盖/不删除/不移动原件；未修改生产数据 |

---

## 一、变更概览

本次合并把 V1.1 六个专项一次性合入 `main`，按提交粒度可独立回退：

| 提交 | 专项 | 一句话说明 |
|---|---|---|
| `267f25d` | 专项一 命名引擎（P0） | 7 套字段白名单模板、语义去重、原名优先、关键编号/型号/版本保护、命名质量评价器 |
| `c2f9429` | 专项二 语义画像与证据（P0） | 拆分 `file_format` / `document_type` / `business_category`，逐字段证据来源，修复 OCR 证据链路 |
| `99c9f42` | 专项三 全局分类与文件关系（P0/P1） | 6 类带证据的跨文件关系、全局分类校验、迁移 `004_v11.sql` |
| `58842c3` | 专项四、五 审核工作台与预览页（P1） | 命名对比/理由/证据/三操作/关联面板；预览完整映射与 6 类筛选；新增 V1.1 API 与 E2E |
| `46263c9` | 专项六 测试与验收 | 隔离回归脚本、10 类场景独立集、文件名对比报告、12 项验收报告与证据 |
| `affd8ed` | 文档 | 在验收报告中记录阶段提交与推送状态 |

> 说明：本文件 `docs/15_V1_1_CHANGELOG.md` 为合并后新增的变更说明，不在上述 48 个合并文件内，也未提交。

---

## 二、架构差异（修改前 → 修改后）

### 修改前（V1.0 / P5）

- 命名：规则集中在 `backend/naming/naming.py`，模板与去重能力有限，缺少质量评价器与原名评估。
- 语义画像：`profiler.py` 输出的画像字段界限模糊，格式/类型/业务归属易混用；关键字段缺少逐字段来源；`sampler.py` 组装 payload 时丢弃 `source_method`，OCR 证据会被判 `OCR_SOURCE_MISMATCH` 清空。
- 分类：只做单文件归类，没有跨文件关系表，也没有全局校验。
- 审核/预览：UI 只有基础文件列表与计划表格，不展示命名理由、字段证据、关联关系与待审核/阻塞提示；预览只有简单筛选。
- 存储：无 `file_relations`、`global_validations` 表。

### 修改后（V1.1）

```
分析(只读) ──> 语义画像(enrich_profile_semantics)
                 ├─ file_format / document_type / business_category 分层
                 └─ field_sources：TEXT_SEGMENT / OCR / FILENAME_INFERENCE / METADATA / USER_CONFIRMATION
        │
        ▼
分类(只读) ──> classify_task
                 ├─ 确定性命名(命名引擎 + 质量评价器)
                 ├─ refresh_task_relations → file_relations(6 类关系，强制证据)
                 └─ validate_global_classification → global_validations
        │
        ▼
审核(只读) ──> API: task_file_rows / file_detail / relations / validation
                 └─ 用户命名决策：keep_original / use_suggestion / manual
        │
        ▼
预览(只读) ──> get_plan：source→target→COPY/SKIP、filter_counts、命名与证据字段
        │
        ▼
固定 UI 人工确认 ──> 仅 COPY 执行（源 SHA-256、目标路径、输出 SHA-256 校验）
```

核心变化：**大模型/规则只产出结构化语义字段，程序负责确定性命名、去重、校验与冲突处理；所有关系与置信展示必须带证据；所有新能力均为只读增量，不改变既有执行安全模型。**

---

## 三、按专项变更明细

### 专项一：命名引擎（commit `267f25d`）

文件：`backend/naming/naming.py`（+800）、`backend/naming/policy.py`、`tests/p2/test_naming.py`、`tests/v11/test_naming_v11.py`

- **7 套字段白名单模板**（`DEFAULT_TEMPLATES`）：`document`、`contract`、`test_report`、`qualification`、`meeting_minutes`、`teaching`、`original`，分隔符 `_`，缺字段省略、无字段回退 `original_name`。
- **语义字段去重**：识别标题中已包含的文档类型、日期、主体；新增 `is_generic_stem`、`extract_key_tokens`、`derive_subject`、`_dedupe_parts`、`_append_missing_tokens`。
- **原名优先**：`assess_original_name` 评估原名是否足够规范；`has_sufficient_content_evidence` 证据不足时保留原名。
- **关键信息保护**：`_critical_key_tokens` 保护项目/合同/文档编号、版本号、产品型号，长度裁剪后仍前置保留。
- **命名质量评价器**：`evaluate_name_quality` 检查合法性、语义重复、可读性；修复版本 token 正则捕获组错误、`+`/`GPT`/标题内空格误判语义重复、关键字段嵌入标题被误删、6 段合同名误判不可读。

### 专项二：语义画像与证据（commit `c2f9429`）

文件：`backend/profiling/semantics.py`（新增 +474）、`evidence.py`、`profiler.py`、`sampler.py`、`prompts/P01_profile.md`、`specs/document_profile.schema.json`

- 新增 `enrich_profile_semantics()`：明确拆分 `file_format`（文件格式）、`document_type`（文档类型）、`business_category`（业务归属）。
- 关键字段写入 `field_sources`、`source_file` 与 `content_parsed`；`METADATA_ONLY` 不再伪装成正文已解析；旧版 `.doc` 解析失败时如实标记 `content_parsed=false`。
- 修复 `sampler.build_payload` 丢弃 segment `source_method` 的真实缺陷，OCR 证据可正确通过 `validate_profile`。
- Schema 与抽取 prompt 同步更新，新增回归测试（含 `test_file_detail_identity_correspondence` 验证 `d0002.doc` 与 `13_招标文件正文.doc` 身份对应如实报告）。

### 专项三：全局分类与文件关系（commit `99c9f42`）

文件：`backend/classification/relations.py`（新增 +691）、`classify.py`、`repository.py`、`backend/storage/migrations/004_v11.sql`、`docs/14_V1_1_DATABASE_MIGRATION.md`

- 支持 6 类跨文件关系：`same_project`、`same_organization`、`companion_material`、`version_relation`、`exact_duplicate`、`similar_content`；每条关系强制 `evidence_json`，去重指纹 `UNIQUE(task_id, fingerprint)`。
- `validate_global_classification` 检查：相关文件拆分（`split_related`）、同级分类维度一致性、重复分类、无分类文件、无证据关联（`unsupported_relations`），每个文件默认只有一个主归档位置。
- 迁移 `004_v11.sql` 纯增量新增 `file_relations`、`global_validations` 两张表及索引；旧表与数据不动，回滚只需 `DROP TABLE` 这两张表（见 `docs/14_V1_1_DATABASE_MIGRATION.md`）。

### 专项四：审核工作台升级（commit `58842c3`）

文件：`frontend/src/components/FileDetailPanel.tsx`（+295）、`pages/ReviewPage.tsx`、`types.ts`、`styles.css`；后端 `backend/api/app.py`、`service.py`、`classification/review.py`

- 保留三栏布局与四阶段导航。
- 新增：原名↔建议名对比、命名理由与字段证据、`保留原名 / 采用建议 / 手动修改` 三操作及用户决策标签、证据支撑的文件关联面板、分类修改入口、证据充分性展示、待审核数量与执行阻塞提示。
- 后端新增 `evidence_summary`、`relations_view`、`validation_view`、`_ensure_relations`，以及接口：
  - `GET /api/v1/tasks/{task_id}/relations`
  - `GET /api/v1/tasks/{task_id}/validation`
- 只渲染带证据的关联与置信度，不展示无证据支持的信息。

### 专项五：整理方案预览（commit `58842c3`）

文件：`frontend/src/pages/PreviewPage.tsx`、`backend/planning/plan.py`、`backend/api/app.py`

- 预览完整展示 `原始路径 → 目标路径 → COPY/SKIP` 映射，所有文件有明确操作状态。
- 新增 6 类筛选并与后端 `filter_counts` 对齐：分类变更、文件重命名、保留原名、文件冲突、跳过项目、证据不足。
- 表格新增原名/建议名与命名理由、证据状态、分类变更标签、命名状态标签；筛选只影响查看，不改变冻结计划。
- 保留固定 UI 人工确认机制，确认前源目录不变、目标目录不存在。

### 专项六：测试与验收（commit `46263c9`）

新增脚本：
- `scripts/v11_regression.py`：P5 dev 99 / blind 101 隔离回归（复制数据集与 appdata，不写原始 P5 产物）。
- `scripts/v11_independent_suite.py`：10 类场景独立集（规范名、无意义名、重复文档类型、重复日期、多版本、多格式同业务、扫描件、元数据专属、同名不同内容、同项目混合），v1 调优集 + v2 未调优集。
- `scripts/v11_name_comparison.py`：从四套验收 SQLite 只读导出新旧文件名对比。

新增测试：
- `tests/v11/` 共 27 个专项测试（命名 10、语义/证据、关系、迁移、审核/预览）。
- 真实浏览器 E2E：`frontend/e2e/v11_review.spec.ts`（V1.1-E2E-01）、`frontend/e2e/v11_preview.spec.ts`（V1.1-E2E-02）。

新增验收产物（只入库摘要，不含 dataset/sqlite/中间目录）：
- `artifacts/acceptance/v11_20261223_final/`：主验收报告 `V11_ACCEPTANCE_REPORT.md`、`name_comparison.csv`（264 行）、`name_comparison_report.md`、dev/blind 指标 JSON、`e2e_final.txt`、`pytest_final_clean.txt`。
- `artifacts/acceptance/v11_independent_20261223_r3/`、`artifacts/acceptance/v11_blind_v2_20261223/`：标签与指标 JSON。

---

## 四、文件清单（48 个）

### 修改（22）

| 类别 | 文件 |
|---|---|
| 后端核心 | `backend/naming/naming.py`、`backend/naming/policy.py`、`backend/profiling/evidence.py`、`backend/profiling/profiler.py`、`backend/profiling/sampler.py`、`backend/classification/classify.py`、`backend/classification/review.py`、`backend/planning/plan.py`、`backend/api/service.py`、`backend/api/app.py`、`backend/storage/repository.py` |
| 契约/提示 | `specs/document_profile.schema.json`、`backend/profiling/prompts/P01_profile.md` |
| 前端 | `frontend/src/types.ts`、`frontend/src/components/FileDetailPanel.tsx`、`frontend/src/pages/ReviewPage.tsx`、`frontend/src/pages/PreviewPage.tsx`、`frontend/src/styles.css` |
| 既有测试 | `tests/p1/test_profiling.py`、`tests/p2/test_naming.py`、`tests/p2/test_plan_pipeline.py` |
| 配置 | `.gitignore`（排除 V1.1 中间目录、沙箱 dataset/appdata/targets 与 E2E scratch） |

### 新增（26）

| 类别 | 文件 |
|---|---|
| 核心代码 | `backend/profiling/semantics.py`、`backend/classification/relations.py`、`backend/storage/migrations/004_v11.sql`、`docs/14_V1_1_DATABASE_MIGRATION.md` |
| V1.1 测试 | `tests/v11/__init__.py`、`test_naming_v11.py`、`test_semantics_v11.py`、`test_relations_v11.py`、`test_migration_v11.py`、`test_review_preview_v11.py` |
| E2E | `frontend/e2e/v11_review.spec.ts`、`frontend/e2e/v11_preview.spec.ts` |
| 脚本 | `scripts/v11_regression.py`、`scripts/v11_independent_suite.py`、`scripts/v11_name_comparison.py` |
| 验收产物 | `artifacts/acceptance/v11_20261223_final/` 7 个、`v11_independent_20261223_r3/` 2 个、`v11_blind_v2_20261223/` 2 个（明细见上） |

---

## 五、数据与接口兼容性

- **数据库**：仅新增 `file_relations`、`global_validations` 两张表 + 4 个索引，纯增量；不修改既有表结构与数据；旧库升级执行迁移即可，回滚为 `DROP TABLE file_relations; DROP TABLE global_validations;`。
- **接口**：新增 `GET /api/v1/tasks/{task_id}/relations`、`GET /api/v1/tasks/{task_id}/validation`；`get_plan` 响应新增 `filter_counts` 及预览字段（`suggested_name`、`name_status`、`kept_original`、`renamed`、`conflict`、`category_changed`、`insufficient_evidence`、`evidence_status`、`name_reason` 等），均为**追加字段**，原有字段保留。
- **前端**：`PlanEntry` / `PlanView` / `TaskDetail` / `FileDetail` / `NamePreview` 类型扩展；组件保持既有 `data-testid` 与四阶段导航。
- **执行安全模型**：未改动确认/执行主流程；仍为固定 UI 人工确认后仅 COPY，执行时校验源 SHA-256、目标路径与输出副本 SHA-256，绝不覆盖/删除/移动原件。

---

## 六、验证结果（合并后于 main 复跑）

| 验证项 | 结果 |
|---|---|
| 全量 pytest | **238 passed / 4 deselected / 0 errors**（含 `tests/v11` 27 passed） |
| 前端构建 | `npm run build` 通过 |
| 真实浏览器 E2E | Playwright **5 passed**（P4-E2E-01/02/03、V1.1-E2E-01/02） |
| P5 dev 99 回归 | 指标与已提交 JSON 逐项一致：语义重复 0%、扩展名 100%、合法性 100%、关键字段证据 100%、未授权写入 0、映射 100%、输出 SHA-256 100%；**key 82.35%、可读性 63.92% 未达标** |
| P5 blind 101 回归 | 同上逐项一致；**key 82.35%、可读性 66.34% 未达标** |
| 独立集 v1（调优集） | 9/9 指标通过，可读性 100% |
| 独立集 v2（未调优集） | 9/9 指标通过，可读性 31/32 = 96.88%（1 条明细失败 `dump_88.md`），安全/证据/映射全 100% |

逐提交独立验证（独立 `git worktree`）：命名 24、语义 26、关系 5、UI 13、V1.1 专项 27 passed。

---

## 七、已知风险与未决事项

1. **未宣称 V1.1 正式通过**：P5 全量口径下 `key_token_retention`（82.35%）与 `readability_proxy`（63.92% / 66.34%）未达任务书目标，原因是 P5 原始文件名脱敏为 `d####`/`b####` 且证据不足按设计保留原名；仅看生成名诊断口径为 dev 93.94%、blind 98.53%，但这不是验收口径，未修改标签或标准。
2. **独立集 v2 非真实模型盲测**：使用离线确定性 provider/OCR，未参与调优但不等同真实模型/真实 OCR 盲测，是否需要另跑需金总决定。
3. **独立集标签可复现性**：`scripts/v11_independent_suite.py` 写 `元数据/*.zip` 使用默认当前时间戳，重跑时 `labels_digest` 会变（业务结果与 9 项 gate 一致），尚未修复。
4. **全局校验告警**：独立集 `split_related` 为 v1 116 / v2 119 条（P5 dev 0 / blind 2），当前为 warning，不阻塞 COPY，尚未解决。
5. **功能分支**：`feat/v1.1-semantic-naming` 与 main 指向同一 commit，未单独推送远端。
