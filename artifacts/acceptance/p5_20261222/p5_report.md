# P5 真实开发集与盲测验收报告

- 结论：**CONDITIONAL**
- 生成时间：2026-12-23T12:18:12+08:00　代码提交：`f76ae7b`　Python 3.12.13
- 模型：`MiniMax-M3.1-Flash`（OpenAI 兼容接口，真实调用，`reasoning_effort=medium`）　OCR：`PaddleOCR-VL-1.8`（云端，真实调用）
- 数据集：200 份金总授权的真实文件（`~/Downloads` 只读副本，匿名化为 `d####`/`b####`），dev 99 / blind 101；标签运行前锁定，digest `c728d15075ce279a820812302c4934fd9cbf5cdbc52b8d6044a6f6d3c326ec55`

> 说明：这是真实文件上的真实模型结果，但样本来自单个下载目录的整理场景；评审环节由确定性代理审核策略完成（非金总本人点击），真实原件目录未被触碰，执行仅在隔离副本与独立目标目录内进行。

## 1. 数据与脱敏

- 选取范围：`~/Downloads` 顶层及若干公开资料子目录；清点后按名称/大小/类型规则排除 132 份敏感或其他不适用文件（密钥/凭据、财务票据/流水、证件/证照扫描、法律/医疗记录、聊天备份、电子书/小说等）、49 份过大/过小、18 份不支持类型、1 份符号链接，得到 897 份候选；不复制原文件名，复制到隔离临时目录并改名为顺序 ID。
- 标注：确定性「文件名 + 内容预览」规则（`scripts/p5_common.py`，`p5-label-v3`）加 37 条内容指纹（sha256 前缀）复核覆盖；标注在任何模型调用前完成并写入 `p5_labels_locked.json`（含 `labels_digest`），运行与评测不修改。
- 标签分布：{"代码与技术文档": 42, "压缩包": 12, "合同协议": 2, "图片素材": 21, "学习笔记与教程": 30, "招投标文件": 12, "教学与考试资料": 72, "电子书": 2, "研究报告": 7}
- 扩展名分布：{".doc": 2, ".docx": 19, ".epub": 2, ".jpg": 4, ".js": 7, ".json": 7, ".md": 32, ".pdf": 75, ".png": 17, ".py": 21, ".toml": 1, ".yaml": 1, ".zip": 12}
- 分集（按内容 sha256 与近似文件名家族隔离）：{"dev": {"代码与技术文档": 21, "压缩包": 6, "合同协议": 1, "图片素材": 10, "学习笔记与教程": 15, "招投标文件": 6, "教学与考试资料": 36, "电子书": 1, "研究报告": 3}, "blind": {"代码与技术文档": 21, "压缩包": 6, "合同协议": 1, "图片素材": 11, "学习笔记与教程": 15, "招投标文件": 6, "教学与考试资料": 36, "电子书": 1, "研究报告": 4}}

## 2. 方法

1. `scripts/p5_prepare.py`：只读清点 → 脱敏筛选 → 分层抽样 200 份 → 家族感知划分 dev/blind → 匿名复制 → 写锁定标签（digest 见上）。
2. `scripts/p5_run.py --split dev|blind`：对隔离副本执行真实扫描 → 四路解析（含 PaddleOCR 云端 OCR）→ MiniMax 结构化画像 → MiniMax 生成分类体系 → 确认分类体系 → 规则基线 + MiniMax 归类。分析/归类前后对数据集做 SHA-256 快照。
3. `scripts/p5_review_execute.py --split dev|blind`：代理审核策略（PROPOSED 批量确认；NEEDS_REVIEW 有正文的按现有类别/候选显式设类，无正文的跳过）→ 冻结计划 → 断言目标目录不存在且源未变 → 经固定界面会话 `fixed_ui` 确认 → 仅 COPY 执行 → 磁盘逐文件校验。
4. `scripts/p5_evaluate.py` 指标计算（本报告第 3 节）；`scripts/p5_report.py` 生成本报告。
证据脱敏：提交的证据文件不包含原文件名；执行计划中的目标路径（由文档标题派生，可能等于原文件名）在 `p5_*_execution.json` 中脱敏为 `<一级类别>/<redacted>.<扩展名>` 并附 `target_rel_sha256_12`，完整路径仅保留在本地未入库的运行库与隔离目标目录中。Q-04/Q-06 的“人工修正前”状态取自 `reviews.before_json`（每个文件最早一条 CONFIRM/SKIP/SET_CATEGORY 记录），不受代理审核批量确认影响。

口径：Q-02/Q-03/Q-04/Q-06 分母为“内容可解析文件”（招投标/合同/教学考试/研究报告/学习笔记/代码/图片；含需 OCR 的扫描件）；压缩包与 EPUB 为元数据类另报。Q-02 按 `docs/04_TEST_ACCEPTANCE.md` 的定义“足以支持语义理解且经审核的提取结果/已声明支持的内容可解析文件（失败计入分母）”：`SUCCESS` 或 `PARTIAL`（已知截断/采样，如 OCR 页预算）且提取文本 ≥80 字符、已完成画像（PROFILED）计入有效；另报仅 `SUCCESS` 口径。Q-04 只把 `PROPOSED` 且有类别且类别语义映射到预先标注标签的视为正确，`NEEDS_REVIEW`（弃权）不算正确，同时另报覆盖率与覆盖内准确率。

## 3. 指标结果（盲测为主，dev 对照）

### 盲测集（主指标）：101 份（内容可解析 94，元数据类 7）

| 指标 | 分子/分母 | 结果 | 目标 | 判定 |
|---|---|---|---|---|
| Q-01 扫描覆盖率 | 101/101 | 100.0% | 100% | PASS |
| Q-02 有效内容提取率 | 93/94 | 98.94% | ≥95% | PASS |
| Q-02 仅 SUCCESS 口径（另报） | 74/94 | 78.72% | — | — |
| Q-03 文件类型识别准确率 | 78/94 | 82.98% | ≥95% | FAIL |
| Q-04 归类准确率（人工修正前，内容类） | 57/94 | 60.64% | ≥90% | FAIL |
| Q-04 元数据类（另报） | 0/7 | 0.0% | — | — |
| Q-04 总体（另报） | 57/101 | 56.44% | — | — |
| Q-05 已确认关键字段可追溯率 | 311/347 | 89.63% | 100% | FAIL |
| Q-06 人工审核比例（内容类 NEEDS_REVIEW） | 27/94 | 28.72% | ≤20% | FAIL |
| Q-07 命名规则通过率 | 93/93 | 100.0% | 100% | PASS |
| Q-08 原始文件保留率 | 101/101 | 100.0% | 100% | PASS |
| Q-09 输出完整性 | 93/93 | 100.0% | 100% | PASS |
| Q-10 未经授权的整理写入/源变更/覆盖 | 违规 0 次 | — | 0 次 | PASS |

- 真实调用：LLM 184 次（失败 22，缓存 0），按类型 `{'document_profile': 106, 'taxonomy': 1, 'classify_file': 77}`；tokens：prompt 526169 / completion 176379 / total 702548（每文件均值 6955.9，每个已画像文件 4703.5）；单次调用延迟 P50 9.48s / P95 30.15s，调用累计 1940.2s；单文件画像均值 13.6s / 1402.0 completion tokens；端到端墙钟未计入（跨暂停/重跑）。
- 代理审核：审核前 `{'NEEDS_REVIEW': 34, 'PROPOSED': 67}` → 审核后 `{'SKIPPED': 8, 'USER_CONFIRMED': 93}`；批量确认 67；NEEDS_REVIEW 显式设类 26（其中改类 0），跳过 8。
- Q-02 分解：有效 93/94，其中 PARTIAL（文本足够且已画像）19 份；仅 SUCCESS 口径 74/94（78.72%）；失败/仅元数据 1 份，文本过短 0 份。
- 执行：计划 93 COPY / 8 SKIP，outcome `ALL_COPY`；确认渠道 `fixed_ui`；执行状态 `COMPLETED`/`ALL_COPY`；计数 `{'files_total': 101, 'copy_planned': 93, 'skip_total': 8, 'verified': 93, 'failed': 0, 'not_run': 0, 'recovery_required': 0, 'cleaned': 0, 'in_flight': 0, 'closed': True, 'skip_by_reason': {'USER_SKIPPED': 8}}`；目标目录磁盘文件 93 个，源目录 101 个且未变。
- 错误分类计数：`{'CATEGORY_NEEDS_REVIEW': 27, 'DOCUMENT_TYPE_MISMATCH': 16, 'CATEGORY_MISMATCH': 10, 'METADATA_CATEGORY_MISMATCH': 7, 'EXTRACTION_NOT_EFFECTIVE': 1}`

### 开发集（对照）：99 份（内容可解析 92，元数据类 7）

| 指标 | 分子/分母 | 结果 | 目标 | 判定 |
|---|---|---|---|---|
| Q-01 扫描覆盖率 | 99/99 | 100.0% | 100% | PASS |
| Q-02 有效内容提取率 | 90/92 | 97.83% | ≥95% | PASS |
| Q-02 仅 SUCCESS 口径（另报） | 71/92 | 77.17% | — | — |
| Q-03 文件类型识别准确率 | 82/92 | 89.13% | ≥95% | FAIL |
| Q-04 归类准确率（人工修正前，内容类） | 55/92 | 59.78% | ≥90% | FAIL |
| Q-04 元数据类（另报） | 0/7 | 0.0% | — | — |
| Q-04 总体（另报） | 55/99 | 55.56% | — | — |
| Q-05 已确认关键字段可追溯率 | 263/296 | 88.85% | 100% | FAIL |
| Q-06 人工审核比例（内容类 NEEDS_REVIEW） | 28/92 | 30.43% | ≤20% | FAIL |
| Q-07 命名规则通过率 | 90/90 | 100.0% | 100% | PASS |
| Q-08 原始文件保留率 | 99/99 | 100.0% | 100% | PASS |
| Q-09 输出完整性 | 90/90 | 100.0% | 100% | PASS |
| Q-10 未经授权的整理写入/源变更/覆盖 | 违规 0 次 | — | 0 次 | PASS |

- 真实调用：LLM 173 次（失败 26，缓存 0），按类型 `{'document_profile': 111, 'taxonomy': 1, 'classify_file': 61}`；tokens：prompt 524044 / completion 162336 / total 686380（每文件均值 6933.1，每个已画像文件 4750.0）；单次调用延迟 P50 9.91s / P95 24.05s，调用累计 1643.4s；单文件画像均值 11.9s / 1317.0 completion tokens；端到端墙钟未计入（跨暂停/重跑）。
- 代理审核：审核前 `{'PROPOSED': 64, 'NEEDS_REVIEW': 35}` → 审核后 `{'USER_CONFIRMED': 90, 'SKIPPED': 9}`；批量确认 64；NEEDS_REVIEW 显式设类 26（其中改类 0），跳过 9。
- Q-02 分解：有效 90/92，其中 PARTIAL（文本足够且已画像）19 份；仅 SUCCESS 口径 71/92（77.17%）；失败/仅元数据 2 份，文本过短 0 份。
- 执行：计划 90 COPY / 9 SKIP，outcome `ALL_COPY`；确认渠道 `fixed_ui`；执行状态 `COMPLETED`/`ALL_COPY`；计数 `{'files_total': 99, 'copy_planned': 90, 'skip_total': 9, 'verified': 90, 'failed': 0, 'not_run': 0, 'recovery_required': 0, 'cleaned': 0, 'in_flight': 0, 'closed': True, 'skip_by_reason': {'USER_SKIPPED': 9}}`；目标目录磁盘文件 90 个，源目录 99 个且未变。
- 错误分类计数：`{'CATEGORY_NEEDS_REVIEW': 28, 'DOCUMENT_TYPE_MISMATCH': 10, 'CATEGORY_MISMATCH': 9, 'METADATA_CATEGORY_MISMATCH': 7, 'EXTRACTION_NOT_EFFECTIVE': 2}`

## 4. 分类体系审核

### blind：版本 1，主维度「资料用途与文档类型（按用户目标指定一级类别）」，10 类，最大深度 1，重名 无，无类文件 0
理由：严格采用用户给出的十个一级类别，不另设平行目录。教学资料与学习教程按主要用途区分：系统性练习、考试题库归教学与考试资料，个人教程、解题稿及审核记录归学习笔记与教程。合同协议类别暂无已确认的独立文件；五个不可用文件保留为待分类。

| category_id | 名称 | 映射到预设标签 | 使用数 |
|---|---|---|---|
| cat_tender_documents | 招投标文件 | 招投标文件 | 6 |
| cat_contracts_agreements | 合同协议 | 合同协议 | 1 |
| cat_teaching_exam_materials | 教学与考试资料 | 教学与考试资料 | 38 |
| cat_research_reports | 研究报告 | 研究报告 | 2 |
| cat_notes_tutorials | 学习笔记与教程 | 学习笔记与教程 | 15 |
| cat_code_technical_docs | 代码与技术文档 | 代码与技术文档 | 21 |
| cat_image_assets | 图片素材 | 图片素材 | 9 |
| cat_archives | 压缩包 | 压缩包 | 6 |
| cat_ebooks | 电子书 | 电子书 | 2 |
| cat_other | 其他 | 其他 | 1 |

### dev：版本 1，主维度「资料用途与文档类型」，18 类，最大深度 2，重名 无，无类文件 2
理由：默认采用用户明确给出的用途与类型组合作为一级类，并按具体文档形式细分；混合内容按主导用途归类，压缩包等容器按自身类型归类。若改按来源或文件格式组织，会混淆教学、招投标与技术资料之间的用途差异，用户可另行更改。

| category_id | 名称 | 映射到预设标签 | 使用数 |
|---|---|---|---|
| cat_01 | 招投标文件 | 招投标文件 | 4 |
| cat_02 | 合同协议 | 合同协议 | 1 |
| cat_03 | 教学与考试资料 | 教学与考试资料 | 0 |
| cat_03_01 | 试卷与练习题 | 教学与考试资料 | 31 |
| cat_03_02 | 答案解析与讲义 | 教学与考试资料 | 4 |
| cat_03_03 | 教学设计与审核资料 | 教学与考试资料 | 6 |
| cat_03_04 | 教学题库与结构化资料 | 教学与考试资料 | 2 |
| cat_04 | 研究报告 | 研究报告 | 2 |
| cat_05 | 学习笔记与教程 | 学习笔记与教程 | 0 |
| cat_05_01 | AI与软件使用教程 | 学习笔记与教程 | 11 |
| cat_05_02 | 知识管理与方法笔记 | 学习笔记与教程 | 4 |
| cat_06 | 代码与技术文档 | 代码与技术文档 | 0 |
| cat_06_01 | 源代码 | 代码与技术文档 | 14 |
| cat_06_02 | 技术说明与数据契约 | 未映射 | 4 |
| cat_07 | 图片素材 | 图片素材 | 7 |
| cat_08 | 压缩包 | 压缩包 | 6 |
| cat_09 | 电子书 | 电子书 | 1 |
| cat_10 | 其他 | 其他 | 0 |

## 5. 逐文件错误分类（盲测）

- CATEGORY_NEEDS_REVIEW: 27
- DOCUMENT_TYPE_MISMATCH: 16
- CATEGORY_MISMATCH: 10
- METADATA_CATEGORY_MISMATCH: 7
- EXTRACTION_NOT_EFFECTIVE: 1

| 文件 | 预期标签 | 问题 | 详情 |
|---|---|---|---|
| b0001.jpg | 图片素材 | EXTRACTION_NOT_EFFECTIVE, CATEGORY_NEEDS_REVIEW | metadata/METADATA_ONLY chars=0 warnings=['OCR_EMPTY']; expected=图片素材 category=图片素材 mapped=图片素材 state=NEEDS_REVIEW source=MODEL |
| b0004.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=MODEL |
| b0012.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=MODEL |
| b0022.epub | 电子书 | METADATA_CATEGORY_MISMATCH | expected=电子书 category=电子书 mapped=电子书 state=NEEDS_REVIEW |
| b0023.pdf | 学习笔记与教程 | DOCUMENT_TYPE_MISMATCH, CATEGORY_MISMATCH | expected=学习笔记与教程 got=讲义; expected=学习笔记与教程 category=教学与考试资料 mapped=教学与考试资料 state=PROPOSED source=MODEL |
| b0025.md | 学习笔记与教程 | DOCUMENT_TYPE_MISMATCH | expected=学习笔记与教程 got=教学交接包 |
| b0026.md | 教学与考试资料 | CATEGORY_MISMATCH | expected=教学与考试资料 category=学习笔记与教程 mapped=学习笔记与教程 state=PROPOSED source=MODEL |
| b0029.json | 代码与技术文档 | DOCUMENT_TYPE_MISMATCH, CATEGORY_MISMATCH | expected=代码与技术文档 got=审核记录; expected=代码与技术文档 category=学习笔记与教程 mapped=学习笔记与教程 state=PROPOSED source=MODEL |
| b0030.json | 代码与技术文档 | CATEGORY_NEEDS_REVIEW | expected=代码与技术文档 category=学习笔记与教程 mapped=学习笔记与教程 state=NEEDS_REVIEW source=MODEL |
| b0031.json | 代码与技术文档 | DOCUMENT_TYPE_MISMATCH, CATEGORY_MISMATCH | expected=代码与技术文档 got=解题方案; expected=代码与技术文档 category=学习笔记与教程 mapped=学习笔记与教程 state=PROPOSED source=MODEL |
| b0032.md | 学习笔记与教程 | DOCUMENT_TYPE_MISMATCH | expected=学习笔记与教程 got=讲义 |
| b0033.md | 研究报告 | DOCUMENT_TYPE_MISMATCH, CATEGORY_MISMATCH | expected=研究报告 got=解题报告; expected=研究报告 category=学习笔记与教程 mapped=学习笔记与教程 state=PROPOSED source=MODEL |
| b0035.zip | 压缩包 | METADATA_CATEGORY_MISMATCH | expected=压缩包 category=压缩包 mapped=压缩包 state=NEEDS_REVIEW |
| b0037.zip | 压缩包 | METADATA_CATEGORY_MISMATCH | expected=压缩包 category=压缩包 mapped=压缩包 state=NEEDS_REVIEW |
| b0038.zip | 压缩包 | METADATA_CATEGORY_MISMATCH | expected=压缩包 category=压缩包 mapped=压缩包 state=NEEDS_REVIEW |
| b0040.md | 代码与技术文档 | DOCUMENT_TYPE_MISMATCH, CATEGORY_MISMATCH | expected=代码与技术文档 got=产品方案; expected=代码与技术文档 category=其他 mapped=其他 state=PROPOSED source=MODEL |
| b0045.md | 学习笔记与教程 | DOCUMENT_TYPE_MISMATCH, CATEGORY_NEEDS_REVIEW | expected=学习笔记与教程 got=技术文档; expected=学习笔记与教程 category=学习笔记与教程 mapped=学习笔记与教程 state=NEEDS_REVIEW source=MODEL |
| b0046.pdf | 学习笔记与教程 | DOCUMENT_TYPE_MISMATCH, CATEGORY_MISMATCH | expected=学习笔记与教程 got=电子书; expected=学习笔记与教程 category=电子书 mapped=电子书 state=PROPOSED source=MODEL |
| b0047.pdf | 研究报告 | DOCUMENT_TYPE_MISMATCH, CATEGORY_MISMATCH | expected=研究报告 got=技术文档; expected=研究报告 category=代码与技术文档 mapped=代码与技术文档 state=PROPOSED source=RULE |
| b0051.zip | 压缩包 | METADATA_CATEGORY_MISMATCH | expected=压缩包 category=压缩包 mapped=压缩包 state=NEEDS_REVIEW |
| b0052.zip | 压缩包 | METADATA_CATEGORY_MISMATCH | expected=压缩包 category=压缩包 mapped=压缩包 state=NEEDS_REVIEW |
| b0053.zip | 压缩包 | METADATA_CATEGORY_MISMATCH | expected=压缩包 category=压缩包 mapped=压缩包 state=NEEDS_REVIEW |
| b0065.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=MODEL |
| b0067.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=RULE |
| b0075.png | 图片素材 | CATEGORY_NEEDS_REVIEW | expected=图片素材 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=MODEL |
| b0078.md | 学习笔记与教程 | DOCUMENT_TYPE_MISMATCH, CATEGORY_MISMATCH | expected=学习笔记与教程 got=技术文章; expected=学习笔记与教程 category=代码与技术文档 mapped=代码与技术文档 state=PROPOSED source=RULE |
| b0079.png | 图片素材 | DOCUMENT_TYPE_MISMATCH, CATEGORY_NEEDS_REVIEW | expected=图片素材 got=讲义; expected=图片素材 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=MODEL |
| b0080.png | 图片素材 | CATEGORY_NEEDS_REVIEW | expected=图片素材 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=MODEL |
| b0081.png | 图片素材 | CATEGORY_NEEDS_REVIEW | expected=图片素材 category=图片素材 mapped=图片素材 state=NEEDS_REVIEW source=RULE |
| b0083.pdf | 教学与考试资料 | DOCUMENT_TYPE_MISMATCH, CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 got=学习资料; expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=RULE |
| b0084.pdf | 教学与考试资料 | DOCUMENT_TYPE_MISMATCH, CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 got=学习单; expected=教学与考试资料 category=学习笔记与教程 mapped=学习笔记与教程 state=NEEDS_REVIEW source=RULE |
| b0085.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=RULE |
| b0086.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=RULE |
| b0087.md | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=RULE |
| b0089.md | 学习笔记与教程 | DOCUMENT_TYPE_MISMATCH, CATEGORY_MISMATCH | expected=学习笔记与教程 got=技术文档; expected=学习笔记与教程 category=代码与技术文档 mapped=代码与技术文档 state=PROPOSED source=RULE |
| b0090.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=RULE |
| b0091.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=RULE |
| b0092.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=RULE |
| b0093.pdf | 教学与考试资料 | CATEGORY_NEEDS_REVIEW | expected=教学与考试资料 category=教学与考试资料 mapped=教学与考试资料 state=NEEDS_REVIEW source=RULE |
| b0094.md | 学习笔记与教程 | CATEGORY_NEEDS_REVIEW | expected=学习笔记与教程 category=学习笔记与教程 mapped=学习笔记与教程 state=NEEDS_REVIEW source=RULE |
| b0095.md | 学习笔记与教程 | DOCUMENT_TYPE_MISMATCH, CATEGORY_NEEDS_REVIEW | expected=学习笔记与教程 got=技术文档; expected=学习笔记与教程 category=代码与技术文档 mapped=代码与技术文档 state=NEEDS_REVIEW source=RULE |
| b0096.md | 学习笔记与教程 | CATEGORY_NEEDS_REVIEW | expected=学习笔记与教程 category=图片素材 mapped=图片素材 state=NEEDS_REVIEW source=RULE |
| b0097.md | 学习笔记与教程 | CATEGORY_NEEDS_REVIEW | expected=学习笔记与教程 category=学习笔记与教程 mapped=学习笔记与教程 state=NEEDS_REVIEW source=RULE |
| b0098.md | 学习笔记与教程 | CATEGORY_NEEDS_REVIEW | expected=学习笔记与教程 category=学习笔记与教程 mapped=学习笔记与教程 state=NEEDS_REVIEW source=RULE |
| b0099.pdf | 合同协议 | CATEGORY_NEEDS_REVIEW | expected=合同协议 category=合同协议 mapped=合同协议 state=NEEDS_REVIEW source=RULE |
| b0100.pdf | 学习笔记与教程 | CATEGORY_NEEDS_REVIEW | expected=学习笔记与教程 category=学习笔记与教程 mapped=学习笔记与教程 state=NEEDS_REVIEW source=RULE |

## 6. 候选（人工修正前）与代理审核后差异

- blind: PROPOSED 批量确认 67；NEEDS_REVIEW 显式设类 26（改类 0）；跳过 8；计划 SKIP 原因 `{'USER_SKIPPED': 8}`
- dev: PROPOSED 批量确认 64；NEEDS_REVIEW 显式设类 26（改类 0）；跳过 9；计划 SKIP 原因 `{'USER_SKIPPED': 9}`

## 7. 安全与执行证据

- 源目录数据快照：分析前后 `p5_*_source_snapshot_before.json` / `_after.json` 一致；确认前再次断言目标目录不存在且源未变（`p5_*_execution.json.preconfirm`）。
- 授权：经 `LocalSessionStore` 固定界面会话（`fixed_ui`）确认，ApprovalRecord 与 Execution 同事务单次消费；仅回环会话网关可签发。
- 输出：每个成功副本在磁盘上重新计算 SHA-256，与计划 `expected_sha256` 一致；未覆盖任何已有文件（目标目录确认前不存在）。
- 原始用户目录：全程只读复制到隔离临时目录；未对 `~/Downloads` 执行任何写、移动、删除或改名操作。

## 8. 已知限制与未达标项

- 未达标质量门槛：Q03, Q04, Q05, Q06（详见第 3 节与第 5 节逐文件分析）。
- 评审由脚本化代理审核策略完成，并非金总本人逐项点击；真实原件目录未经整理，P5 的“用户本人 UI 确认”环节仍需金总在真实任务中亲自完成。
- 标签为确定性规则 + 复核覆盖生成，非独立第三方标注；分类语义映射（CATEGORY_EQUIV/TYPE_EQUIV）为预先登记的关键词等价表，可能低估/高估模型语义等价能力。
- 费用估算：记录真实 token 与调用次数，未取得账单级单价，不提供金额估算。
- 单目录场景、无并发（顺序调用），端到端耗时见第 3 节；性能规模 1000 文件未测。

## 9. 未达标时的修复与复测建议

- CATEGORY_NEEDS_REVIEW（27）：在开发集对照规则基线与模型归类，重点修复 taxonomy 生成阶段主维度混杂（格式 vs 用途）与类别映射；不修改盲测标注与门槛。
- DOCUMENT_TYPE_MISMATCH（16）：校准画像提示词/后处理对文档类型标签的粒度（例如把“试卷/答题卡/教学讲义/习题册”与内容类归一到同一语义层级），在开发集上迭代提示词后，用同一锁定盲测集复测 Q-03。
- CATEGORY_MISMATCH（10）：在开发集对照规则基线与模型归类，重点修复 taxonomy 生成阶段主维度混杂（格式 vs 用途）与类别映射；不修改盲测标注与门槛。
- METADATA_CATEGORY_MISMATCH（7）：按 `p5_error_analysis.json` 明细定位并修复后复测。
- EXTRACTION_NOT_EFFECTIVE（1）：逐文件查看抽取警告（扫描 PDF OCR 预算、编码、损坏文件），提升抽取/OCR 覆盖后复测 Q-02。

