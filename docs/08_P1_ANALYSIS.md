# 08｜P1 分析基础与结构化画像验收记录

日期：2026-12-22 · 范围：P1（扫描 → 四路解析 → 采样 → 隐私 → MiniMax 结构化画像 → 校验 → 缓存）
结论：**PASS**（自动化测试与真实模型验收全部通过；真实盲测质量评估属于 P5，尚未开始）

## 1. 实际环境与锁定参数

| 项 | 值 |
|---|---|
| 代码基线 | commit `795be6d9723ccb51de3d7c32266f215057bf3cbd`（P1 实现提交） |
| 依赖锁 | `uv.lock` 67 包，SHA-256 `fed8ed8daad3d14c1da4a5118694932013a4124dd75b59654f836bc8f286adba` |
| 模型 | MiniMax-M3.1-Flash @ `https://api.minimaxi.com/v1`（OpenAI 兼容 `json_object` + 本地 Schema 校验） |
| 提示词版本 | `P01_profile@5fd087ba33c9`、`P02_taxonomy@e32bfb171fe1`、`P03_classify@d691e3199a3b`、`P04_supplement@11b07b168809`（P02–P04 仅拆分版本化，P2 使用） |
| DocumentProfile Schema 版本 | `71d31ab7704c`（`specs/document_profile.schema.json` SHA-256 前 12 位） |
| 模型输出预算 | `max_output_tokens=8192`（实测 reasoning_tokens 约 1300–2500，4096 有截断风险，故提高） |
| 输入采样预算 | `input_token_budget=2500`（仅计片段文本；系统提示词+Schema 约 1000 tokens 另计，`llm_calls.prompt_tokens` 含全部） |
| OCR 页预算 | `ocr_page_budget=4`（首 3 页 + 末页，超出标 `PARTIAL` 并记录未处理页范围） |
| PDF 文本门槛 | 有效字符 ≥100、乱码比例 ≤5%、单页 ≥20 字符/页（多页时任一页不足即走 OCR） |
| 文本读取上限 | `max_text_bytes=1,000,000`；文件大小上限 `max_file_size_bytes=200MB`（超过只做元数据） |
| 隐私策略 | `privacy-v1`；远程处理同意范围 `remote_ocr,remote_llm`（`consent-v1`） |

## 2. 实现清单

| 模块 | 说明 |
|---|---|
| `backend/domain/models.py` | FileRecord / ExtractionResult / Segment / DocumentProfile / 状态枚举 |
| `backend/storage/db.py`、`migrations/001_init.sql`、`repository.py` | SQLite 外键 + 前向迁移；tasks/files/extractions/profiles/llm_cache/llm_calls/consents |
| `backend/scanner/scanner.py` | 递归扫描、稳定排序、流式 SHA-256、Magika；符号链接/非普通对象/`.app`/应用私有目录记录为排除项；不可读文件记 ERROR；读前后 stat 变化重试一次 |
| `backend/extractors/` | 四路解析器（MarkItDown、PaddleOCR-VL、Text、Metadata）+ 路由（Magika 优先、扩展名兜底、扩展名不一致 warning） |
| `backend/profiling/prompts/` + `prompts.py` | 提示词资源拆分与内容摘要版本化 |
| `backend/profiling/sampler.py` | Token 预算采样（full / head_middle_tail / 单段截断 + `[...]`；记录省略片段 ID） |
| `backend/profiling/privacy.py` | 远程输入前脱敏（sk-*、api_key/password 键值、Bearer、AWS/GitHub、私钥块、中文“密码：”） |
| `backend/profiling/evidence.py` | 证据与业务校验（见 §3） |
| `backend/profiling/profiler.py` | 采样 → 缓存键 → LLM → 校验 → 缓存与调用日志 |
| `backend/pipeline/analyze.py` | 扫描/解析/画像流水线，检查点、取消、恢复、同意门控 |
| `backend/cli/main.py` | 新增 `analyze` / `status` / `files` / `profile` / `cancel` / `prompts`（均不整理文件） |
| `scripts/p1_verify.py` | 真实模型验收脚本（合成数据集 + 缓存对照 + 源目录快照） |

## 3. 关键行为与决策（P1 锁定）

1. **隐私同意门控**：未记录同意时不发起任何远程调用（OCR/LLM 均为 0 次），本地解析后状态 `PAUSED / REMOTE_CONSENT_REQUIRED`；恢复时带同意会重试此前 `OCR_NOT_CONSENTED` 的文件，再进入画像。
2. **证据校验**：
   - TEXT_SEGMENT：`source_ref` 必须是实际发送的片段；`quote` 归一化（NFKC、去零宽、折叠空白）后必须是对应片段子串；`locator` 必须一致。
   - METADATA：`source_ref` 接受 `original_name` 或 `metadata.original_name`；`quote` 必须匹配元数据值；`locator` 接受两种写法。
   - 字段名支持嵌套叶名别名（`contract_number` → `identifiers.contract_number` 等）。
   - 无效证据剔除并 `needs_review=true`；`dates.*`、`identifiers.*`、`version`、`entities.models` 无有效证据时置空并记录 `UNVERIFIED_FIELD_REMOVED:<field>`。
   - `basis` 与解析状态一致性：元数据类强制 `METADATA`；`CONTENT` 无文本证据、`MIXED` 缺任一类证据均标记待审。
   - `file_id` 由服务端覆盖，模型不一致时记 `FILE_ID_MISMATCH`。
3. **缓存键**：`sha256(内容 SHA-256 + 检测类型/MIME + 解析方法/状态/版本 + 发送内容摘要 + 采样策略 + 采样器版本 + 提示词版本 + Schema 版本 + 模型 + base_url + temperature + max_output_tokens + input_token_budget + 隐私策略版本)`；`file_id` 不入键，命中时服务端写入当前 `file_id`；内容相同但相对路径/文件名不同 → 摘要不同 → 不命中。
4. **失败处理**：LLM 传输错误有限退避重试；Schema 失败最多一次纠正；两次失败抛 `LLMSchemaError` → 文件 `ERROR / MODEL_FAILED:<code>` 并写 `llm_calls`，不生成画像；OCR 失败/不可用/无文字 → 降级 `METADATA_ONLY` 并保留 warning；损坏文档 → `FAILED`；单文件失败不影响其他文件。
5. **状态机（P1）**：`NEW → ANALYZING → REVIEW_READY`；取消/中断/缺同意/缺 Key → `PAUSED`（带 `blocked_reason`）；恢复从文件状态检查点继续，已完成文件不重复调用模型；`REVIEW_READY` 再次调用为空操作。
6. **不整理约束**：分析流水线只写应用私有数据目录（SQLite），不接收也不创建目标目录；源目录快照前后一致。

## 4. 验收结果

### 4.1 自动化测试（本地，不联网）

命令：`.venv/bin/python -m pytest -q` → **82 passed, 4 deselected**（exit 0）
证据：`artifacts/acceptance/p1_20261222/test_results_default.txt`

| 测试 ID | 覆盖 | 结果 |
|---|---|---|
| T-01 | 多级目录、中文及空格文件名、排除项（符号链接/FIFO/`.app`/应用私有目录）、不可读文件、稳定排序 | PASS（`tests/p1/test_scan.py`） |
| T-02 | 相同内容不同路径：两条 file_id、同 SHA-256、均保留 | PASS |
| T-03 | docx/xlsx/pptx/xls/文字版 PDF 经 MarkItDown 提取中文 | PASS（`tests/p1/test_extractors.py`） |
| T-04 | 扫描 PDF / 图片 OCR 回退；混合 PDF `PARTIAL` + `MIXED_PDF_OCR_COVERAGE`；页预算截断 `PARTIAL` + 未处理页范围；无同意/不可用/超时/空结果路径 | PASS |
| T-05 | zip/exe 仅元数据（monkeypatch 禁止 MarkItDown 被调用、无内部成员名）；旧版 doc/ppt 降级 | PASS |
| T-06 | 代码/JSON/CSV、GB18030 编码、不可解码文本降级、未知二进制、损坏 docx `FAILED`、扩展名不一致 warning | PASS |
| T-07 | Schema `additionalProperties=false` 拒绝 + 一次纠正；两次失败抛错；伪造 quote/locator/segment 剔除；关键字段无证据剔除；`needs_review`；`file_id` 纠正 | PASS（`tests/p1/test_profiling.py`） |
| T-08 | 同源第二任务全缓存命中（real=0）；同内容不同路径缓存未命中；模型/提示词版本变化失效；每文件独立画像行 | PASS（`tests/p1/test_cache.py`） |
| T-16 | 取消后恢复不重复调用；中途 `KeyboardInterrupt` 模拟崩溃后从检查点恢复，仅重试被中断文件；已完成任务再跑为空操作 | PASS（`tests/p1/test_pipeline.py`） |
| T-18 | 无同意暂停且远程调用 0 次；缺 Key 暂停不伪造画像；限流/超时错误落库 `MODEL_FAILED`；OCR 失败显式降级 | PASS |
| SEC-01 | 分析前后源目录快照一致；无目标目录或额外同级目录产生；CLI 仅本地解析同样不写源目录 | PASS |
| SEC-13 | 文档内 prompt injection 仅作为 payload 数据；系统提示词不变；Schema 无 approval/工具字段 | PASS |
| SEC-14 | 测试密钥文本（`sk-test-…` 样例）不进入模型 payload / 缓存 / 画像；无同意不调用远程 | PASS |
| SEC-15 | 大文本截断 `PARTIAL`；超大小文件仅元数据；单文件异常隔离 | PASS |

### 4.2 远程测试（真实 MiniMax + PaddleOCR-VL，合成夹具）

命令：`.venv/bin/python -m pytest -q -m cloud` → **4 passed**（exit 0）
证据：`artifacts/acceptance/p1_20261222/test_results_cloud.txt`

- PaddleOCR-VL 扫描 PDF、中文图片各 1 项；
- MiniMax M3.1 Flash 结构化冒烟 1 项；
- MiniMax M3.1 Flash 真实端到端画像（docx）1 项。

### 4.3 真实验收脚本（`scripts/p1_verify.py --run-id p1_20261222`）

结论：**PASS**（8/8 检查项），耗时约 2 分 35 秒。证据：`artifacts/acceptance/p1_20261222/p1_report.{json,md}`、`files.json`、`profiles.json`。

数据集（合成）：11 个对象（9 个普通文件 + 1 符号链接 + 1 `.app` 目录），含 docx、文字 PDF、扫描 PDF、图片、xlsx、txt、zip、legacy doc、损坏 docx、未知二进制。

| 检查 | 结果 | 关键数据 |
|---|---|---|
| 源目录前后快照一致 | PASS | 11 文件 / 9 目录完全一致 |
| 未产生目标/额外目录 | PASS | 仅 `data`、`dataset`、`dataset_changed_path` |
| 同源第二任务缓存命中 | PASS | real=0，cached=8，state=REVIEW_READY |
| 同内容不同路径缓存未命中 | PASS | real=1，cached=0，cache_key 不同 |
| 扫描覆盖 | PASS | 11 对象：PROFILED 8 / ERROR 1 / EXCLUDED 1 / SKIPPED 1 |
| 解析路由 | PASS | docx/pdf→markitdown，扫描 PDF/图片→paddleocr，zip/legacy→metadata，损坏 docx→FAILED |
| 画像契约 | PASS | 8 份画像，均含 cache_key 与 `P01_profile@` 版本；8 次真实调用，0 失败，0 修复；prompt 10603 / completion 20493 / total 31096 tokens；总耗时 126.6s（单文件 9–20s） |
| 合同编号抽取 | PASS | docx 与扫描 PDF 均得到 `HT-2026-001` |

逐文件要点（真实模型输出）：
- 8 份画像 `needs_review=true`：主要来自模型自身给出的完整性提示（合成样本内容很短，缺签署日期/条款等）；校验器剔除的无效证据：除会议纪要 1 条（日期字段无有效证据被置空）外均为 0。
- 扫描 PDF 经 PaddleOCR-VL 识别后正确抽出合同编号；zip/legacy doc/未知二进制得到 `basis=METADATA` 的保守画像，不虚构正文。
- 损坏 docx 明确 `ERROR / EXTRACT_FAILED`，不产生画像。

## 5. 已知限制（不视为已验收性能/质量）

- **成本与延迟**：M3.1 Flash 为推理模型，单文件 completion 约 2.5k–4k tokens（含 reasoning_tokens 1.3k–2.5k），实测单文件 9–20s。1000 文件规模下串行耗时较长，P2/P3 再评估并发与预算；当前不做并发。
- **needs_review 比例偏高**：合成样本过短导致模型主动标记待审；真实数据的待审率需 P5 盲测统计，不能据此下结论。
- **混合 PDF**：OCR 覆盖全文时仍保守标 `PARTIAL`（`MIXED_PDF_OCR_COVERAGE`），不做逐页文本/OCR 融合。
- **模型偶发字段名不规范**：如 `file_path`、不连续 quote 会被证据校验剔除并待审；已通过叶名别名与 `metadata.` 前缀归一化减少误杀，但不放宽 quote 必须来自输入的要求。
- **P2 尚未实现**：全局聚类、Taxonomy、分类、命名、审核界面；当前画像不是最终类别。
- **真实盲测**：尚未取得 200 份授权真实文件，Q-01—10 均未评分。

## 6. 下一步

进入 P2（全局分类、审核与命名）：标签归一化、结构化规则基线、候选聚类对照、Taxonomy 生成/校验/确认、逐文件归类与冲突审核、命名模板、OperationPlan 草稿；仍不写目标目录。
