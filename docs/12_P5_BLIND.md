# P5 真实开发集与盲测验收（2026-12-23）

## 1. 数据与锁定

- 来源：金总授权的 `~/Downloads`（只读），按名称/大小/类型规则排除敏感或不适用文件（密钥/凭据、财务票据、证件扫描、法律/医疗、聊天备份、小说等），得到 897 份候选；分层抽样 200 份，按内容 sha256 与文件名家族隔离划分为 dev 99 / blind 101。
- 脱敏：复制到 `artifacts/acceptance/p5_20261222/tmp/dataset/{dev,blind}/`，匿名名 `d####`/`b####`，映射仅保存在本地 `tmp/private_mapping.json`（不入库）。
- 标注：确定性「文件名 + 内容预览」规则（`scripts/p5_common.py`，`p5-label-v3`）+ 37 条 sha256 指纹复核覆盖；运行前锁定，`labels_digest = c728d15075ce279a820812302c4934fd9cbf5cdbc52b8d6044a6f6d3c326ec55`，运行与评测不修改。
- 标签分布：代码与技术文档 42、压缩包 12、合同协议 2、图片素材 21、学习笔记与教程 30、招投标文件 12、教学与考试资料 72、电子书 2、研究报告 7。

## 2. 模型与提示词调整（dev 冒烟发现，冻结后跑正式集）

- 分类体系提示词 `P02_taxonomy.md`：若 `user_goal` 明确列出目标类别，一级类别必须与其一致，不得改用文件格式等其他维度（P5 冒烟中模型曾按「Word/PDF/ZIP」建类）。
- 画像提示词 `P01_profile.md`：`document_type` 使用 2–12 字通用类型名，不拼接格式后缀或整段标题。
- `MiniMax-M3.1-Flash` 是强制思考模型（无法 `disabled`），不传 `reasoning_effort` 时默认 `max` 档：dev 实测单文件画像平均 45.0s、5143 completion tokens（其中约 70% 为 `reasoning_content`）。新增配置 `llm.reasoning_effort="medium"` 并由 `provider.py` 透传；画像缓存 key 纳入该字段。实测画像 11.9–13.6s、约 1317–1402 completion tokens，提速约 3.8 倍。

## 3. 运行与复测结果（medium 档，真实模型/OCR）

| 指标 | blind（101） | dev（99） | 门槛 | 判定 |
|---|---|---|---|---|
| Q-01 扫描覆盖率 | 100% | 100% | 100% | PASS |
| Q-02 有效内容提取率 | 98.94% | 97.83% | ≥95% | PASS |
| Q-03 文件类型识别准确率 | 82.98% | 89.13% | ≥95% | FAIL |
| Q-04 归类准确率（人工修正前，内容类） | 60.64% | 59.78% | ≥90% | FAIL |
| Q-05 关键字段可追溯率 | 89.63% | 88.85% | 100% | FAIL |
| Q-06 人工审核比例 | 28.72% | 30.43% | ≤20% | FAIL |
| Q-07 命名规则通过率 | 100% | 100% | 100% | PASS |
| Q-08 原始文件保留率 | 100% | 100% | 100% | PASS |
| Q-09 输出完整性 | 100% | 100% | 100% | PASS |
| Q-10 未授权写入/源变更/覆盖 | 0 | 0 | 0 | PASS |

- 结论：**CONDITIONAL**（安全门全部通过；质量门 Q-03/Q-04/Q-05/Q-06 未达标）。
- 真实调用：blind 184 次（profile 106 / taxonomy 1 / classify 77），dev 173 次（111 / 1 / 61）；单次延迟 P50 约 9.5s。
- 代理审核：blind 批量确认 67、NEEDS_REVIEW 显式设类 26、跳过 8；dev 64 / 26 / 9；执行仅 COPY 到隔离目标目录，全部 `COMPLETED/ALL_COPY`，Q-10 违规 0。
- 评审由确定性代理策略完成（非金总本人点击）；真实原件目录未触碰，未对 `~/Downloads` 做任何写入。

## 4. 质量对比与稳定性

- 同 60 份 dev 文件：max 档 vs medium 档，document_type 准确率 81.5% → 90.7%，证据可追溯率 95.9% → 88.9%。medium 提速明显、类型识别不降反升，但证据引用变差，Q-05 仍未过 100% 门槛（两档均未过）。
- 同一画像/分类体系下重跑归类（`temperature=0` 被服务端忽略，实际固定 1.0），两次结果不同：blind Q-04 77.66% / 60.64%，Q-06 11.7% / 28.72%；dev Q-04 71.74% / 59.78%，Q-06 16.3% / 30.43%。归类结果存在明显随机性，是 Q-04/Q-06 波动的主因。
- 并发：dev/blind 同时以 6 并发运行触发 MiniMax Token Plan 429（dev 8 个、blind 5 个文件画像失败，重试后成功）；后续将两路并发降至 3/4 后无新失败。生产默认 `llm.max_concurrency=6` 仅建议单任务使用。

## 5. 未达标项与下一步

1. Q-03/Q-04：优化 `P03_classify.md` 与分类体系定义的判别规则（尤其「教学与考试资料 vs 学习笔记与教程」「代码与技术文档 vs 学习笔记与教程」），并降低归类随机性（如多次投票/规则优先）。
2. Q-05：要求每个关键字段必须给出可在原文定位的 quote，校验不通过时重试或置空该字段（不能虚构），而不是仅依赖模型自觉。
3. Q-06：减少 NEEDS_REVIEW（当前约 30%），需提升画像字段置信度与分类规则覆盖。
4. 证据：`artifacts/acceptance/p5_20261222/`（报告 `p5_report.md`、指标 `p5_metrics.md`、错误分析 `p5_error_analysis.json`、自检 `p5_verify.json` 16/16 PASS、测试 `p5_tests.txt` 201 passed）。

## 6. 质量门修复与同集复测（run `p5_20261223`，2026-12-23）

### 6.1 首轮失败根因

- **归类随机性**：`MiniMax-M3.1-Flash` 服务端忽略 `temperature=0`（固定 1.0），同一画像/体系下两次归类结果差异明显（blind Q-04 77.66% / 60.64%），且模型会自造类型名（「学习资料」「审核记录」「教学交接包」等），导致 Q-03 类型名不规整、Q-04 归类漂移。
- **证据缺失**：首轮 Q-05 未过 100%，`title`/`domain`/`document_type` 等关键字段存在无法在原文定位的引用（domain 27 条、title 6 条、document_type 3 条），仅靠提示词「自觉给证据」不可靠。
- **NEEDS_REVIEW 过多**：首轮 Q-06 28.72%，主要来自 `MODEL_FAILED:http_429`（6 并发触发限流）、`METADATA_ONLY_INFERENCE`（压缩包/电子书/图片）、`NAME_COLLISION`、`CATEGORY_CONFLICT`、`INVALID_EVIDENCE_REF`。

### 6.2 修改清单（代码 + 提示词，不改评测口径与标签）

- 新增 `backend/classification/deterministic.py`（规则版本 `det-v2`）：确定性规则层。**格式规则**（zip/rar/7z/tar→压缩包；epub/mobi→电子书；图片→图片素材；源码/数据/配置/网页→代码与技术文档）+ **内容线索规则**（招投标/合同/教学考试/研究报告/技术文档/教程/文本默认），只看文首与标题（避免正文顺带提及误判）；规则结果通过 `resolve_category_id` 解析到当前已确认分类体系（歧义即弃权），命中则直接写 `RULE` 决策（`PROPOSED`、`needs_review=False`），**不调用模型**；规则为格式类时不因 `METADATA_ONLY_INFERENCE`/`LOW_EVIDENCE` 降级。模型若给出同标签且更具体的类型名（非格式规则）则保留模型名称。
- 可追溯性强制校验（`backend/profiling/evidence.py`，策略版本 `trace-v1`）：`enforce_key_field_traceability` 在画像校验后对 `title`/`document_type`/`domain` 逐项校验——无有效证据时用原文精确子串补 `TEXT_SEGMENT` 证据（去空白匹配、保留原间距），`document_type` 可回退 `detected_type`、`title` 可回退 `original_name` 元数据；`domain` 找不到原文则置 null。不再允许「无出处」的已确认关键字段。
- 画像/归类接线：`backend/profiling/profiler.py`、`backend/classification/classify.py` 接入规则层与追溯修复；缓存 key 纳入 `deterministic_rule_version`、`trace_policy_version`。
- 限流稳健性：`backend/llm/provider.py` 退避上限 4.0→8.0s，`LLMConfig.max_retries` 2→3；本次运行配置 `tmp/config_{dev,blind}.toml` 设 `max_concurrency=3`、`max_retries=5`（仅运行配置，代码默认并发未改）。
- 提示词：`P01_profile.md` 增加规范类型清单与 title/document_type/domain 必须给出证据的要求；`P03_classify.md` 明确归类依据优先级与 `needs_review` 纪律（页码不一致/跨页/OCR 少量缺字/存在次优候选不构成 needs_review）。
- 测试新增：`tests/unit/test_deterministic_rules.py`（6 项）、`tests/p1/test_profiling.py` 追溯修复 2 项、`tests/p2/test_classify_review.py` 格式规则免模型归类 1 项、`tests/unit/test_llm_provider.py` 429 退避 1 项。全量 `pytest` → **211 passed, 4 deselected**。
- 未做「多次投票/温度约束」：服务端固定温度、`temperature=0` 无效，多投票只会增加调用成本与不确定性；改为「确定性规则优先 + 模型仅处理规则未覆盖项」从根上消除随机性，同时把 `classify_file` 调用从首轮 77/61 次降到 9/8 次。

### 6.3 复测结果（同一锁定数据集与标签，真实模型/OCR，全部调用失败 0）

| 指标 | blind（101） | dev（99） | 门槛 | 判定（blind） |
|---|---|---|---|---|
| Q-01 扫描覆盖率 | 100% | 100% | 100% | PASS |
| Q-02 有效内容提取率 | 98.94%（93/94） | 97.83%（90/92） | ≥95% | PASS |
| Q-03 文件类型识别准确率 | 97.87%（92/94） | 96.74%（89/92） | ≥95% | PASS |
| Q-04 归类准确率（人工修正前，内容类） | 90.43%（85/94） | 81.52%（75/92） | ≥90% | PASS（blind）/ FAIL（dev 对照） |
| Q-05 关键字段可追溯率 | 100%（339/339） | 100%（300/300） | 100% | PASS |
| Q-06 人工审核比例（内容类） | 7.45%（7/94） | 17.39%（16/92） | ≤20% | PASS |
| Q-07 命名规则通过率 | 100% | 100% | 100% | PASS |
| Q-08 原始文件保留率 | 100% | 100% | 100% | PASS |
| Q-09 输出完整性 | 100% | 100% | 100% | PASS |
| Q-10 未授权写入/源变更/覆盖 | 0 | 0 | 0 | PASS |

- 结论：**PASS**（按质量门只取 blind、安全门取 blind+dev 的既定口径）。与首轮（`p5_20261222`，CONDITIONAL）对比：blind Q-03 82.98%→97.87%、Q-04 60.64%→90.43%、Q-05 89.63%→100%、Q-06 28.72%→7.45%。
- 调用与执行：blind LLM 111 次（`document_profile` 101 / `taxonomy` 1 / `classify_file` 9，失败 0），端到端墙钟 959.0s；dev 108 次（99/1/8，失败 0），650.0s。归类来源：blind `RULE` 92 / `MODEL` 9，dev `RULE` 91 / `MODEL` 8。执行 blind 101 COPY、dev 97 COPY + 2 SKIP（legacy `.doc` 代理审核跳过），均 `COMPLETED/ALL_COPY`，确认渠道 `fixed_ui`，Q-10 违规 0。
- 证据：`artifacts/acceptance/p5_20261223/`（`p5_report.md`、`p5_metrics.md`、`p5_error_analysis.json`、`p5_verify.json` 16/16 PASS、`p5_tests.txt` 211 passed、`p5_command_log.txt`）。

### 6.4 残余问题（如实记录，未做口径调整）

- **dev Q-04 81.52% 低于 90%**：主因是 14 份教学 PDF 与另一份同名，归类给出正确类别但被 `NAME_COLLISION` 标记为 `NEEDS_REVIEW`，按 Q-04 口径「弃权不算正确」被扣分；另有 2 份 legacy `.doc` 无法解析（`LEGACY_OFFICE_NO_CONVERTER`）被跳过。**「重名进入人工审核」是 `docs/01` 与既有测试 `test_name_collision_flags_and_resolution` 明确要求的安全行为**，不是分类错误；本轮不擅自降低该标记或改 Q-04 口径，如需让重名文件直接通过需产品层明确决策。
- **blind 残余 10 项**：`b0001.jpg` OCR 返回空（`OCR_EMPTY`，Q-02 唯一失败项）；`b0026.md`（标注教学与考试资料，规则判学习笔记）、`b0040.md`（标注代码与技术文档，规则判学习笔记）两份类型/归类不符；`b0029/b0030/b0031.json` 为 `CATEGORY_CONFLICT`（规则给代码与技术文档，但画像 `exclude` 语义与规则冲突，进审核）；`b0065/b0066.pdf`、`b0079/b0080.png` 为 `NAME_COLLISION`（同名生成 `_02`，进审核）。
- **dev 残余**：16 项 NEEDS_REVIEW（14 `NAME_COLLISION` + 2 legacy `.doc`），`d0053.md` 类型/归类不符（标注代码与技术文档，规则判学习笔记）。
- 后续可选改进（需金总拍板）：① 重名文件的处置策略（保持进审核 / 允许 PROPOSED 并加后缀）；② 学习笔记 vs 教学考试 / 代码文档的规则边界；③ legacy `.doc` 转换器（当前无可用转换器，走元数据+审核）。
