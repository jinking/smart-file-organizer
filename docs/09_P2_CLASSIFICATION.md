# 09｜P2 全局分类、审核与命名验收记录

日期：2026-12-22 · 范围：P2（标签归一化 → 规则基线 / 候选聚类 → Taxonomy 生成·校验·确认 → 逐文件归类 → 冲突审核 → 命名模板 → OperationPlan 草稿）
结论：**PASS**（自动化测试 51 项 + 真实模型验收脚本 9/9 检查项全部通过；合成开发集对照，不是盲测或真实文件质量验收，后者属 P5）

## 1. 实际环境与锁定参数

| 项 | 值 |
|---|---|
| 代码基线 | 真实验收运行于 P2 工作树（HEAD `99f05389e8acdc1c52234c14cda96c895f4be00b`，P2 代码尚未提交，故报告记录的 `git_commit` 是该父提交）；P2 提交哈希见 `git log` 首条 |
| 模型 | MiniMax-M3.1-Flash @ `https://api.minimaxi.com/v1` |
| 提示词版本 | `P02_taxonomy@85ed0b18c98d`、`P03_classify@0b70b4b9efc0`（P01/P04 未改：`5fd087ba33c9` / `11b07b168809`） |
| Schema 版本 | `document_profile@71d31ab7704c`、`taxonomy@04fc2540f81b` |
| 模型输出预算 | `max_output_tokens=16384`、`timeout_s=180.0`（本机默认；验收脚本 live 模式再抬到 240s）。P1 的 8192/60s 在 P2 实测不足：taxonomy 草稿 JSON 被截断（`Unterminated string`），见 §3.7 |
| 分类参数（`[classification]`） | `clustering_threshold=0.62`、`max_clustering_items=1500`、`max_taxonomy_depth=3`、`max_taxonomy_categories=40`、`max_candidates=3`、`rule_min_score=0.15`、`rule_margin=0.12`、`max_payload_profiles=40`、`summary_preview_chars=180` |
| Embedding 参数（`[embedding]`） | `enabled=false`、`provider=openai_compatible`、`api_key_env=EMBEDDING_API_KEY`、`timeout_s=30.0`、`consent_scope=remote_embedding`、`local_hash_dim=256`；默认不启用，远程调用需显式同意 |
| 命名参数（`[naming]`） | `max_component_length=120`、`max_path_length=240` |
| 聚类算法 | `structured-cosine-average-v1`（平均链接、余弦距离；隔离样本不强行入簇） |

## 2. 实现清单

| 模块 | 说明 |
|---|---|
| `backend/storage/migrations/002_p2.sql` | 新表 `taxonomies`、`decisions`、`naming_policies`、`reviews`、`plans` |
| `backend/storage/repository.py` | 任务 `revision` 单调递增与 `phase`；taxonomy 存取/版本/确认/废弃；decision 与 naming policy 存取；审核审计；plan 存取；均带 `expected_revision` 乐观锁 |
| `backend/classification/normalize.py` | 标签归一化（同义词合并、全半角/空白/大小写统一），保留原始值映射与变更计数 |
| `backend/classification/features.py` | 结构化特征向量（内容特征权重大于元数据特征；混合中英文分词） |
| `backend/classification/clustering.py` | 平均链接层次聚类、阈值切分、孤立样本、空向量处理、覆盖统计 |
| `backend/classification/embeddings.py` | 本地哈希 embedding（offline 对照）+ OpenAI 兼容远程 embedding（默认关闭，需同意 + Key） |
| `backend/classification/metrics.py` | pairwise precision/recall/F1、purity、覆盖 |
| `backend/classification/taxonomy.py` | P02 生成、Schema/业务校验、一次业务修复、服务端类别 ID、编辑/合并/拆分、确认与版本、乐观锁 |
| `backend/classification/classify.py` | 规则基线（类别画像、叶子优先、include/exclude 打分、margin 判定）、P03 模型复核（仅元数据/歧义/冲突项）、证据引用校验、服务器端复核标记、决策落库 |
| `backend/classification/review.py` | 审核队列、普通项批量确认（`batch_confirm`）、异常显式 `set_category`/`skip`/`confirm`、姓名冲突标记与重名解决、全部写 `reviews` 审计 |
| `backend/naming/policy.py`、`backend/naming/naming.py` | 命名策略（模板字段白名单、分隔符、回退规则、长度上限）与确定性命名（不补造、不改扩展名、非法字符清理、重名稳定 `_02` 后缀、Unicode 归一） |
| `backend/planning/plan.py` | OperationPlan 草稿、规范 JSON 摘要、冲突/待审/目标校验、`NO_OPERATION`/`PARTIAL`/`READY` 判定、命名对照；只读 |
| `backend/cli/main.py` | 新增 `taxonomy` / `classify` / `review` / `naming` / `plan` / `plan-show`（均不复制不整理） |
| `scripts/p2_verify.py` | 合成开发集 + 真实模型验收脚本（9 项检查、报告与对照物输出） |
| `tests/p2/` | 51 项自动化测试（见 §4.1） |

## 3. 关键行为与决策（P2 锁定）

1. **两级分类：结构化规则基线 + 模型复核**。规则基线直接对画像的 `document_type`/`title`/`topics`/`keywords`/`entities` 与类别 `include_rules` 打分；`score≥0.15` 且 top1−top2 `margin≥0.12` 且未命中排除规则才 `PROPOSED`（来源 `RULE`）。仅当文件为元数据类（`basis=METADATA`）、规则弃权或冲突时才调用 P03 模型（受采样预算 `max_payload_profiles=40` 限制），其余不调用远程，成本可控。
2. **容器类别不自动归类**。有子类别的节点 `is_leaf=false`，不进入规则候选；只对叶子计 top1/top2/margin。`exclude_rules` 常复述自身词表（如"排除不属于采购合同的…"），因此只比对声明的文档类型 token，并忽略与 include 共享的排除词，避免误判 `CATEGORY_CONFLICT`。
3. **证据引用严格可追溯**。P03 输出 `evidence_refs` 必须是画像证据字段名或 `evidence[i]`；模型写的描述性引用（`profile.evidence[title] (...): "quote"`、`TEXT_SEGMENT:s1 lines 1-6: …`）只有能解析到真实证据（字段/索引匹配或归一化 quote 为子串）时接受并**规范化**为字段名，其余丢弃并记 `review_reasons`。提示词已要求模型只填字段名或 `evidence[i]`。
4. **保守归类，不猜**。无可靠类别、元数据推断、证据不足、排除冲突、模型自评待审 → `NEEDS_REVIEW` 且带原因码；`SKIPPED`（`.app` 包目录、符号链接）与 `ERROR`（损坏文档）保持显式状态，不丢文件：扫描对象 100% 有决策。
5. **Taxonomy 版本与确认**。每次生成/编辑产生新版本（`version` 自增）；编辑支持合并/拆分/改名，触发全量重建类别画像；确认只能对一个版本，重复确认幂等；确认后 `classify` 才允许运行（未确认直接报错拒绝）。不同目标（goal）可生成不同 `primary_dimension` 的新版本。
6. **审核边界**。普通项（`PROPOSED`）可一次批量确认（`--confirm-all`）；异常项（`NEEDS_REVIEW`）必须逐项显式 `set_category` / `skip` / `confirm`，不允许被批量操作顺带确认；每次动作写入 `reviews`（前值/后值/操作者/修订号/时间），并推进任务修订号；用户已确认或跳过的决策不会被重新 `classify` 覆盖，除非 `--force`。
7. **命名确定性**。字段只从已校验画像取（缺失即回退，不用 `mtime` 或其他推测补造）；保留原扩展名；非法字符/保留名/长度按策略清理；同名冲突以稳定 `_02`、`_03` 消歧；用户可覆盖单个文件名（`--name`），与批量结果冲突时标 `conflict`。
8. **OperationPlan 只读预览**。计划冻结 `taxonomy_version`、`naming_version`、源/目标根目录、逐项操作与摘要 `digest`；`validation_status` 仅 `DRAFT`（执行确认属 P3/P4）；不创建目标目录、不复制/修改/删除；`outcome` 区分 `NO_OPERATION`（无文件或全跳过）/`PARTIAL`（存在失败源或跳过项）/`READY`；目标目录必须不存在（只做存在性检查，不创建）。
9. **Embedding 门控与决策**。远程 Embedding 默认禁用、需同意 + Key；开发集对照 structured / local_hash / remote 三路，远程 `NOT_RUN / EMBEDDING_DISABLED`；两路离线指标持平（pairwise F1 0.5854、purity 0.7），无收益证据，决策 **`KEEP_EMBEDDING_DISABLED`**（`embedding.enabled_default=false`），不把远程 Embedding 加入默认管线。

## 4. 验收结果

### 4.1 自动化测试（本地，不联网）

命令：`.venv/bin/python -m pytest -q` → **133 passed, 4 deselected**（exit 0；其中 `tests/p2` 51 项全过）
证据：`artifacts/acceptance/p2_20261222/test_results_default.txt`

| 测试 ID | 覆盖 | 测试文件 / 用例 | 结果 |
|---|---|---|---|
| T-09 | 同义标签合并并保留原始值、空向量、孤立样本整组报告、簇只为候选、覆盖全对象、平均链接 | `test_normalize_clustering.py`（10 项） | PASS |
| T-10 | 两种目标生成不同一级维度、编辑/合并/拆分产生新版本、成员不丢失、确认后重新归类、过期修订拒绝 | `test_taxonomy.py`（8 项） | PASS |
| T-11 | 元数据类区分推断与事实、证据不足、排除冲突、模型强制选类被标冲突、描述性引用可追溯/丢弃、极端证据引用、批量确认普通项、异常显式解决、审计日志 | `test_classify_review.py`（14 项） | PASS |
| T-12 | 缺日期不补造、复合后缀保留、非法字符清理、保留名、扩展名不变、同名稳定 `_02`、Unicode 归一、长度上限、路径嵌套 | `test_naming.py`（11 项） | PASS |
| T-20 | 空源目录 / 全部跳过 → `NO_OPERATION`、无目标目录副作用；部分失败 → `PARTIAL` 并显式解决 | `test_plan_pipeline.py`（9 项，含真实扫描端到端与 CLI 只读性） | PASS |

### 4.2 真实验收脚本（`scripts/p2_verify.py --run-id p2_20261222`，真实 MiniMax）

结论：**PASS**（9/9 检查项）。证据：`artifacts/acceptance/p2_20261222/`（`p2_report.{json,md}`、`taxonomy.json`、`decisions.json`、`naming_comparison.json`、`plan_preview.json`、`dataset_manifest.json`）；日志 `artifacts/acceptance/p2_20261222_live.log`。

开发集（合成，18 个对象：15 内容/元数据文件 + 1 损坏 docx + 1 `.app` + 1 符号链接），真值仅用于开发集对照，不用于调参，不是盲测。

| 检查 | 结果 | 关键数据 |
|---|---|---|
| analysis_ready | PASS | state=REVIEW_READY；PROFILED 15 / ERROR 1 / SKIPPED 1 / EXCLUDED 1 |
| taxonomy_contract | PASS | version=3，7 个扁平类别（文档类型维度），Schema/业务错误 0，corrections 0，等待人工确认 unresolved 11 |
| taxonomy_confirm_idempotent | PASS | 确认后 CONFIRMED；第二次确认幂等 |
| labels_and_clusters_cover_all | PASS | 15 个已画像对象：入簇 10 / 孤立 5 / 未处理 0；2 个簇；标签归一化变更 3 |
| decision_contract_all_files | PASS | 18 个扫描对象 18 条决策：PROPOSED 10 / NEEDS_REVIEW 6 / SKIPPED 2；来源 RULE 12 / MODEL 3 / SYSTEM 3；模型调用 3 次 0 失败 |
| review_batch_and_exceptions | PASS | 批量确认 10 项普通项（revision→37）；6 个异常：2 个 `NAME_COLLISION` 显式 `set_category=doc.purchase_contract`，4 个显式 `skip`（损坏件、zip、legacy doc、未知二进制）；最终 USER_CONFIRMED 12 / SKIPPED 6；任务累计审核审计 51 条（含此前历史版本的确认/解决动作，`reviews` 表） |
| naming_and_plan_draft | PASS | 18 条命名对照（12 COPY + 6 SKIP，覆盖全部扫描对象）；plan DRAFT / PARTIAL，copy 12 / skip 6（PACKAGE_DIRECTORY 1、USER_SKIPPED 4、SYMLINK 1），bytes 111,290，pending_review 0，name_conflicts 0，digest `e00db010…ced65` |
| preview_read_only_no_side_effects | PASS | 源目录快照一致、同级无新增目录、目标目录不存在、`plan-show --json` rc=0 且 digest 一致 |
| embedding_gate_default_disabled | PASS | `enabled=false`；远程 `NOT_RUN / EMBEDDING_DISABLED`；决策 `KEEP_EMBEDDING_DISABLED` |

**分类指标（开发集对照，分母 = 12 个内容可解析主组文件；`旧版/legacy_zh.doc` 为元数据类单列）**

| 方案 | 建议覆盖率 | 审核前自动归类准确率 | PROPOSED 数 | 待审 | 建议正确 |
|---|---|---|---|---|---|
| 仅规则基线 | 1.0 | 0.8333（10/12） | 10 | 2（`NAME_COLLISION`，类别正确） | 10/12 |
| 规则 + 模型复核 | 1.0 | 0.8333（10/12） | 10 | 2 | 10/12 |
| 审核后（批量确认 + 异常显式解决） | — | 12/12 = 1.0 | — | 0 | 12/12 |

- 模型只被调用在 3 个元数据类对象（zip / legacy doc / 未知二进制），均正确弃权 `category_id=null` → `NEEDS_REVIEW`，未改变主组结果；规则基线对它们误顶为"检测报告"的倾向被模型复核拦住（见报告 `rule_vs_model_disagreements`）。
- 2 个需审的合同文件类别本来就对，待审原因是 `NAME_COLLISION`（与已有同名目标名），人工显式确认后进入复制计划。

**聚类与 Embedding 对照（真值 = 开发集 5 个语义组，仅在入簇的 10 项上评估）**

| 方案 | pairwise precision | pairwise recall | pairwise F1 | purity（已归类） | 覆盖（入簇/孤立/未处理） |
|---|---|---|---|---|---|
| structured | 0.4138 | 1.0 | 0.5854 | 0.7 | 10 / 5 / 0 |
| local_hash | 0.4138 | 1.0 | 0.5854 | 0.7 | 10 / 5 / 0 |
| remote_embedding | NOT_RUN | — | — | — | `EMBEDDING_DISABLED` |

**命名对照摘录（真实模型输出）**

- `合同/设备采购合同.docx → 采购合同/采购合同_北京星河科技有限公司_HT-2026-001.docx`
- `重复/设备采购合同副本.docx → 采购合同/采购合同_北京星河科技有限公司_HT-2026-001_02.docx`（重名自动 `_02`）
- `检测报告/超声诊断仪检测报告.txt → 产品检测报告/2026-11-05_产品检测报告_XH-9000.txt`
- `会议纪要/周例会纪要.txt → 会议纪要/2026-12-08_会议纪要_周例会纪要.txt`
- `资质/医疗器械经营许可证.txt → 医疗器械经营许可证/上海明远医疗设备有限公司_医疗器械经营许可证.txt`
- `采购/招标公告.txt → 采购公告/公开招标公告_公开招标公告.txt`（模板 `document`）

**本次 LLM 调用统计（仅本次运行，`_llm_calls_since`）**

| 阶段 | 次数 | 成功 | prompt tokens | completion tokens | total tokens | 耗时 |
|---|---|---|---|---|---|---|
| taxonomy（P02） | 1 | 1 | 4,460 | 4,846 | 9,306 | 194.3s |
| classify_file（P03） | 3 | 3 | 5,976 | 4,564 | 10,540 | 46.7s（最大 19.7s） |
| 合计 | 4 | 4 | 10,436 | 9,410 | 19,846 | 241.0s |

注：P2 真实运行前的画像阶段（15 个文件 40 次调用、含 4 次历史失败）来自 P1 复用，不计入本次统计；历史失败尝试记录在 `tmp/data/organizer.sqlite` 的 `llm_calls` 中，不进入本次报告。

### 4.3 本轮真实运行中暴露并修复的问题（保留记录）

1. **Taxonomy JSON 截断**：`max_output_tokens=8192` 时 9+ 类别草稿含 reasoning 超预算，模型返回 `Unterminated string`/`Expecting value`；改为默认 `16384` 并给 P02 提示词加输出长度约束，脚本对生成失败最多重试 2 轮。
2. **Transport 超时**：60s 超时触发 `APITimeoutError`；默认 `timeout_s` 提到 180s，验收脚本 live 模式 240s。
3. **模型描述性证据引用被全丢弃** → 16/18 决策误入 `INVALID_EVIDENCE_REF`；改为可追溯引用解析并规范化（§3.3）。
4. **exclude 规则复述自身词表** → 大面积误判 `CATEGORY_CONFLICT`；只比对声明文档类型且忽略重叠词（§3.2）。
5. **容器（父）类别被规则顶为 top1** → 叶子过滤 + 排除项不计入规则命中（§3.2）。
6. **模型输出不稳定**：同一任务三次 taxonomy 生成结果从 12 类（带父层）到 7 类（扁平）不等；版本号保留全部历史，人工确认锁定一个版本，不自动挑"看起来好"的。

## 5. 已知限制（不视为已验收性能/质量）

- **合成开发集非盲测**：真值为 5 个语义组，样本 18 个，含刻意加入的损坏件/元数据件/重名件；不代表 200 份真实文件上的准确率，Q-01—10 仍未评分。
- **聚类质量弱**：`structured` 与 `local_hash` 把合同/会议纪要/采购公告混成一个大簇 `c01`（size 8），pairwise precision 仅 0.4138、purity 0.7；聚类只作候选辅助，不作分类依据；若无改进不启用远程 Embedding。
- **类别→真值组映射靠关键词**：报告里准确率以类别名关键词映射到开发集真值组，可能低估/高估语义准确率；映射表随 `p2_report.json` 输出。
- **模型输出波动**：taxonomy 的类别数与层级在多次调用间不稳定；真实使用时依赖人工审核确认后再分类。
- **2 个合同文件待审原因仅是重名**：`NAME_COLLISION` 与分类正确性无关，本轮以人工式显式 `set_category` 解决，说明审核队列混入了命名冲突类提醒，P4 界面宜分类展示。
- **未做并发**：taxonomy 单次约 3 分钟、classify 单文件约 10–20s，大规模仍需串行数十分钟级；P3 前不做并发优化。
- **未执行整理**：P3 安全执行内核尚未实现，plan 仅 `DRAFT` 预览，未创建目标目录、未复制/修改/删除任何文件。

## 6. 下一步

进入 P3（安全执行内核）：计划确认与冻结、仅复制发布（原子 `linkat`/`NOFOLLOW`、不覆盖）、逐项校验（大小/SHA-256）、取消与恢复、执行审计；执行必须绑定用户确认的具体 plan 版本与摘要。等待用户确认后开始。
