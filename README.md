# 智能文件整理工作台 V1.0｜开发交接包

- 基线：V1.0，2026-12-22，用户已确认总体设计及两阶段交互要求。
- 项目暂定名：`smart-file-organizer`。
- 交付性质：产品与开发规范，不是已实现的软件，不包含真实文件、API 密钥或测试成绩。
- 文档语言：中文；代码标识、接口及状态使用英文。

## 1. 唯一产品目标

给系统一个此前从未见过的杂乱文件夹，系统理解文件、识别关系、形成全局分类体系和规范命名，提供完整可视化整理预览，经用户主动确认后，以复制方式完成整理并校验结果。

**两个阶段：分析（Analyze）→ 人工确认（边界）→ 整理（Organize）。** 分析可写入应用自身数据库、缓存及日志，但不可在源目录或目标整理目录创建、复制、移动、重命名、删除文件。整理必须绑定用户在固定可信可视化界面确认的具体计划版本。CLI、后台任务、模型与 A2UI 都不能绕过该边界。

## 2. 文件索引与阅读顺序

| 文件 | 用途 |
|---|---|
| [AGENTS.md](AGENTS.md) | 仓库级不可绕过约束、工作方式 |
| [01_PRODUCT_REQUIREMENTS.md](docs/01_PRODUCT_REQUIREMENTS.md) | 产品需求、范围、界面、用户流程 |
| [02_TECHNICAL_ARCHITECTURE.md](docs/02_TECHNICAL_ARCHITECTURE.md) | 架构、技术选型、模块职责、数据与信任边界 |
| [03_DETAILED_DESIGN.md](docs/03_DETAILED_DESIGN.md) | 解析策略、模型协议、分类、命名、状态、API、执行算法 |
| [04_TEST_ACCEPTANCE.md](docs/04_TEST_ACCEPTANCE.md) | 测试矩阵、真实文件盲测、质量门槛、安全验收 |
| [05_AGENT_EXECUTION_TASK.md](docs/05_AGENT_EXECUTION_TASK.md) | 本地 AI Agent 分阶段实际开发及交付任务书 |
| [06_DECISIONS.md](docs/06_DECISIONS.md) | 已确认决策、建议默认值、待实验参数 |
| [specs/](specs/) | 可落地的初始 Schema、模型提示词模板；不是生产运行代码 |

优先级：用户后续明确指令 > AGENTS.md 中的安全与范围约束及已确认决策 > 产品需求 > 架构与详细设计 > 初始参数建议。任何改变安全边界、解析范围或产品目标的变更，先由用户确认；不得以实现便利自行放宽。

## 3. 交给本地 Agent 的方法

将本目录完整复制到新项目根目录（或将 docs、specs、AGENTS.md、README.md 放在空仓库中）。不要覆盖已有项目文件。打开本地 Codex / Claude Code 等 Agent，让其完整读取 AGENTS.md 和 docs/05_AGENT_EXECUTION_TASK.md，再按文档索引读取其余规范。首次执行从 P0 基线与依赖验证开始。禁止假定本机已具备 API 密钥、OCR 运行环境或真实测试样本。

## 4. 版本与验收声明

已锁定：两阶段流程、四种解析器、元数据文件不递归、结构化语义画像、先全局后归类、确定性命名、人工审核、仅复制、Python 核心优先、A2UI 后置、盲测验收。

本包新增的状态名、接口、数据结构及安全机制属于实现规范建议；具体依赖版本、模型、采样阈值及聚类参数需实测锁定。尚未安装依赖、编写产品代码或执行真实文件测试。未要求发布 GitHub、云端部署或修改任何既有项目。

---

## 5. 本地实现与运行（P0 基线，2026-12-22）

> 本节为实现落地信息；上文 1–4 节为原始设计交接规范。

### 5.1 环境要求与安装

- 已验证环境：macOS x86_64、Python 3.12.13、uv；Node 22.23.4 可用（P4 使用）。
- 隔离环境安装（不修改系统 Python）：

```bash
cd smart-file-organizer-v1
uv sync --frozen --all-groups        # 按 uv.lock 精确复现
.venv/bin/organizer doctor           # 环境自检，不打印密钥
.venv/bin/organizer doctor --json
```

- 依赖锁定：`pyproject.toml` + `uv.lock`（SHA-256 记录在 P0 验收报告中）。
- 关键依赖：Magika 1.0.3、MarkItDown 0.1.10（`pdf,docx,pptx,xlsx,xls`）、Pydantic 2.14.4、jsonschema 4.26.0、Pillow、requests、openai 3.74.1。
- OCR：按用户指令，影印/扫描版 PDF 与图片统一使用 **PaddleOCR-VL 云端 API**（`backend/ocr_cloud.py`，用户提供的脚本逻辑），不再安装本地 PaddleOCR/PaddlePaddle 重型栈，也不做 PDF 转图。文字版 PDF 由 MarkItDown 提取。
- LLM：`backend/llm/provider.py` 实现 `LLMProvider` 协议（OpenAI 兼容 chat completions）。默认目标 **MiniMax M3.1 Flash**（`base_url=https://api.minimaxi.com/v1`，`model=MiniMax-M3.1-Flash`）。MiniMax 忽略 `json_schema`，故用 `json_object` + 提示词内嵌 Schema + 本地 jsonschema 校验 + 最多一次纠正 + 传输错误退避重试；业务代码只依赖协议。
- 密钥：`PADDLEOCR_API_TOKEN`、`MINIMAX_API_KEY` 只从环境变量或本机 `~/.config/smart-file-organizer/credentials.env`（权限 0600）读取，不进仓库、日志和报告。

### 5.2 P0 合成夹具与验证

```bash
.venv/bin/python scripts/make_synthetic_fixtures.py      # 生成中文合成夹具 benchmarks/synthetic/p0/
.venv/bin/python scripts/p0_verify.py --run-id p0_20261222
.venv/bin/python -m pytest -q                            # 默认（不含远程调用）
.venv/bin/python -m pytest -q -m cloud                   # 远程调用：PaddleOCR-VL 云端 OCR + MiniMax LLM（合成夹具）
.venv/bin/organizer llm-check                            # 真实 LLM 结构化输出冒烟（MiniMax M3.1 Flash）
```

- 验收证据：`artifacts/acceptance/p0_20261222/`（`environment_report.md`、`p0_report.json`、`dependency_licenses.json`、`doctor.json`、`test_results_*.txt`）；LLM 接入证据：`artifacts/acceptance/llm_20261222/`（`llm_check.json`、`test_results_cloud.txt`）。
- 路径安全原语：`backend/security/safe_fs.py`。macOS 下 Python `os` 不提供 `open/link/mkdir/unlink` 的 `dir_fd`，因此通过 ctypes 调用 libc `openat/mkdirat/linkat/unlinkat`，逐级 `O_NOFOLLOW` 遍历，发布使用原子 `linkat`（目标存在即 `EEXIST`，绝不覆盖）。已用单元测试覆盖路径穿越、符号链接、并发竞争与只读预检。

### 5.3 支持矩阵（P0 实测）

| 类型 | 处理 | 实测结果 |
|---|---|---|
| 文字版 PDF | MarkItDown（pdfminer.six） | PASS，中文可提取 |
| 影印/扫描 PDF | MarkItDown 检测文本不足 → PaddleOCR-VL 云端 API | PASS，中英文准确 |
| 图片（png/jpg） | PaddleOCR-VL 云端 API | PASS |
| docx / xlsx / pptx | MarkItDown | PASS |
| 旧版 .xls | MarkItDown `[xls]`（xlrd） | PASS |
| 旧版 .doc / .ppt | MarkItDown 无转换器 → MetadataExtractor（METADATA_ONLY） | 明确降级，不追加重型解析器 |
| 压缩包 / 可执行文件 | MetadataExtractor 仅元数据 | 禁止走 MarkItDown（实测 MarkItDown 会列出 zip 内部清单） |
| 文本 / JSON / CSV / 代码 | TextExtractor（P1 实现） | 夹具已备 |

### 5.4 待定参数（P0 未锁定）

PDF 文本充分性阈值（初始 100 有效字符 / 5% 乱码）、OCR 页预算、模型输入预算 2500 Token、聚类阈值等均按 `docs/06_DECISIONS.md` 作为初始建议，需在 P1/P2 开发集实测后锁定，不视为已验收性能。

---

## 6. P1 分析基础与结构化画像（2026-12-22）

### 6.1 代码模块

| 模块 | 职责 |
|---|---|
| `backend/domain/models.py` | `FileRecord` / `ExtractionResult` / `Segment` / `DocumentProfile` 与状态枚举 |
| `backend/storage/` | SQLite 连接、前向迁移（`migrations/001_init.sql`）、`Store` 仓储（tasks/files/extractions/profiles/llm_cache/llm_calls/consents） |
| `backend/scanner/scanner.py` | 递归扫描、稳定排序、流式 SHA-256（读前后 stat 校验，变动重试一次）、Magika 识别；符号链接/非普通对象/`.app` 包目录/应用私有目录显式排除并记录 |
| `backend/extractors/` | 四路解析器：`markitdown_ext.py`（docx/xlsx/pptx/xls）、`pdf.py`（MarkItDown + 文本充足度门槛 + PaddleOCR-VL 回退 + 页预算）、`text.py`（限量读取、编码检测）、`metadata.py`（压缩包/可执行/音视频/旧版 doc·ppt/未知）；`router.py` 按 Magika+扩展名路由并记录扩展名不一致 warning |
| `backend/profiling/prompts/` | 从 `specs/prompts.md` 拆分的版本化提示词资源（P01–P04），版本 = `名称@内容SHA256前12位` |
| `backend/profiling/sampler.py` | Token 预算采样（短文本完整；长文本确定性头/中/尾采样；单段超长截断并标记 `[...]`；记录省略片段 ID） |
| `backend/profiling/privacy.py` | 远程输入前密钥/令牌/私钥/密码脱敏（策略版本 `privacy-v1`），不记录命中值 |
| `backend/profiling/evidence.py` | 证据校验（segment/metadata 引用、quote 归一化匹配、locator 一致）、关键事实字段无证据即剔除、basis 一致性、`needs_review` 标记 |
| `backend/profiling/profiler.py` | 采样 → 缓存键 → LLM → 校验 → 缓存/调用日志；Schema 附加长度/数量约束 |
| `backend/pipeline/analyze.py` | 分析流水线：扫描 → 解析 → 画像；逐文件检查点、取消、断点恢复、隐私同意门控；不触碰源目录与任何目标目录 |

### 6.2 CLI（只分析，不整理）

```bash
# 本地解析（不远程调用）：完成后停在 PAUSED / REMOTE_CONSENT_REQUIRED
.venv/bin/organizer analyze --source /path/to/dir --goal "整理医疗设备采购资料"

# 记录远程处理同意后分析（采样文本 → MiniMax，扫描件/图片 → PaddleOCR-VL）
.venv/bin/organizer analyze --source /path/to/dir --goal "..." --consent-remote

# 断点恢复（同一 task，不重复已完成文件的模型调用）
.venv/bin/organizer analyze --task <task_id> --consent-remote

.venv/bin/organizer status  --task <task_id> [--json]
.venv/bin/organizer files   --task <task_id> [--status PROFILED] [--json]
.venv/bin/organizer profile --task <task_id> --file-id <file_id> [--json]
.venv/bin/organizer cancel  --task <task_id>
.venv/bin/organizer prompts [--json]
```

数据默认存于 `~/Library/Application Support/smart-file-organizer/organizer.sqlite`，测试可用 `ORGANIZER_DATA_DIR` 覆盖。

### 6.3 关键实现决策

- **隐私同意门控**：未授权远程处理时只做本地解析（OCR 回退文件标记 `OCR_NOT_CONSENTED`），随后停在 `PAUSED`，不调用任何远程接口、不生成画像；加 `--consent-remote` 恢复后自动重试此前因未同意跳过的 OCR 文件。
- **证据校验**：`source_ref` 接受 `original_name` 或 `metadata.original_name`；嵌套字段接受叶名别名（如 `contract_number` → `identifiers.contract_number`）；伪造/不连续 quote、错误 locator 一律剔除并置 `needs_review`；日期、编号、版本、型号等关键事实字段无有效证据时置空并记录 `UNVERIFIED_FIELD_REMOVED`。
- **缓存键**：`sha256(内容 SHA-256 + 实际类型 + 解析方法/状态/版本 + 发送内容摘要 + 采样策略 + 提示词版本 + Schema 版本 + 模型/端点/温度/输出预算 + 输入预算 + 隐私策略版本)`。`file_id` 不参与键；命中时服务端重新写入当前 `file_id`。内容相同但路径/名称不同 → 摘要不同 → 不命中。
- **失败不伪造**：LLM 超时/限流/Schema 两次失败 → 文件 `ERROR` + `MODEL_FAILED:<code>` 并写入 `llm_calls`，不产生画像；OCR 不可用 → 降级 `METADATA_ONLY` 并保留 warning；损坏文档 → `FAILED`。
- **提示词注入**：文件文本仅作为 JSON payload 的 data 字段发送，系统提示词固定并声明 payload 为不可信数据；模型输出经 Schema（`additionalProperties: false`）与证据校验后才能落库，无法生成 approval/路径/执行指令。

---

## 7. P2 全局分类、审核与命名（2026-12-22）

> 详细验收记录见 [docs/09_P2_CLASSIFICATION.md](docs/09_P2_CLASSIFICATION.md)。

### 7.1 代码模块

| 模块 | 职责 |
|---|---|
| `backend/storage/migrations/002_p2.sql` | 新表 `taxonomies` / `decisions` / `naming_policies` / `reviews` / `plans` |
| `backend/classification/normalize.py` | 标签归一化（同义词合并、保留原始值映射与变更数） |
| `backend/classification/features.py`、`clustering.py`、`metrics.py` | 结构化特征向量、平均链接层次聚类（`structured-cosine-average-v1`）、pairwise/purity/覆盖指标 |
| `backend/classification/embeddings.py` | 本地哈希 embedding（离线对照）与 OpenAI 兼容远程 embedding（默认禁用，需同意 + Key） |
| `backend/classification/taxonomy.py` | P02 生成、Schema/业务校验与一次修复、服务端类别 ID、编辑/合并/拆分、版本与确认、乐观锁 |
| `backend/classification/classify.py` | 规则基线（叶子类别 + include/exclude 打分 + margin）、P03 模型复核（仅元数据/弃权/冲突项）、证据引用规范化与复核标记、决策落库 |
| `backend/classification/review.py` | 审核队列、普通项批量确认、异常显式 `set_category` / `skip` / `confirm`、重名处理、`reviews` 审计 |
| `backend/naming/policy.py`、`naming.py` | 命名策略与确定性命名：字段白名单、缺失回退（不补造）、非法字符清理、扩展名保留、重名稳定 `_02` |
| `backend/planning/plan.py` | OperationPlan 草稿、规范摘要、目标/冲突校验、`NO_OPERATION`/`PARTIAL`/`READY` 判定；只读 |
| `scripts/p2_verify.py` | 合成开发集 + 真实模型验收（9 项检查，输出报告与对照物） |
| `tests/p2/` | 51 项自动化测试（T-09—12、T-20） |

### 7.2 CLI（分析/审核/预览，均不整理文件）

```bash
# 生成、查看、编辑、确认分类树（编辑文件为 JSON，路径或 '-' 读 stdin）
.venv/bin/organizer taxonomy --task <task_id> --generate
.venv/bin/organizer taxonomy --task <task_id> --version 3
.venv/bin/organizer taxonomy --task <task_id> --edit edits.json --expected-revision <rev>
.venv/bin/organizer taxonomy --task <task_id> --confirm 3 --expected-revision <rev>

# 归类（默认规则基线 + 必要的 P03 复核；--no-model 只用规则，不发起远程调用）
.venv/bin/organizer classify --task <task_id> [--no-model] [--force]

# 审核：普通项批量确认；异常项逐项显式解决
.venv/bin/organizer review --task <task_id> --queue
.venv/bin/organizer review --task <task_id> --confirm-all --expected-revision <rev>
.venv/bin/organizer review --task <task_id> --file-id <fid> --action set_category --category <cat_id>
.venv/bin/organizer review --task <task_id> --file-id <fid> --action skip
.venv/bin/organizer review --task <task_id> --file-id <fid> --action confirm --name "自定义文件名.ext"

# 命名策略与计划草稿预览
.venv/bin/organizer naming --task <task_id> --show
.venv/bin/organizer naming --task <task_id> --set policy.json --expected-revision <rev>
.venv/bin/organizer plan   --task <task_id> --target-root /path/to/new_dir
.venv/bin/organizer plan-show --plan-id <plan_id>
```

默认模型参数：`max_output_tokens=16384`、`timeout_s=180.0`（`[llm]`）；分类/Embedding/命名参数见 `configs/config.example.toml` 的 `[classification]`、`[embedding]`、`[naming]`。

### 7.3 关键实现决策

- **两级分类**：规则基线直接对结构化画像打分（`rule_min_score=0.15`、`rule_margin=0.12`）；只有元数据类、规则弃权或冲突的文件才调用 P03 模型复核（受 `max_payload_profiles=40` 预算限制），其余不发起远程调用。
- **容器类别不自动归类**：有子类别的节点不进入候选；`exclude_rules` 只比对声明的文档类型 token，忽略复述自身词表的排除词（如"排除不属于采购合同的…"），避免误报冲突。
- **证据可追溯**：P03 的 `evidence_refs` 只接受画像证据字段名或 `evidence[i]`；模型写的描述性引用（`profile.evidence[title] (...): "quote"` 等）只有能解析到真实证据时才接受并规范化为字段名，否则丢弃并置 `NEEDS_REVIEW`。
- **保守且不丢文件**：每个扫描对象都有决策（含 `.app` 包目录、符号链接、损坏件、元数据件）。普通项可批量确认；异常项必须显式解决；用户已确认的决策不被重新归类覆盖（除非 `--force`）。
- **Taxonomy 版本化**：每次生成/编辑一条新版本，确认幂等；未确认分类树不允许归类。
- **Embedding 默认禁用**：开发集上 structured 与 local_hash 指标持平（pairwise F1 0.5854、purity 0.7），远程 Embedding 未运行且无收益证据，决策 `KEEP_EMBEDDING_DISABLED`。
- **计划只读预览**：`plan` 仅产出 `DRAFT` 快照与摘要 `digest`，检查目标目录不存在但不创建；不复制/修改/删除源文件；`outcome` 区分 `NO_OPERATION` / `PARTIAL` / `READY`。
- **P2 调整的模型预算**：`max_output_tokens` 8192→16384、`timeout_s` 60→180（P1 的 8192/60s 实测会截断 taxonomy JSON 并触发超时），提示词 `P02_taxonomy`、`P03_classify` 同步增加长度与证据引用规则（版本已变化）。

### 7.4 验收证据

`artifacts/acceptance/p2_20261222/`：`p2_report.json`、`p2_report.md`、`taxonomy.json`、`decisions.json`、`naming_comparison.json`、`plan_preview.json`、`dataset_manifest.json`、`test_results_default.txt`；运行日志 `artifacts/acceptance/p2_20261222_live.log`。

- 全量默认测试：`.venv/bin/python -m pytest -q` → **133 passed, 4 deselected**（`tests/p2` 51 项）。
- 真实验收脚本：`.venv/bin/python scripts/p2_verify.py --run-id p2_20261222 --provider live --resume` → 9/9 检查 PASS（合成开发集 18 对象，真实 MiniMax-M3.1-Flash）。
- 本次真实调用：taxonomy 1 次（9,306 tokens，194.3s）+ classify_file 3 次（10,540 tokens，46.7s），0 失败。

---

## 8. P3 安全执行内核（2026-12-22）

> 详细验收记录见 [docs/10_P3_EXECUTION.md](docs/10_P3_EXECUTION.md)。

### 8.1 代码模块

| 模块 | 职责 |
|---|---|
| `backend/storage/migrations/003_p3.sql` | `approvals`（每计划唯一、单次消费）、`executions`（每计划唯一）、`execution_items`（逐项状态日志） |
| `backend/storage/repository.py` | `claim_execution` 在 `BEGIN IMMEDIATE` 事务内原子写入 approval + execution + items + 审计并置任务 `EXECUTING`；执行/条目查询更新与取消标记 |
| `backend/security/session.py` | `LocalSessionStore`：仅回环 Origin、固定 UI 通道、TTL、CSRF 常量时间校验（供 P4 固定界面使用） |
| `backend/security/safe_fs.py` | 新增 `create_dir_exclusive`（严格排他建目录）、`unlink_beneath`、`hash_file_beneath` |
| `backend/execution/approval.py` | 唯一授权网关 `confirm_and_start`：校验会话/CSRF/Origin/显式确认 → 计划最新性/修订/摘要/评审/目标只读预检/空间 → 原子创建已消费 approval + execution |
| `backend/execution/executor.py` | `run_execution`（授权绑定校验、只读重验、排他建目标根、流式复制+哈希、临时校验、`linkat` 不覆盖发布、发布后校验、取消/失败停止）、`reconcile_execution`、`remaining_plan`、`cleanup_outputs`、`execution_report` |
| `backend/execution/errors.py` | 稳定错误码（`APPROVAL_REQUIRED/STALE/CONSUMED`、`SOURCE_CHANGED`、`TARGET_EXISTS`、`PATH_OUT_OF_SCOPE`、`RECOVERY_REQUIRED` 等） |
| `backend/cli/main.py` | 仅新增只读诊断命令 `executions`、`execution-report`；无任何确认/执行/清理命令，`--yes/--force/--auto-approve` 被拒绝 |
| `scripts/p3_verify.py`、`tests/p3/` | 隔离临时目录验收脚本与 31 项测试 |

### 8.2 CLI（只读诊断）

```bash
.venv/bin/organizer executions --task <task_id> [--json]
.venv/bin/organizer execution-report --execution-id <execution_id> [--json]
```

确认与执行**只能**由固定可视化界面的「确认并开始整理」调用 `confirm_and_start` 触发（P4 实现）；P3 通过测试与 `scripts/p3_verify.py` 的测试专用会话夹具走同一网关代码路径在隔离临时目录验证。

### 8.3 关键实现决策

- **唯一授权入口与单次消费**：`confirm_and_start` 必须同时收到有效回环会话、CSRF、Origin、`confirmation=True`；approval 的创建、消费与 execution/items 写入在同一个 `BEGIN IMMEDIATE` 事务内完成，`plan_id` 唯一约束 + 并发检查保证双击/重放/并发至多产生一个执行。
- **冻结计划绑定**：确认与执行都重新计算 canonical digest 并核对计划最新性、任务 revision、评审完成与 `DRAFT` 状态；任何分类/命名/目标/revision 变化都会使旧计划与旧确认失效。
- **只读预检先于创建**：确认阶段只做目标只读预检，不建目录；执行器在 `mkdirat` 目标根之前再次对全部 COPY 源做流式 SHA-256/大小校验并重跑目标预检；零 COPY 计划直接 `COMPLETED / NO_OPERATION`，不产生空目录。
- **COPY only 与不覆盖**：源只读、不跟随符号链接；内容写入目标根内独占临时文件 → fsync → 重新校验 → `linkat` 原子发布（目标存在即 `EEXIST`，绝不覆盖）→ 重新读取已发布文件校验摘要；每步落库日志。
- **失败即停与显式恢复**：安全冲突/IO 失败停止后续项并保留已完成结果；`reconcile_execution` 只读对账，按摘要认领可证明的已发布输出、清理本次未发布临时文件、不可证明项标 `RECOVERY_REQUIRED`；中断执行再次运行直接 `RECOVERY_REQUIRED`，绝不自动续跑；`remaining_plan` 生成新的 DRAFT（已校验项 `ALREADY_VERIFIED`、未决项 `PREVIOUS_ATTEMPT_UNRESOLVED` 使计划 INVALID），必须重新确认。
- **显式清理**：`cleanup_outputs` 需确认 + 会话，只删除本执行未修改的自有副本，已修改或非自有文件拒绝并保留；不暴露于 CLI。
- **报告闭合**：计数闭合、计划/实际字节、耗时、审批绑定、源与输出重新哈希完整性；报告不含文件正文与密钥。

### 8.4 验收证据

`artifacts/acceptance/p3_20261222/`：`p3_report.json`、`p3_report.md`、`plan_full_copy.json`、`execution_report_full_copy.json`、`execution_report_recovery.json`、`evidence_summary.json`、`test_results_default.txt`、`test_results_p3.txt`；运行日志 `artifacts/acceptance/p3_20261222_live.log`。

- 全量默认测试：`.venv/bin/python -m pytest -q` → **164 passed, 4 deselected**（`tests/p3` 31 项）。
- 验收脚本：`.venv/bin/python scripts/p3_verify.py --run-id p3_20261222` → **10/10 检查 PASS**（全量复制、无操作、崩溃恢复、源篡改四场景，隔离临时目录）。

---

## 9. P4 固定可视化工作台（2026-12-22）

> 详细验收记录见 [docs/11_P4_WORKBENCH.md](docs/11_P4_WORKBENCH.md)。

### 9.1 安装、构建与启动

```bash
# 后端依赖（已包含 fastapi / uvicorn）
uv sync

# 前端依赖与生产构建（生成 frontend/dist，被 .gitignore 忽略）
cd frontend && npm install && npm run build && cd ..

# 启动本地工作台（仅回环，同源提供 API 与前端；默认 http://127.0.0.1:8765/）
.venv/bin/organizer serve --host 127.0.0.1 --port 8765
# 不自动打开浏览器 / 指定其他前端构建目录
.venv/bin/organizer serve --no-browser --frontend-dist frontend/dist
```

- `organizer serve` 拒绝非回环 host（退出码 2）；CLI 仍不提供任何 `confirm/execute/approve/--yes` 入口，确认与执行只能由固定界面完成。
- 前端构建产物 `frontend/dist/` 不入库；首次运行前需先 `npm run build`，否则访问页面会返回 503 `FRONTEND_NOT_BUILT`。

### 9.2 工作台页面

| 步骤 | 页面 | 能力 |
|---|---|---|
| ① 任务与分析 | `#/task/<id>` | 填写源目录与业务目的、查看远程数据范围并显式勾选同意、创建任务、开始/继续/停止分析、查看进度与计数、已有任务列表 |
| ② 分类审核 | `#/task/<id>/review` | 生成/编辑/确认分类体系；开始归类；三栏审核（分类树 + 文件列表 + 文件详情：画像、证据、解析片段、目标名称）；批量确认建议项、逐项处理待审核项、跳过；命名规则编辑 |
| ③ 整理预览 | `#/task/<id>/preview` | 选择目标目录并生成冻结计划（只读预检）；摘要卡（版本、摘要、COPY/SKIP、预计空间、阻塞原因）；全量文件映射表（筛选仅影响查看）；固定按钮「确认并开始整理」 |
| ④ 执行与报告 | `#/task/<id>/execution` | 状态/结果/计数闭合、进度条、逐项结果与 SHA-256；对账（不自动续跑）、生成剩余计划（需重新确认）、取消执行、清理本次已发布副本（需确认）；下载 JSON/CSV 报告 |

### 9.3 代码模块

| 模块 | 职责 |
|---|---|
| `backend/api/app.py` | FastAPI 应用工厂：回环 Host/Origin/Sec-Fetch-Site 中间件、安全响应头与 CSP、统一错误信封、`/api/v1` 路由、SPA 静态托管、`serve_main` |
| `backend/api/schemas.py` | 请求模型（`extra="forbid"`、`StrictInt`/`StrictBool`） |
| `backend/api/service.py` | 任务/文件/分类体系/元数据/执行视图与 CSV 报告；筛选与搜索只读 |
| `backend/api/jobs.py` | 进程内后台作业（analyze / taxonomy_generate / classify / execute），活跃同目标作业复用 |
| `backend/api/context.py`、`errors.py` | 线程本地 Store 池、会话、作业与错误码→HTTP 映射 |
| `backend/cli/main.py` | 新增 `serve` 子命令（唯一新增命令） |
| `frontend/src/` | React 19 + TypeScript 四个页面与三个编辑/详情组件、`api.ts`（会话/CSRF 内存态、错误处理） |
| `tests/p4/` | 12 项 API 流程与安全测试；`e2e_server.py`、`seed_interrupted.py` 为 E2E 测试夹具 |
| `frontend/e2e/` | Playwright 真实浏览器 3 条用例与助手 |
| `scripts/p4_verify.py` | 一键验收驱动（pytest + 构建 + E2E + CLI 检查 → `p4_report.{json,md}`） |

### 9.4 安全边界（P4）

- **同源回环**：服务仅绑定 `127.0.0.1`/`localhost`/`::1`；API 拒绝非回环 `Host`、非回环 `Origin`、`Sec-Fetch-Site: cross-site`。
- **会话与 CSRF**：`POST /api/v1/session` 需回环 `Origin`；HttpOnly + SameSite=Strict cookie；CSRF token 仅存前端内存；除 `health`/`session` 外所有端点需会话 + `X-CSRF-Token`；TTL 3600s。
- **固定确认入口**：`POST /plans/{id}/confirm-and-organize` 只调用 P3 `confirm_and_start`（校验会话/CSRF/Origin/`confirmation:true`/计划最新性/修订/摘要/评审/目标只读预检），`confirmation` 必须是布尔 `true`（字符串被 422 拒绝）；计划变更后旧计划 `can_confirm=false`、旧确认返回 409。
- **响应加固**：API `no-store`、`nosniff`、`no-referrer`；前端 CSP 仅允许同源脚本/样式与 `data:` 图片；`/meta` 只暴露 provider/model/base_url/api_key_configured，不含密钥。
- **测试隔离**：确定性离线 provider 只在 `tests/p4/` 中，仅由 pytest 与 `tests/p4/e2e_server.py` 注入；生产 `organizer serve` 始终构造配置的真实 provider。

### 9.5 验收证据与复现

```bash
# 一键复现（pytest p4 + 全量 → 前端构建 → Playwright 真实浏览器 E2E → CLI 检查）
.venv/bin/python scripts/p4_verify.py --run-id p4_20261222
# 仅浏览器 E2E
cd frontend && npx playwright test
```

`artifacts/acceptance/p4_20261222/`：`p4_report.json`、`p4_report.md`、`pytest_p4.txt`、`pytest_all.txt`、`frontend_build.txt`、`e2e_output.txt`、`screenshots/`（21 张关键状态截图：任务/审核/预览/确认/执行/旧计划失效/中断对账/剩余计划）。

- 全量默认测试：`.venv/bin/python -m pytest -q` → **176 passed, 4 deselected**（`tests/p4` 12 项）。
- 浏览器 E2E：`npx playwright test` → **3 passed**（P4-E2E-01 全流程 + 确认前无写入 + SHA 校验；P4-E2E-02 改计划后旧确认失效；P4-E2E-03 中断不自动整理 → 对账 → 剩余计划 → 重新确认）。
- 验收脚本：`.venv/bin/python scripts/p4_verify.py --run-id p4_20261222` → **PASS 8/8**（含真实 `organizer serve` 拒绝非回环 host、无确认/执行快捷子命令、同源 SPA/API 与会话校验）。

### 9.6 已知限制

- E2E 使用确定性离线 provider（不调用远程 LLM/OCR），验证工作台流程与安全语义；真实模型质量与盲测属 P5。
- 浏览器证据为截图 + 断言 + 报告，未录制视频。
- 后台作业为进程内线程；服务重启后分析需重新触发/恢复，执行中断由对账与剩余计划流程处理（不自动续跑）。
- 会话存储为内存态，服务重启后前端自动重建会话；V1 定位单机回环单用户。

## 10. P5 真实开发集与盲测验收（2026-12-23）

- 数据：`~/Downloads` 只读副本匿名化 200 份（dev 99 / blind 101），标签运行前锁定（`p5_labels_locked.json`，digest `c728d150…`）；映射只在本地 `tmp/private_mapping.json`。
- 模型：`MiniMax-M3.1-Flash` + `reasoning_effort=medium`（`backend/config.py` `LLMConfig.reasoning_effort`，由 `provider.py` 透传，画像缓存 key 纳入）；OCR 为 `PaddleOCR-VL-1.8`。
- 运行：`scripts/p5_run.py --split dev|blind` → `scripts/p5_review_execute.py --split dev|blind` → `scripts/p5_evaluate.py` → `scripts/p5_report.py` → `scripts/p5_verify.py`。
- 首轮（`p5_20261222`）：**CONDITIONAL**（安全门全过；质量门 Q-03 82.98%、Q-04 60.64%、Q-05 89.63%、Q-06 28.72% 未达标）。证据：`artifacts/acceptance/p5_20261222/`。
- 质量门修复（确定性规则层 `det-v2` 优先、证据强制追溯 `trace-v1`、429 退避/重试、提示词纪律）后，用**同一份锁定数据集与标签**复测（`p5_20261223`）：**PASS** —— blind Q-01 100% / Q-02 98.94% / Q-03 97.87% / Q-04 90.43% / Q-05 100% / Q-06 7.45% / Q-07–Q-10 全过，Q-10 违规 0；dev 对照 Q-04 81.52%（14 份同名文件按规则进人工审核 + 2 份 legacy `.doc` 无法解析）。详见 `docs/12_P5_BLIND.md` 第 6 节与 `artifacts/acceptance/p5_20261223/p5_report.md`。
- 测试：`.venv/bin/python -m pytest -q --basetemp=.pytest_tmp_r7` → 211 passed, 4 deselected。
