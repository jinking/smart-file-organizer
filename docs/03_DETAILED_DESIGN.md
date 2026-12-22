# 03｜详细开发设计

版本：V1.0 · 2026-12-22

本文给出可实施的数据契约、算法、API 和执行规范。具体依赖 API 及性能参数需要 P0/P1 实测后锁定，不得把本文的伪代码视为已运行代码。

## 1. 业务对象与持久化

所有业务 ID 使用不可猜测的 UUID 或等价稳定标识；时间以 UTC ISO 8601 保存、界面本地化显示；原文件名保留原始 Unicode。数据库启用外键及迁移。模型返回 ID 必须由服务端匹配，不允许模型新增真实文件记录。

| 对象/表 | 最小字段 | 约束 |
|---|---|---|
| OrganizationTask/tasks | id, source_root, target_root, goal, phase, state, revision, config_digest, created_at | 每次影响计划的修改增加 revision |
| FileRecord/files | id, task_id, original_name, relative_path, detected_type, size, mtime_ns, created_at?, sha256?, status, duplicate_group? | task+relative_path 唯一；非普通对象记录跳过原因 |
| ExtractionResult/extractions | file_id, method, status, text_ref?, segments, metadata, warnings, extractor_version, input_digest | 解析状态与业务状态分开 |
| DocumentProfile/profiles | file_id, document_type, title, summary, domain, business_purpose, topics, entities, dates, identifiers, version, keywords, evidence, basis, needs_review, review_reasons | 见 specs；语义画像不是最终类别 |
| Taxonomy/taxonomies | id, task_id, version, primary_dimension, categories, rationale, status, input_digest | 不可变版本；树无环；category_id 稳定；父节点存在 |
| ClassificationDecision/decisions | file_id, taxonomy_id, taxonomy_version, category_id?, candidates, rationale, evidence_refs, review_state | 同一活动分类版本每文件一个决定 |
| NamingPolicy/naming_policies | id, task_id, version, templates, separator, fallback_rules | 模板字段白名单 |
| ReviewRecord/reviews | id, task_id, subject_id, action, before, after, actor, timestamp, revision | 人工修改追加记录；不伪造模型为用户 |
| OperationPlan/plans | id, task_id, revision, taxonomy_version, naming_version, source_root, target_root, entries, digest, validation_status | 冻结快照，不原地修改 |
| ApprovalRecord/approvals | id, task_id, plan_id, revision, digest, session_id, actor, confirmed_at, consumed_at?, revoked_at? | 仅固定 UI 确认入口创建；单次消费 |
| ExecutionLog/executions | id, plan_id, approval_id, state, started_at, finished_at, error? | task 单活执行；恢复不自动续跑 |
| ExecutionItem/execution_items | execution_id, file_id, source_rel, target_rel, expected_sha256, actual_sha256?, state, error?, bytes_written, owned_output_ref? | 每条复制及发布都有持久化日志 |

建议原始内容与用户手工修订分别存储，手工修订不覆盖模型原始结果。保留版本和差异；分类更新不触发无关文件重新解析。

### 1.1 状态机

任务级状态（避免将阶段与单文件状态混用）：

```text
NEW -> ANALYZING -> REVIEW_READY -> PLAN_READY -> EXECUTING -> COMPLETED
         |             ^             |             |            
         +-> PAUSED ---+             +-> STALE ----+-> PARTIAL / FAILED / CANCELLED
```

- ANALYZING：扫描、解析、画像、聚类、分类草稿。暂停可从持久化检查点恢复；不能直接到 EXECUTING。
- REVIEW_READY：用户调整分类、命名、跳过项。全部扫描结果（包括失败）均已记录。
- PLAN_READY：不可变计划已生成，预检通过，等待用户主动确认。预检不创建目标目录。
- STALE：源快照或计划内容发生变化，需重新分析受影响对象或生成计划；任何旧确认失效。
- EXECUTING：固定 UI 确认通过且批准已原子消费。执行失败、取消或断电进入 PARTIAL/FAILED/CANCELLED；重新启动不得自动复制。
- COMPLETED：所有计划 COPY 均已发布且校验通过，SKIP 显式计数；无 COPY 时展示无操作计划，不产生空整理目录。

单文件处理状态：DISCOVERED / EXTRACTED / PROFILED / CLASSIFIED 或显式 ERROR、SKIPPED；解析状态：SUCCESS、PARTIAL、METADATA_ONLY、UNKNOWN、FAILED；审核状态：PROPOSED、NEEDS_REVIEW、USER_CONFIRMED、SKIPPED；复制状态：PENDING、COPYING、VERIFIED、FAILED、CANCELLED、NOT_RUN。已发布但日志未确认的副本单列 RECOVERY_REQUIRED，不能直接标为成功或覆盖。

## 2. 文件扫描与路由

扫描授权源目录的普通文件。稳定排序后生成 FileRecord，流式读取计算 SHA-256，记录读取前后 size/mtime；变动时重试一次或标记不稳定。不能读的文件仍记录错误。排除应用私有数据、目标目录（本就必须与源不嵌套）、符号链接及系统特殊对象；列出排除原因和计数。硬链接记录为独立路径，不能因相同 inode 自动删除。`.app` 等包目录不递归；V1 可记录整体元数据并明确跳过复制，待有安全包复制能力再扩展。

类型路由优先根据 Magika 检测结果并结合扩展名；容器签名无法区分 Office 与普通压缩包时，可使用可信扩展名和解析器识别结果，但不能对未知归档进行通用解压或遍历。扩展名与实际类型明确不一致时标记 warning，默认不改扩展名。文本编码无法可靠解码则降级；不使用任意二进制 `strings` 扫描。

| 路由 | 处理 | 失败时 |
|---|---|---|
| Office（常见 docx/xlsx/pptx；旧格式实测） | MarkItDown | METADATA_ONLY 或 FAILED，保留原因，不追加深度解析 |
| PDF | MarkItDown；有效文本不足才 OCR | 保留可用文本及 PARTIAL，或 FAILED / METADATA_ONLY |
| 图片 | PaddleOCR | 无文字时 METADATA_ONLY，不推断图像内容 |
| 纯文本、代码、JSON/YAML/CSV/XML 等 | TextExtractor，限量读取、编码判断 | PARTIAL / METADATA_ONLY，保留原因 |
| 压缩包、二进制、可执行、音视频 | MetadataExtractor | 仅元数据；不解包、不运行、不转录 |
| 未知类型 | MetadataExtractor | UNKNOWN，进入待审核 |

对 PDF 初始采用简单文本充足度门槛：可打印非空字符数与乱码比例，短文件不直接判坏；可获得页数时参考字符/页。初始实验可从 100 个有效字符、乱码比例 5% 开始，均为待校准参数。混合扫描与文本页不做逐页融合；无法判断覆盖程度时提示风险。OCR 可先处理受预算约束的代表页（如首 3 页与末页，能获取页数时），记录实际页号及未处理范围；必要时用户手动扩大预算。PaddleOCR 的 PDF 输入能力必须实测；若需将页面转成图像，只引入最小转换能力，不用于 PDF 增强结构提取。不要把采样识别标为全文成功。

ExtractionResult 文本由片段构成：segment_id、text、locator（页码/行号/Markdown 段落等真实可用定位）、source_method。无法得到页码时用段落定位，不伪造。状态 SUCCESS 指满足当前提取策略且未发现明显丢失；PARTIAL 指已知截断、采样或不完整；不声称还原全文。元数据仅包括真实可读字段：名称、相对路径、检测类型、大小、时间、指纹；可执行文件和压缩包同样处理，不读取内部文件清单或版本资源。

## 3. 内容采样与模型调用

采样器输入 ExtractionResult，输出编号片段及元数据。短文本在预算和隐私策略内完整使用；长文本依次采样标题/目录、开头、代表性中间段落、表格及结尾。Office Markdown 结构无法获取时退化为头中尾采样。代码保留声明、注释、关键模块片段，不执行；Excel 优先 Sheet 名、列名、少量代表行。初始预算每文件 1000–3000 输入 Token（目标默认 2500），实际按模型 tokenizer 或保守估算记录。预算包含上下文与提示词时需明确区分。对不可靠画像允许最多一次补充采样（默认建议），避免无界调用。

LLMProvider 接口建议：

```python
class LLMProvider(Protocol):
    def generate_structured(self, *, task: str, system_prompt: str,
                            payload: dict, response_schema: dict,
                            timeout_s: float) -> StructuredResponse: ...
```

真实请求禁用工具执行，仅结构化数据。文件文本作为不可信数据封装，禁止其中的命令改变系统任务。检查 Schema、长度、ID、字段类型、未知字段、枚举、引用有效性。证据 quote 必须能在对应本地片段找到（允许明确记录的规范化空白比较），找不到则剔除并置 NEEDS_REVIEW；日期、型号、编号等无证据不进入自动命名。METADATA_ONLY 的证据仅引用 FileRecord 的实际字段，不可虚构正文。模型输出的自信程度不能等同实测概率。429/网络失败有限重试和退避，Schema 失败最多一次纠正请求，失败持久化并允许用户重试或跳过。配置预算上限及取消检查。

缓存键：内容指纹、实际类型、解析器版本、解析策略、采样策略、提示词版本、模型标识与配置、发送内容摘要及隐私策略版本；若使用文件名或路径，必须把这些上下文包含在输入摘要中。内容重复不代表语义画像可以无条件共享。缓存命中仍保留独立 file_id 与上下文记录。

## 4. 全局分类算法

输入：完整任务的 FileRecord、DocumentProfile 或显式失败/跳过记录、用户整理目标。禁止在所有文件均未得到可追踪状态时宣称完成全局分析。

### 4.1 候选发现

1. 规范化 Unicode、大小写、空白，归并明显同义标签；实体名称仅在证据充分或人工确认时归并，保留原值映射。
2. 形成分类特征：document_type、domain、topics、business_purpose、关键实体和摘要；明确 metadata-only 的特征弱于正文证据。
3. 先建立无 Embedding 的结构化标签规则基线；随后比较 Embedding + scikit-learn 层次聚类方案。建议初始 cosine 距离及 average linkage，距离阈值在开发集调参；不固定簇数，不直接将簇当作目录。空向量、孤立文件、超预算集合可保留未聚类状态。
4. 大批量时按确定性分组/候选簇压缩摘要，保留文件 ID、数量、代表项、例外项和孤立文件；禁止静默丢弃文件。防止模型上下文过长；按批次生成候选，再进行全局合并与覆盖校验。第一版目标规模建议 1000 文件，超过实测规模需提示限制或分批分析，不声称无限扩展。

### 4.2 Taxonomy 生成及确认

向模型提供全局摘要、代表文件画像、统计、候选簇、用户目标；默认建议一级以项目/类型/主体/主题中的一项为主。同级使用一致维度；不同层级允许不同维度。模型返回类别定义、纳入/排除规则、代表文件 ID、主维度和理由。程序验证无环、无重复同级名称（考虑大小写与 Unicode）、所有代表 ID 真实存在、类别数量/深度合理。初始建议深度 2–3 层，不强行生成空类别。用户可改分类策略、类别名及层级。保留版本，确认 Taxonomy 不等于授权执行。

### 4.3 最终分类

在用户确认的 Taxonomy 下，对每个可处理文件先用结构化字段和候选簇召回候选类别，再用规则/语义匹配，难例由模型复核。若无合适类别、证据不足、候选冲突，进入 NEEDS_REVIEW；严禁自创新类别。允许一个文件一个主归档位置，其他标签仅为检索/关联信息。用户可选择保留原名、调整类别或 SKIP；默认不复制同一文件到多个类别。类别修改使相关决策失效，重新审核受影响范围。不能稳定判断同一文件关系时保留候选而非硬合并。

自动提议与人工确认分离：普通建议允许在最终预览中批量确认；NEEDS_REVIEW 必须明确选择类别/名称或跳过。最终执行计划中不存在未决项。人工可根据真实文件或业务知识作出修订，证据来源标记 USER，不能冒充正文引用。

## 5. 命名引擎

大模型提取字段，程序按 NamingPolicy 拼接，不调用模型生成实际路径。建议模板：

| 类型 | 模板（字段不足时省略） |
|---|---|
| 普通文档 | date_document_type_title |
| 合同 | date_document_type_organization_document_number |
| 检测报告 | date_document_type_product_model |
| 企业资质 | organization_document_type |
| 会议纪要 | date_document_type_title |
| 代码、压缩包、可执行、未知 | 原名优先 |

模板由用户可视化配置；字段白名单，不允许表达式求值。缺失字段不填虚构值，全部缺失时保留原名。文件系统修改时间不当作签署日期。原始扩展名保留（`.tar.gz` 等复合后缀整体保留），除非未来单独授权且验证格式；V1 不转换格式。Unicode 规范化、非法字符/控制字符处理、Windows 保留名、尾部空格点、组件长度与完整路径限制以目标文件系统及保守跨平台规则验证。截断需保留后缀及稳定区别标识。对重名（含大小写及 Unicode 等价）生成稳定的候选后缀，如 `_02`，按稳定 file_id/相对路径排序，显示全部变更并等待确认。不得覆盖现有文件。

## 6. 计划构建、确认和安全执行（关键）

OperationPlan 持有完整任务文件集合：每项为 COPY 或 SKIP，包含 file_id、源相对路径、目标相对路径（SKIP 为 null）、源 SHA-256、大小、跳过理由。审批前所有阻塞项已解决；未参与操作的文件也可追踪。目标根目录必须由用户明确选择或确认，建议为源目录的同级新目录。V1 要求目标根目录尚不存在，目标父目录已存在且可写；不能与源目录、应用私有目录相等、嵌套或通过链接重叠。预检只读，不能用创建文件验证写权限；实际写入失败需安全停止。

计划摘要：对服务器生成的规范化 JSON（固定字段、稳定键序及条目序、UTF-8、明确 null、禁止 NaN）计算 SHA-256，涵盖 task_id/revision、源/目标根目录、分类版本、命名版本、全部 COPY/SKIP、源指纹与大小。摘要不包括自身、显示语言或非语义时间戳。服务端保存冻结快照。客户端显示摘要、版本及全量映射；按钮提交当前 plan_id/revision/digest，不能由客户端提交新的路径来替代冻结内容。

审批和执行伪代码：

```python
# only from the fixed visual review endpoint, with local session + CSRF
confirm_and_start(task_id, plan_id, revision, digest):
    check_local_session_and_explicit_confirmation()
    plan = load_frozen_plan(plan_id)
    check_current_revision_and_digest(task_id, plan, revision, digest)
    require_review_complete_and_preflight_valid(plan)
    # transaction: create approval, claim execution, consume approval once
    execution_id = transaction_claim_and_consume(plan, session)
    enqueue_organize(execution_id)  # never called by Analyze
    return execution_id

organize(execution_id):
    plan, approval = load_bound_execution(execution_id)
    require_consumed_valid_approval_for_this_execution(plan, approval)
    revalidate_all_sources_and_target(plan)  # read only before mkdir
    if no_copy_items(plan): return complete_noop()
    create_new_output_root_exclusively(plan.target_root)
    for item in plan.copy_items:
        if cancelled(): break
        validate_source_and_destination_again(item)
        # secure open: regular files, no symlink traversal, bound roots
        tmp = copy_to_exclusive_temp_inside_target(item)
        verify_stream_hash_and_source_snapshot(tmp, item)
        journal_ready_to_publish(item, tmp)
        publish_without_overwrite(tmp, item.destination)
        verify_published_hash_and_record(item)
    finalize_report_with_explicit_remaining_items()
```

安全实现要求：
- 执行前重新流式核对源 SHA-256；实际复制读取的内容也校验预期摘要，发现变更停止并标 STALE/PARTIAL。复制过程中不修改源文件。只允许普通文件和受控路径。
- 使用安全打开、目录句柄/不跟随链接等平台支持的手段减少检查到使用之间的竞态；每级目录检查、目标排他创建。目标发布用具备“不覆盖”语义的原子操作，例如在同一文件系统可验证的排他链接发布；禁止直接 `os.replace` 到可能已存在的目标。无法保证时明确不支持该环境并停止。
- 临时副本、发布前日志、发布后校验日志形成恢复记录。断电后核对日志及目标；仅在能证明属于本次执行且摘要相符时认领。无法证明的目标保留并标 RECOVERY_REQUIRED，不覆盖/删除。恢复剩余项重新预览、重新确认；已有输出根目录只允许受控恢复原任务，验证所有已发布路径与摘要，禁止混用未知目录。
- 默认遇到安全冲突停止后续复制；普通单文件 IO 失败策略为停止并报告（保持简单）。已成功结果保留。清理未发布临时文件仅限本次拥有的对象；用户确认后可清理已发布且未修改的本次副本，永不递归删除任意目录。
- 结果报告列明 COPY 成功、失败、未执行、SKIP 及原因；计数总和与发现范围一致，单列扫描排除项。记录执行耗时、字节量、验证摘要和原件保留结论。原件保留结论依据实际可验证数据，不宣称能保证外部进程没有修改文件。

## 7. API 契约（初始建议）

Base `/api/v1`，响应 JSON，错误 `code/message/details/request_id`。全部接口受本地会话限制；写操作校验 CSRF/Origin。异步任务返回 202 与 job_id，通过轮询或 SSE 查看进度；事件不能触发执行。以下路径可在实现时微调，但不得改变安全语义。

| 方法 / 路径 | 输入 | 输出/约束 |
|---|---|---|
| POST /tasks | source_root, goal, config | task_id, revision；校验授权根目录 |
| POST /tasks/{id}/analyze | revision, data_consent_id | job_id；不写源/目标 |
| GET /tasks/{id} | — | phase,state,counts,revision |
| GET /tasks/{id}/files | filter,page,sort | 文件及建议列表、状态 |
| GET /tasks/{id}/files/{file_id} | — | 画像、提取片段、证据、候选项 |
| GET /tasks/{id}/taxonomy | — | 最新分类草稿/版本 |
| PUT /tasks/{id}/taxonomy | expected_revision, categories, dimension | 新版本；影响项重新归类 |
| POST /tasks/{id}/taxonomy/confirm | revision, taxonomy_version | 固定分类版本，不授权执行 |
| PATCH /tasks/{id}/reviews | revision, file_ids, category_id?, name?, action | 审核结果、新 revision；批量原子校验 |
| PUT /tasks/{id}/naming-policy | revision, templates | 新 naming_version |
| POST /tasks/{id}/plans | revision,target_root | plan_id,digest,validation,counts；只读预检 |
| GET /plans/{id} | — | 冻结完整预览，可分页 |
| POST /plans/{id}/confirm-and-organize | revision,digest,confirmation=true | execution_id；唯一真实整理入口，拒绝不匹配/重复请求 |
| GET /executions/{id} | — | 执行进度、每文件结果 |
| POST /jobs/{id}/cancel | — | 请求停止；不自动删除成功文件 |
| POST /tasks/{id}/resume-analysis | revision | 仅恢复分析 |
| POST /executions/{id}/remaining-plan | — | 剩余计划草稿，必须重新人工确认 |
| GET /executions/{id}/report | format=json/csv | 实际结果报告 |

错误码至少包含 INVALID_SCHEMA、REVISION_CONFLICT、UNRESOLVED_REVIEW、SOURCE_CHANGED、PATH_OUT_OF_SCOPE、TARGET_EXISTS、INSUFFICIENT_SPACE、APPROVAL_REQUIRED、APPROVAL_STALE、APPROVAL_CONSUMED、MODEL_FAILED、EXTRACT_FAILED、UNSUPPORTED_FORMAT、RECOVERY_REQUIRED。HTTP 409 用于版本/冲突，422 用于字段不合法，403 用于无权限。重复确认请求只能返回原执行状态或拒绝，不能启动第二个执行。

## 8. 配置与可观测性

初始配置可包含 provider/model/base_url、input_token_budget=2500、request_timeout、retry_limit、concurrency、ocr_page_budget、file_size_limit、task_budget、clustering_threshold、max_taxonomy_depth、naming_templates。所有默认值在 docs/06_DECISIONS.md 分类为实验建议，P0/P1 锁定实际值。密钥引用环境变量，不保存明文到仓库。

每次分析记录：扫描覆盖、解析状态、实际提取方法、模型请求次数/Token/耗时、缓存命中、错误、聚类覆盖及人工审核数量。每次整理记录：计划摘要、用户确认时间、执行项目数、实际 SHA-256、失败和恢复。提供可导出的脱敏诊断报告。
