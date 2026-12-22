# 02｜技术架构文档

版本：V1.0 · 2026-12-22

## 1. 架构决策

采用本地单用户应用：React + TypeScript 固定界面，Python + FastAPI 本地服务，SQLite 本地数据库。核心引擎不依赖 Web、A2UI 或特定模型供应商。优先在用户本地 macOS 验证，其他系统兼容性以实测为准。

```mermaid
flowchart TD
    UI[React 工作台] --> API[FastAPI 本地 API]
    CLI[CLI 分析与诊断] --> AN[Analyze Service]
    API --> AN
    AN --> SC[Scanner + Magika]
    SC --> EX[四种 Extractor]
    EX --> PR[Profiler / Sampling]
    PR --> LLM[LLMProvider]
    PR --> CL[全局分类引擎]
    CL --> LLM
    CL --> NM[命名与审核服务]
    NM --> PL[PlanBuilder + Validator]
    UI --> AP[固定 UI 确认入口]
    AP --> AU[Approval Service]
    PL --> AU
    AU --> OR[Organize Service]
    OR --> FS[受限文件系统执行器]
    AN --> DB[(SQLite + 私有缓存)]
    CL --> DB
    PL --> DB
    AU --> DB
    OR --> DB
    A2[A2UI 可选适配器] --> NM
```

Analyze 与 Organize 是两个独立服务，不能由一个任务队列自动串接。分析结束只产生待审核草稿。审核服务可生成并校验计划，但只有 Approval Service 可接受最终可视化确认并发起 Organize。

## 2. 模块与依赖方向

| 模块 | 输入 | 输出 | 禁止职责 |
|---|---|---|---|
| scanner | 已授权源根目录、排除规则 | FileRecord、扫描异常 | 遍历压缩包、执行文件、修改原件 |
| type_detector | 文件有限字节、扩展名 | detected_type、判定依据 | 执行内容 |
| extractors | FileRecord | ExtractionResult | 直接分类、调用执行器 |
| profiling | ExtractionResult、采样策略 | DocumentProfile | 生成最终路径、编造证据 |
| llm | 结构化请求、Schema | 结构化响应、调用状态 | 工具调用、文件写入 |
| clustering | 全集语义画像 | 标签映射、候选簇 | 直接决定目标目录 |
| taxonomy | 候选簇、用户目标 | Taxonomy 草稿/版本 | 静默覆盖已确认体系 |
| classification | Taxonomy、DocumentProfile | ClassificationDecision | 任意创建类别 |
| naming | NamingPolicy、语义字段 | 名称建议、警告 | 直接操作文件 |
| review | 人工修改、分类及命名结果 | ReviewRecord、版本更新 | 将模型建议视为用户批准 |
| planning | 任务快照、审核结果 | OperationPlan、预检报告 | 创建输出目录 |
| approval | 固定 UI 提交的当前 plan_id/revision/digest | 服务端 ApprovalRecord | 自动确认、旧授权复用 |
| execution | 有效授权及冻结计划 | ExecutionLog、报告 | 运行模型命令、覆盖目标、删除源 |
| storage | 事务及持久化数据 | 查询、恢复、审计 | 泄露密钥 |
| a2ui_adapter | 审核上下文 | 受控动态界面建议 | 审批、文件系统权限 |

依赖规则：domain/contracts 不依赖 adapters；核心业务依赖抽象接口；文件系统、SQLite、OCR、LLM、HTTP 是适配器。React 不直接访问任意文件系统，模型和 A2UI 只能输出受校验的数据。

## 3. 技术选型及锁定规则

| 领域 | 选型 | 约束 |
|---|---|---|
| 语言 | Python、TypeScript | Python 版本根据 OCR 等依赖兼容性实测选择；Node 版本锁定 |
| 类型识别 | Magika | 读取有限内容，低可靠性时降级，不以扩展名覆盖明确冲突 |
| 文档解析 | MarkItDown | 常规 Office、PDF；不使用远程插件或额外增强解析 |
| OCR | PaddleOCR | 本地图片及扫描 PDF；若需要 PDF 转图，仅作 OCR 输入转换，不引入深度解析 |
| 文本/元数据 | Python 标准库 | 编码识别可选轻量库，必须记录失败；通用压缩包无内部清单 |
| Schema | Pydantic、JSON Schema | 结构化输出、严格校验与版本化 |
| 模型 | LLMProvider | 第一版一种真实支持结构化输出的 API；替换模型不改业务 |
| 向量与聚类 | Embedding 接口、scikit-learn | 首先验证结构化字段基线，层次聚类为默认候选；本地向量优先，远程向量需明确同意 |
| 存储 | SQLite | 外键、事务、迁移、唯一约束；应用私有缓存目录 |
| 后端 | FastAPI | 仅绑定回环地址，受控本地会话 |
| 前端 | React + TypeScript | 固定审核及确认流程；使用成熟组件但不强制某 UI 框架 |
| A2UI | 官方协议及 Renderer | MVP 后独立验证，锁定实测兼容的协议与 SDK 版本 |
| 测试 | pytest、前端测试及浏览器 E2E | Playwright 等可按兼容性选择，真实执行证据必需 |

官方仓库入口（供本地 Agent 核验；不代表本包已经安装或验证版本）：
- https://github.com/microsoft/markitdown
- https://github.com/PaddlePaddle/PaddleOCR
- https://github.com/google/magika
- https://github.com/scikit-learn/scikit-learn
- https://github.com/a2ui-project/a2ui 与 https://a2ui.org/

首次环境验证必须记录依赖实际版本、许可证、安装命令、普通 PDF/扫描 PDF/OCR 中文样本结果。旧 Office、TIFF、多页 PDF 等兼容性以运行结果为准；不可用时明确标注，不暗中加入替代重型解析器。

## 4. 本地存储与隐私

应用私有数据目录必须独立于源目录和目标目录。由配置指定，默认位于操作系统用户应用数据目录。结构建议：

```text
app-data/
  organizer.sqlite
  cache/extractions/
  cache/profiles/
  temp/ocr/
  reports/
  logs/
```

SQLite 记录任务、文件、解析元数据、语义画像、分类版本、计划、批准、执行明细和审核事件。大文本可存 SQLite 或私有内容寻址缓存；数据库保存引用及摘要。所有文件写入由应用私有存储服务负责，分析阶段禁止写输出根目录。分析临时 OCR 图像放应用私有临时目录，结束后清理。支持用户显式清除任务缓存，禁止误删源文件及已整理文件。日志默认记录 ID、错误码、耗时、Token、版本，不记录正文及密钥。

远程模型输入须先通过采样及隐私策略；文件名/相对路径也可能包含敏感信息。对检测出的凭证、访问令牌、私密字段默认屏蔽或跳过，不保证自动脱敏完全可靠。用户可选择禁止远程处理某个文件或整个任务。所有提供商调用及远程 Embedding 归入同一数据授权范围；授权改变时重新确认。无远程许可且无本地可用模型时，标记待分析，不假装有语义画像。

## 5. 本地安全边界

- HTTP 仅监听 127.0.0.1（IPv6 如启用也仅回环）；拒绝任意跨域，校验 Host、Origin、会话及 CSRF。生产前端与 API 同源；不能依赖前端禁用按钮作为安全控制。禁止通过局域网暴露。
- 初始授权根目录及目标位置由本地用户选定；请求传 file_id 或 plan_id，服务端从数据库获取已验证路径。拒绝客户端任意绝对路径读取/执行。
- 解析使用受限工作进程、文件大小/页数/运行时间/并发/磁盘预算；异常只影响单文件。不得执行文档宏、嵌入脚本或文件中的指令；不使用 shell 动态拼命令。必要依赖下载与实际解析分离，解析器不主动外传文件。
- 符号链接、路径穿越、源目标嵌套、设备文件、套接字、包目录等非普通对象明确处理或跳过。源目录下的符号链接不得跟随；输出路径逐级验证。不能实现安全不覆盖发布时阻塞执行。
- 计划确认授权存服务端，模型不可生成。防重复点击与并发执行：数据库事务保证每次批准只消费一次；同一任务只能存在一个运行实例。单用户环境不声称抵御已控制本机账户的恶意进程。

## 6. 项目结构

```text
smart-file-organizer/
  backend/
    domain/            # 类型、状态、业务契约
    scanner/
    extractors/        # markitdown, ocr, text, metadata
    profiling/
    llm/
    clustering/
    taxonomy/
    classification/
    naming/
    review/
    planning/
    approval/
    execution/
    storage/
    api/
    cli/
    a2ui_adapter/      # 后置
  frontend/src/
    workspace/
    components/
    review/
    preview/
    execution/
    a2ui/              # 后置
  specs/               # Schema、提示词
  configs/
  tests/{unit,integration,e2e,security}/
  benchmarks/          # 仅合成夹具和经授权的清单，不提交私密文档
  docs/
  AGENTS.md
  README.md
```

## 7. 运行方式

先交付 CLI 分析和计划预览，再交付固定 Web 工作台。建议命令契约：`organizer analyze --source ... --task ...`、`organizer status --task ...`、`organizer preview --task ...`、`organizer serve`。真实整理通过固定 Web 界面确认触发，不提供绕过审核的 CLI。开发测试可调用隔离测试执行器（必须与生产授权路径分离且无真实数据）。

## 8. A2UI 后置集成

只允许在分类策略建议、分类歧义对比、命名建议等非执行性审核中使用 A2UI。组件 Catalog 采用白名单；服务端校验 surface、组件、数据路径、事件名称和参数；只接受有业务含义的有限操作，例如 propose_category、review_selection。模型不生成任意 JS、文件路径执行指令或最终确认按钮。事件进入 Review Service，与普通界面修改使用相同校验和版本失效机制。

对照实验：用同一组冲突任务比较固定界面与 A2UI 的人工审核时间、正确率、可用性、模型耗时及失败率。未证明明显收益或 SDK 不兼容时保留固定界面，不阻塞 MVP。
