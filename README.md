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
