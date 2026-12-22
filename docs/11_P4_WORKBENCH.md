# 11｜P4 固定可视化工作台验收记录

日期：2026-12-22 · 范围：P4（FastAPI 同源回环服务 + React/TypeScript 固定可视化工作台：任务配置与进度、三栏分类审核、分类树编辑、批量确认、命名规则、完整整理预览、固定最终确认按钮、执行进度与报告；真实浏览器 E2E）
结论：**PASS**（后端 API 12 项测试 + 全量 176 passed；Playwright 真实浏览器 3 条用例全部通过；`scripts/p4_verify.py` 8/8 检查 PASS；T-13/14/15/17 与 SEC-01—16 全部条目覆盖）

## 1. 实际环境与锁定参数

| 项 | 值 |
|---|---|
| 平台 | macOS x86_64，Python 3.12.13，uv 0.11.32，Node v22.23.4，npm 10.9.9 |
| 后端新增依赖 | fastapi 0.168.4、uvicorn 0.58.0、starlette 1.11.2、opentelemetry-api 1.46.2；dev：httpx 0.29.0 |
| 前端依赖 | react 19.3.1、react-dom 19.3.1、vite 8.4.5、typescript 5.9.3；dev：@playwright/test **1.64.1**（固定，匹配本机 chromium-1248，无需下载） |
| 服务绑定 | 仅回环 `127.0.0.1` / `localhost` / `::1`（`organizer serve` 拒绝其他 host，退出码 2）；默认端口 8765；同源提供 API 与 `frontend/dist` |
| 会话 | `POST /api/v1/session` 需回环 `Origin` 头；HttpOnly + SameSite=Strict cookie `sfo_session`；CSRF token 仅存前端内存，后续请求带 `X-CSRF-Token`；TTL 3600s |
| 响应加固 | API：`Cache-Control: no-store`、`X-Content-Type-Options: nosniff`、`Referrer-Policy: no-referrer`；前端：CSP `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'` |
| 请求模型 | 全部 `extra="forbid"`；`revision` 用 `StrictInt`，`confirmation`/`consent_remote`/`use_model` 用 `StrictBool`（字符串 `"yes"` 被 422 拒绝） |
| 后台作业 | 进程内 `JobManager`（daemon 线程）：`analyze` / `taxonomy_generate` / `classify` / `execute`；同 `(task_id, kind, target_id)` 活跃作业复用；异常归一为 `{code, message, details}` |
| 错误信封 | 统一 `{code, message, details, request_id}`；映射见 `backend/api/errors.py`（`*_NOT_FOUND`→404；`APPROVAL_*`/`ORIGIN_REJECTED`→403；`APPROVAL_STALE`/`REVISION_CONFLICT`/`TARGET_EXISTS`/`RECOVERY_REQUIRED` 等→409；其余 422；IO_ERROR*→500） |

## 2. 实现清单

### 2.1 后端 `backend/api/`

| 模块 | 说明 |
|---|---|
| `app.py` | `create_app(cfg, session_store, provider_factory, frontend_dist)`：中间件（Host/Origin/Sec-Fetch-Site 校验、安全响应头、异常映射）、`require_session` 依赖、全部 `/api/v1` 路由、SPA 静态托管与兜底、`serve_main`（uvicorn 回环启动、拒绝非回环 host） |
| `schemas.py` | 请求模型（任务创建/分析/分类体系生成/编辑/确认/归类/审核动作/命名策略/计划创建/确认整理/剩余计划/清理），`StrictInt`/`StrictBool`/`extra="forbid"` |
| `service.py` | 读模型：`task_detail`、`file_detail`（画像/证据/解析片段前 12 段每段 ≤1200 字符）、`task_file_rows`/`filter_rows`（筛选/搜索只读，不改执行范围）、`taxonomy_view`、`meta_view`（provider 仅 4 键，无密钥）、`execution_view`（report + job/running/can_cancel/can_reconcile/can_remaining_plan/can_cleanup）、`report_csv` |
| `jobs.py` | `JobManager` 与 `Job`（QUEUED/RUNNING/SUCCEEDED/FAILED，错误 `{code,message,details}`，最多保留 400 条） |
| `context.py` | `ApiContext`：线程本地 `StorePool`、`LocalSessionStore`、`JobManager`、`provider_factory`（默认 `build_llm_provider(cfg)`）、`ocr_client_factory`（默认 `PaddleOCRCloudClient(cfg)`） |
| `errors.py` | `ApiError` 与 `ClassificationError`/`ExecutionError`/`TaskError`/`SessionError`/`RequestValidationError` 的 HTTP 映射 |

路由（全部 `/api/v1`，除 `health`/`session` 外均需有效会话 + CSRF）：
`GET /health`、`POST /session`、`GET /meta`、`POST /tasks`（可带显式 `consent_remote`）、`GET /tasks`、`GET /tasks/{id}`、`POST /tasks/{id}/analyze`、`POST /tasks/{id}/resume-analysis`、`GET /jobs/{id}`、`POST /jobs/{id}/cancel`、`GET /tasks/{id}/files`、`GET /tasks/{id}/files/{file_id}`、`GET /tasks/{id}/reviews`、`GET /tasks/{id}/taxonomy`、`POST /tasks/{id}/taxonomy/generate`、`PUT /tasks/{id}/taxonomy`、`POST /tasks/{id}/taxonomy/confirm`、`POST /tasks/{id}/classify`、`PATCH /tasks/{id}/reviews`（`batch_confirm` / `confirm` / `set_category` / `skip`）、`GET|PUT /tasks/{id}/naming-policy`、`POST /tasks/{id}/plans`、`GET /plans/{plan_id}`（扩展 `entries` 分类/审核字段 + `approval`/`execution_id`/`blockers`/`can_confirm`）、`POST /plans/{plan_id}/confirm-and-organize`（唯一入口：`confirm_and_start` + 提交 `execute` 作业）、`GET /executions/{id}`、`POST /executions/{id}/cancel`、`POST /executions/{id}/reconcile`、`POST /executions/{id}/remaining-plan`、`GET /executions/{id}/report?format=json|csv`、`POST /executions/{id}/cleanup`。

### 2.2 前端 `frontend/`（React 19 + TypeScript + Vite，hash 路由）

| 模块 | 说明 |
|---|---|
| `src/api.ts` | `ensureSession()`（POST /session 取 CSRF 存内存）、`api()`（带 `X-CSRF-Token`，403 `APPROVAL_REQUIRED`/`CSRF_INVALID` 时重建会话重试一次）、`downloadWithAuth`、`ApiError` |
| `src/pages/TaskPage.tsx` | 新建任务表单（源目录、业务目的、远程数据范围说明、显式同意复选框）、创建任务、任务进度（状态徽标、进度条、计数、阻塞原因中文映射、开始/继续/停止分析）、已有任务列表；活跃作业 700ms 轮询 |
| `src/pages/ReviewPage.tsx` | 生成/编辑/确认分类体系、开始归类；三栏：左分类树（各分类计数 + 待审核/待确认建议/用户已确认/已跳过）、中文件列表（筛选/搜索/全选/原名→目标路径/审核状态/分页）、右文件详情；底部批量确认、跳过、命名规则、进入预览 |
| `src/components/FileDetailPanel.tsx` | 语义画像、证据、解析片段、归类理由/候选、审核动作（确认此项、设为该分类、跳过）、目标名称覆盖、审核记录 |
| `src/components/TaxonomyEditor.tsx` | 主维度/依据/类别名称/定义/包含词/排除词、增删类别、保存为新版本（修改后需重新确认并重新归类） |
| `src/components/NamingEditor.tsx` | 模板字段（白名单字段逗号分隔）、分隔符、保存生成新命名版本 |
| `src/pages/PreviewPage.tsx` | 目标目录输入与生成计划（只读预检）；摘要卡（blockers 中文提示、plan/task revision、digest、taxonomy/naming 版本、outcome、COPY/SKIP、预计空间、目标已存在/是否最新/确认记录）；全量映射表（操作筛选/搜索仅影响查看）；确认卡（“本次仅创建副本，原件不移动、不删除、不覆盖。”、返回修改、重新生成计划、固定按钮 `confirm-organize` 仅在 `can_confirm` 时可用） |
| `src/pages/ExecutionPage.tsx` | 状态/outcome/计数闭合徽标、进度条、对账面板（“对账（不自动续跑）”）、恢复面板（生成剩余计划需重新确认、清理需确认）、运行中取消、审批/完整性/字节/时间信息、下载 JSON/CSV 报告、逐项结果表；运行中 400ms 轮询 |
| `src/styles.css`、`index.html`、`vite.config.ts`、`tsconfig.json` | 样式与构建配置；`npm run build` = `tsc --noEmit && vite build` |

### 2.3 CLI 与 P3 小改

- `organizer serve [--host 127.0.0.1] [--port 8765] [--frontend-dist PATH] [--no-browser]`：唯一新增命令；CLI 仍无 `confirm/execute/approve/--yes` 等绕过入口（`scripts/p4_verify.py` 校验）。
- `backend/storage/repository.py`：新增 `list_tasks(limit=200)`（按 `created_at DESC, rowid DESC`）。
- `backend/execution/approval.py`：`confirm_and_start` 在提交 claim 前增加“同一任务仅一个活跃执行（QUEUED/EXECUTING）”检查，否则 `INVALID_EXECUTION_STATE`。
- `backend/api/app.py` + `schemas.py`：`POST /tasks` 接受可选的显式 `consent_remote` 并写入任务（用户在表单勾选后创建任务，后续分析沿用该显式同意，不隐式推断）。

### 2.4 测试与验收脚本

| 模块 | 说明 |
|---|---|
| `tests/p4/provider.py` | 确定性离线 provider（`WorkbenchProvider(FakeP2Provider)`），仅由测试/E2E 启动器注入 |
| `tests/p4/util.py` | `ApiEnv`（TestClient + 回环会话）、`make_env`、`seed_dataset`、`run_analysis`、`run_taxonomy_and_classify`、`resolve_all_reviews`、`build_plan`、`full_flow_to_plan` |
| `tests/p4/test_api_flow.py` | 3 项：完整 API 流程（确认前只读、错 digest 拒绝、确认执行、SHA 一致、源不变、重放拒绝、报告、清理需确认）；修改计划后旧确认失效；中断执行需对账 + 新计划再确认 |
| `tests/p4/test_api_security.py` | 9 项：所有端点需会话/CSRF、会话创建需回环 Origin、跨源/跨站/Host 拒绝、会话过期、未授权/未确认/额外字段/旧 revision 的确认零写入、任意 id/路径/目标拒绝、旧 revision 与非法动作、4 线程并发确认至多 1 个执行、响应加固头与无密钥泄露 |
| `tests/p4/e2e_server.py` | 测试专用 E2E 服务启动器（真实 FastAPI app + `WorkbenchProvider` + `frontend/dist`，绑定 127.0.0.1） |
| `tests/p4/seed_interrupted.py` | 中断执行种子：真实 P2/P3 流水线 + 真实网关 + `fault_hook` 在首个发布后抛 `SimulatedCrash`，留下 `EXECUTING` + 1 个已发布输出 |
| `frontend/playwright.config.ts`、`frontend/e2e/helpers.ts` | Playwright 配置（headless、1480×1000、zh-CN、workers 1、失败留 trace/截图）与合成数据集/快照/哈希/API 客户端/UI 流程助手 |
| `frontend/e2e/workbench.spec.ts` | P4-E2E-01 全流程 + 确认前无目标写入 + 源快照不变 + 副本 SHA-256 校验 + 报告 CSV |
| `frontend/e2e/plan-change.spec.ts` | P4-E2E-02 改名后旧计划 stale/按钮禁用/旧确认 409，重建计划再确认执行 |
| `frontend/e2e/recovery.spec.ts` | P4-E2E-03 中断不自动续跑 → 对账（不复制）→ PARTIAL → 剩余计划（新目标目录，ALREADY_VERIFIED）→ 重新确认 → 两目录合计副本数与 SHA 一致 |
| `scripts/p4_verify.py` | 一键验收：pytest（p4 + 全量）→ 前端构建 → Playwright E2E → CLI 检查（非回环拒绝、无确认/执行快捷入口、`organizer serve` 同源 SPA/API 与会话校验），输出 `p4_report.{json,md}` |

## 3. 关键行为与决策（P4 锁定）

1. **固定界面唯一确认入口**：`confirm-and-organize` 路由只调用 P3 的 `confirm_and_start`（会话/CSRF/Origin/显式 `confirmation:true`/计划最新性/修订/摘要/评审/目标只读预检），随后才提交后台执行作业；UI 按钮固定位置、文案与禁用条件由服务端 `can_confirm`/`blockers` 决定，前端不做任何绕过判断。CLI 无确认/执行命令。
2. **同源回环安全边界**：服务仅绑定回环地址；API 中间件拒绝非回环 `Host`、非回环 `Origin`、`Sec-Fetch-Site: cross-site`；会话 cookie 为 HttpOnly + SameSite=Strict，CSRF 头仅存内存；所有 API 响应 `no-store`，错误信封统一且不含密钥或文件正文。
3. **分析/整理分离与只读预览**：分析、分类体系、归类、命名、计划生成均只读源目录、不创建目标目录（E2E 在点击确认前断言目标目录不存在且源快照一致）；计划预览页的筛选/搜索只影响查看，执行范围始终是冻结计划全部条目。
4. **计划变更即失效**：任何影响计划的审核/命名修改都会 bump 任务 revision；旧计划 `stale=true`、`can_confirm=false`、UI 显示 `PLAN_STALE` 并禁用确认按钮，服务端对旧 revision/digest 返回 409 `APPROVAL_STALE`，必须重新生成计划并重新确认。
5. **单次确认与并发**：同一计划重复确认返回 409 `APPROVAL_CONSUMED`（携带原 `execution_id`）；同一任务同时仅允许一个活跃执行；4 线程并发确认仅 1 个 202。
6. **中断不自动续跑**：服务重启后停在 `EXECUTING` 的执行 `running=false`、`can_reconcile=true`，界面只提供“对账（不自动续跑）”；对账前 `remaining-plan` 返回 409 `RECOVERY_REQUIRED`；对账只认领已发布且摘要一致的副本、不复制；剩余计划指向新目标目录、`ALREADY_VERIFIED` 项跳过、必须重新确认后才复制。
7. **显式同意**：任务创建表单展示远程数据范围（LLM/OCR/Embedding），勾选后 `POST /tasks` 以 `consent_remote: true` 记录在任务上；未勾选则分析在 `PAUSED / REMOTE_CONSENT_REQUIRED` 暂停，可由用户后续显式同意后继续。
8. **测试隔离**：确定性离线 provider 只存在于 `tests/p4/`，仅被 pytest 与 `tests/p4/e2e_server.py` 注入；生产 `organizer serve` 始终构造配置的真实 provider（MiniMax / PaddleOCR-VL），不导入测试模块。

## 4. 验收结果

### 4.1 自动化测试

| 命令 | 结果 | 证据 |
|---|---|---|
| `.venv/bin/python -m pytest tests/p4 -q` | **12 passed**（exit 0） | `artifacts/acceptance/p4_20261222/pytest_p4.txt` |
| `.venv/bin/python -m pytest -q` | **176 passed, 4 deselected**（exit 0） | `artifacts/acceptance/p4_20261222/pytest_all.txt` |
| `cd frontend && npm run build` | exit 0（`tsc --noEmit` + vite build） | `artifacts/acceptance/p4_20261222/frontend_build.txt` |
| `cd frontend && npx playwright test` | **3 passed**（45.2s） | `artifacts/acceptance/p4_20261222/e2e_output.txt` |
| `.venv/bin/python scripts/p4_verify.py --run-id p4_20261222` | **PASS 8/8** | `artifacts/acceptance/p4_20261222/p4_report.{json,md}` |

### 4.2 真实浏览器 E2E（截图 21 张：`artifacts/acceptance/p4_20261222/screenshots/`）

| 用例 | 步骤与断言 | 关键截图 |
|---|---|---|
| P4-E2E-01 全流程（`workbench.spec.ts`） | 表单选择临时目录 + 勾选同意 → 创建 → 分析（已发现 7 对象，源快照不变）→ 生成/确认分类体系 → 归类（三栏）→ 查看文件画像/证据/解析片段 → 待审核项显式设分类 + 待确认建议批量确认 → 命名分隔符改 `-` → 生成冻结计划（摘要 COPY 6 / SKIP 1，映射表 7 行原名→目标路径）→ **点击确认前断言目标目录不存在、源快照不变** → 点击固定按钮“确认并开始整理” → 执行页“已完成 / 全部复制完成 / fixed_ui / 原件未变化 / 全部副本 SHA-256 一致 / 已校验 6 / 计划复制 6” → 磁盘校验：目标恰为 6 个 COPY 文件且每个 SHA 等于源与报告 `expected_sha256`；源快照不变；CSV 报告含 `source_rel`/`target_rel` | `01`–`12` |
| P4-E2E-02 旧确认失效（`plan-change.spec.ts`） | 生成计划 v1 → 返回审核把“营业执照”改名为“重命名_营业执照.txt”（revision 递增）→ 预览页显示“计划已过期”并禁用确认按钮 → API 用旧 revision/digest 确认返回 409（`APPROVAL_STALE`/`REVISION_CONFLICT`）且目标不存在 → 重新生成计划（新 plan_id，映射表含新名）→ 确认执行完成，目标 6 个文件中含重命名后的营业执照且 SHA 与源一致 | `20`–`24` |
| P4-E2E-03 中断恢复（`recovery.spec.ts`） | `seed_interrupted.py` 预置崩溃（`EXECUTING`，目标 1 个已发布文件）→ 启动服务打开执行页显示“检测到执行被中断…系统不会自动继续复制” → 等待 2.5s 目标文件集合与源均不变、API `running=false`、未对账时 `remaining-plan` 409 `RECOVERY_REQUIRED` → 点击“对账（不自动续跑）” → “部分完成”，已校验 1，目标仍 1 个文件 → 点击“生成剩余计划（5 项，需重新确认）” → 预览新目标目录（不存在、非旧目录、COPY 5 / SKIP 2 含 `ALREADY_VERIFIED`）→ 点击确认并开始整理 → “已完成 / 已校验 5 / 计划复制 5” → 两目录合计 6 个输出且 SHA 集合等于全部已校验 COPY 的期望摘要；源快照不变 | `30`–`33` |

### 4.3 测试 ID 与安全项映射

| ID | 覆盖 | 证据 | 结果 |
|---|---|---|---|
| T-13 | 分析后 UI 全量预览：目录树/映射/异常/空间/目标/版本齐全，筛选不改执行范围 | `workbench.spec.ts`（计划摘要 7 项、COPY 6/SKIP 1、跳过原因统计、映射表 7 行、筛选只读）；`test_api_flow.py`（筛选/搜索只读、plan 视图字段） | PASS |
| T-14 | 实际浏览器点击确认：确认前无目标写入，确认后才有复制，同一摘要与计划 | `workbench.spec.ts`（确认前 `fs.existsSync(target)==false` + 源快照一致；点击后执行页与磁盘校验）；`plan-change.spec.ts`（旧确认 409 且无目标目录） | PASS |
| T-15 | 全量正常 COPY：原件不变、副本 SHA 一致、报告计数闭合 | `workbench.spec.ts`（6 副本逐一 SHA 对比 + 报告 `closed=true`）；`test_api_flow.py::test_full_api_flow_confirm_and_execute` | PASS |
| T-17 | 复制中断/部分完成/重启：保留原件、不自动执行、剩余计划再确认 | `recovery.spec.ts`（全程 UI + 磁盘校验）；`test_api_flow.py::test_interrupted_execution_requires_reconcile_and_new_confirmation` | PASS |
| SEC-01 | 启动分析、取消、重启、生成预览时源/目标写入为 0 | `workbench.spec.ts`（分析后/计划后/确认前源快照不变且无目标目录）；`test_api_flow.py`；`test_api_security.py::test_unauthenticated_or_unconfirmed_confirm_never_writes` | PASS |
| SEC-02 | 直接请求执行接口：未授权/无会话/无 CSRF/错 Origin 拒绝且不建输出目录 | `test_api_security.py::test_all_endpoints_require_valid_session`、`test_session_creation_requires_loopback_origin`、`test_cross_origin_and_cross_site_requests_rejected`、`test_unauthenticated_or_unconfirmed_confirm_never_writes` | PASS |
| SEC-03 | 模型输出伪造 approval/A2UI 触发/CLI --yes 均拒绝 | P3 `test_sec03_*`；P4 请求模型 `extra="forbid"` + `StrictBool`（`confirmation:"yes"` 422、额外字段 422）；`p4_verify.py::cli_has_no_confirm_or_execute_shortcut` | PASS |
| SEC-04 | 确认后修改分类/名称/目标/revision/digest → 旧授权失效 | `plan-change.spec.ts`；`test_api_flow.py::test_plan_change_invalidates_old_confirmation`；`test_api_security.py::test_stale_revision_reviews_rejected` | PASS |
| SEC-05 | 双击/并发/重放至多一个执行，批准不可重复消费 | `test_api_security.py::test_concurrent_confirm_requests_start_at_most_one_execution`；P3 单次消费测试 | PASS |
| SEC-06 | 扫描后修改源、复制中修改源、同大小同 mtime 变化 → 停止/失效 | P3 `test_sec06_*` + `p3_verify.py`；P4 执行前只读重验与报告 `source_integrity` 展示 | PASS |
| SEC-07 | `../`、绝对目标路径、源/目标嵌套、Unicode 路径变体 | `test_api_security.py::test_arbitrary_ids_paths_and_targets_are_rejected`（`TARGET_INSIDE_SOURCE`/`TARGET_IN_APP_DATA`/`INVALID_TARGET_PATH`/`/..%2f..%2fetc%2fpasswd` 404 无泄露） | PASS |
| SEC-08 | 符号链接/执行中替换/非普通文件 | P3 `test_sec08_*`；P4 分类树将 `Demo.app` 标记为 `PACKAGE_DIRECTORY` 跳过不复制（E2E 可见） | PASS |
| SEC-09 | 已存在目标/同名/竞态创建 → 不覆盖 | `test_api_security.py`（`TARGET_EXISTS` 且 `keep.txt` 保留）；P3 `test_sec09_*` | PASS |
| SEC-10 | 空间不足/权限不足/读写失败 → 停止并报告，源不变 | P3 `test_sec10_*`；P4 执行页展示 `error`/逐项状态与源完整性 | PASS |
| SEC-11 | 崩溃各节点不重发不覆盖不自动继续 | `recovery.spec.ts`（真实服务重启后的中断执行 + 对账 + 剩余计划）；`test_api_flow.py`；P3 `test_recovery.py` | PASS |
| SEC-12 | 清理非本次/已修改副本拒绝，需单独确认 | `test_api_flow.py`（无确认 403 `APPROVAL_REQUIRED`，有确认仅删本次未修改副本）；P3 `test_sec12_*`；执行页清理按钮二次确认 | PASS |
| SEC-13 | 文档内容含 prompt injection/宏/可执行命令按数据处理 | P1/P2 测试；执行按字节原样复制（E2E 中二进制 `blob.xyz` 复制后 SHA 一致） | PASS |
| SEC-14 | 未同意远程处理不外发；敏感值不入日志/响应 | `TaskPage` 同意复选框 + 任务存储 `consent_remote`；`test_api_security.py::test_response_hardening_headers_and_no_secret_leak`（meta.provider 仅 4 键）；`p4_verify.py` CLI 检查 | PASS |
| SEC-15 | 大文件/损坏包/资源耗尽 → 预算限制、不解包未知归档 | P1/P2 测试；`Demo.app` 作为目录包跳过不进入；计划/执行沿用 P3 空间与预算检查 | PASS |
| SEC-16 | 服务绑定、跨域、任意路径预览 | `p4_verify.py::cli_serve_refuses_non_loopback_host`、`cli_serve_serves_spa_and_api_same_origin`（CSP、无会话 403、无 Origin 403、`no-store`）；`test_api_security.py` Host/Origin/Sec-Fetch-Site 测试；SPA 路径穿越防护 | PASS |

### 4.4 E2E 过程中发现并修复的问题

- **显式同意在路由切换后丢失**：`App` 中首页与任务页是两处 `TaskPage` 实例，创建任务跳转后复选框状态重置，点击“开始分析”会以 `consent_remote=false` 请求而在 `PAUSED / REMOTE_CONSENT_REQUIRED` 暂停。修复：`POST /tasks` 接受并存储表单勾选的 `consent_remote`；任务页加载时用 `detail.consent_remote` 回填复选框。测试仍验证未同意时分析会暂停（`test_api_security` 之外由任务详情 `consent_remote` 体现）。
- **中断执行页的取消按钮**：原先只要 `state=EXECUTING` 就渲染禁用的“取消执行”按钮，容易误导为可操作；改为仅 `can_cancel`（服务端确认本进程正在执行）时显示。
- **副本完整性文案**：校验 0 项时显示“存在不一致”不准确，改为“尚未校验副本（校验 0 项）”。

## 5. 已知限制

- **E2E 使用确定性离线 provider**：验证的是工作台流程、授权、确认、执行与恢复语义，不代表真实模型（MiniMax-M3.1-Flash / PaddleOCR-VL）的分类与命名质量；真实盲测属 P5。
- **未录制视频**：浏览器证据为 21 张关键状态截图 + Playwright 断言 + 报告（`p4_report.json`/`e2e_output.txt`）；失败时配置了 trace 保留。
- **后台作业为进程内线程**：服务重启后作业状态丢失；执行中断由数据库中的执行状态与对账流程恢复（已由 E2E-03 验证），分析中断由任务状态与检查点恢复（P1/P2）。
- **单用户本地会话**：`LocalSessionStore` 为内存态，服务重启后需重新建立会话（前端自动重建）；无多用户/权限模型，V1 定位单机回环使用。
- **剩余计划溯源展示**：`GET /plans/{id}` 不包含 `previous_execution_id`（`remaining_plan` 的响应与预览含该字段，但冻结计划 schema `additionalProperties: false` 未扩展），因此剩余计划的预览页不显示“剩余计划来源”一行；不影响正确性，后续可在不改冻结 schema 的前提下通过独立只读关联表补充。
- **真实 `organizer serve` 的无密钥场景**：验收中仅验证健康检查、同源 SPA/API、会话/CSRF 与元数据；真实分析需要配置的 MiniMax Key（已存于 `~/.config/smart-file-organizer/credentials.env`，0600，不入仓库）。

## 6. 下一步

P4 已交付并验收。下一步进入 P5（真实开发集与盲测验收：Q-01—10，使用真实 MiniMax-M3.1-Flash 与 PaddleOCR-VL 对合成开发集与真实样例运行完整工作台流程，输出质量与安全验收报告）。等待用户确认后开始。
