# 07｜P0 环境验证与工程基线记录

日期：2026-12-22 · 范围：P0 工程初始化与依赖验证

## 1. 实际环境

| 项 | 值 |
|---|---|
| OS | macOS 26.5.2 (Darwin 25.5.0) x86_64 |
| Python | 3.12.13（项目隔离 `.venv`） |
| 包管理 | uv（`uv.lock` 锁定 67 个包，最终环境约 299 MB） |
| Node | 22.23.4（P4 前端使用，P0 未安装前端依赖） |
| LibreOffice | `/usr/local/bin/soffice`（仅用于生成旧版 Office 合成夹具） |
| 磁盘可用 | 约 50 GB |
| LLM API Key | 已配置 MiniMax M3.1 Flash（OpenAI 兼容 `https://api.minimaxi.com/v1`，`MINIMAX_API_KEY` 存于 `~/.config/smart-file-organizer/credentials.env`，0600，不入库） |

## 2. 依赖与许可证

详见 `artifacts/acceptance/p0_20261222/environment_report.md` 与 `dependency_licenses.json`。

- Magika 1.0.3（Apache-2.0）+ onnxruntime 1.23.2（MIT）
- MarkItDown 0.1.10（MIT），extras：`pdf,docx,pptx,xlsx,xls`
- Pydantic 2.14.4（MIT）、jsonschema 4.26.0（MIT）、openai 3.74.1（Apache-2.0）
- Pillow 13.0.0（MIT-CMU）、requests 2.34.2（Apache-2.0）
- 测试夹具生成：reportlab、python-docx、openpyxl、python-pptx、pytest

锁定原因（实测踩坑）：

- `cryptography` 51.0.1 在 macOS x86_64 无 wheel 且需 Rust 编译 → 固定 48.0.0（有 universal2 wheel）。
- `onnxruntime` 1.32.0 不再提供 macOS x86_64 wheel → 固定 1.23.2。
- 构建后端改用 hatchling（setuptools 84 editable 构建在本机报 EEXIST）。
- 本地 PaddleOCR/PaddlePaddle 栈经实测可安装运行（PP-OCRv5，中文图片/渲染页识别通过），但按用户 2026-12-22 指令改用其提供的 PaddleOCR-VL 云端 API 解析影印版 PDF，已从依赖中移除，避免重型依赖与 PDF 转图复杂度。

## 3. P0 验证结果

运行命令：

```bash
uv sync --frozen --all-groups
.venv/bin/python scripts/make_synthetic_fixtures.py
.venv/bin/python scripts/p0_verify.py --run-id p0_20261222
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest -q -m cloud
```

| 检查 | 结果 | 证据 |
|---|---|---|
| Magika 类型识别 | PASS（16 个合成夹具） | `p0_report.json` → checks.magika |
| MarkItDown 中文提取（PDF/docx/xlsx/pptx/xls） | PASS | checks.markitdown |
| 扫描版 PDF OCR（PaddleOCR-VL 云端） | PASS，0.3s | checks.ocr_cloud_pdf |
| 混合 PDF OCR（PaddleOCR-VL 云端） | PASS，2 页 | checks.ocr_cloud_pdf |
| 中文图片 OCR（PaddleOCR-VL 云端） | PASS，0.31s | checks.ocr_cloud_pdf |
| 路径安全原语与不覆盖发布 | PASS（5 项） | checks.safe_fs |
| LLM 结构化输出（MiniMax M3.1 Flash，OpenAI 兼容） | PASS，约 4.4s，1 次通过 | `artifacts/acceptance/llm_20261222/llm_check.json` |
| pytest 默认测试 | 32 passed, 3 deselected | test_results_default.txt |
| pytest cloud 测试（OCR 2 + LLM 1） | 3 passed | `artifacts/acceptance/llm_20261222/test_results_cloud.txt` |

## 4. 关键发现与支持矩阵

1. **扫描 PDF**：MarkItDown 返回空文本 → 进入 OCR 分支；云端 PaddleOCR-VL 对 1 页扫描 PDF 返回完整中文文本（含合同编号与型号）。
2. **旧版 Office**：`.xls` 经 `markitdown[xls]` 可用；`.doc` / `.ppt` MarkItDown 无转换器 → 路由到 MetadataExtractor，状态 `METADATA_ONLY`，不引入额外重型解析器。
3. **压缩包**：MarkItDown 的 ZipConverter 会列出内部文件名并读取内容，实测确认；产品层必须将 zip/rar/7z/tar/gz 等直接路由至 MetadataExtractor，绝不调用 MarkItDown。
4. **macOS 路径原语**：Python `os` 在 macOS 上不支持 `open/link/unlink/mkdir` 的 `dir_fd`；`backend/security/safe_fs.py` 用 ctypes 调用 libc `openat/mkdirat/linkat/unlinkat`，逐级 `O_NOFOLLOW`，用原子 `linkat` 实现不覆盖发布（`EEXIST` 即拒绝），并用并发线程测试验证仅一个成功。
5. **云端 OCR 授权**：PaddleOCR-VL API 会把文件上传至 `paddleocr.aistudio-app.com`。P1 起所有远程 OCR/LLM 调用必须经数据授权记录（data consent）后才可执行；P0 仅用合成夹具验证。Token 存于 `~/.config/smart-file-organizer/credentials.env`（0600），不在仓库、报告、日志中输出。
6. **MiniMax M3.1 Flash 接入（OpenAI 兼容）**：`https://api.minimaxi.com/v1`（中国站；国际站 `api.minimax.io` 对该 key 返回 401），模型名 `MiniMax-M3.1-Flash`。实测 `response_format={"type":"json_object"}` 有效；`json_schema`（strict）被服务端忽略，模型不按 schema 输出。因此 `backend/llm/provider.py` 采用 `json_object` + 提示词内嵌 JSON Schema + 本地 jsonschema 校验，校验失败允许一次纠正请求，传输错误（429/5xx/超时）有限退避重试。响应含 `reasoning_content` 与 `usage.completion_tokens_details.reasoning_tokens`，`content` 为纯 JSON。

## 5. 待定参数（未锁定，不视为已验收）

- PDF 文本充分性阈值：100 有效字符 / 5% 乱码比例（初始建议）
- OCR 页预算与超时/重试：待 P1 实测
- 模型输入 Token 预算：目标 2500（初始建议）
- 聚类算法与距离阈值：待 P2 开发集对照
- 旧版 Office 支持：`.doc/.ppt` 当前仅元数据；`.xls` 支持文本提取

## 6. 已知限制

- 云端 OCR 依赖网络与用户提供的 API 额度；无 token 或网络失败时该文件标记失败/待处理，不伪造文本。
- LLM 通道（MiniMax M3.1 Flash，OpenAI 兼容）已接入并实测；P1 语义画像/采样/缓存逻辑尚未实现。
- 前端（P4）尚未初始化。
