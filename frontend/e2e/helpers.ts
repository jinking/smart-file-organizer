// Shared helpers for the real-browser E2E specs (synthetic data only).
import { spawn, spawnSync, type ChildProcess } from "node:child_process";
import crypto from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { expect, type Page } from "@playwright/test";

// ESM (package.json "type": "module"): resolve paths from this module's URL.
const HERE = path.dirname(fileURLToPath(import.meta.url));
export const ROOT = path.resolve(HERE, "..", "..");
export const PY = path.join(ROOT, ".venv", "bin", "python");
export const SHOTS = process.env.SFO_E2E_SHOTS || path.join(ROOT, "artifacts", "acceptance", "p4_e2e_shots");

const FIXTURE_DOCX = path.join(ROOT, "benchmarks", "synthetic", "p0", "contract_zh.docx");

const TEXT_FILES: Record<string, string> = {
  "合同/维保服务合同.txt":
    "维保服务合同\n合同编号：HT-2026-002\n甲方：北京星河科技有限公司\n乙方：上海明远医疗设备有限公司\n服务内容：彩色多普勒超声诊断仪年度维护保养，服务期限 2026-12-01 至 2027-11-30。\n",
  "检测报告/超声诊断仪检测报告.txt": "产品检测报告\n检测编号：JC-2026-088\n产品型号：XH-9000\n检测结论：合格。\n",
  "会议纪要/项目启动会纪要.txt": "会议纪要\n时间：2026-12-01\n主题：医疗设备采购项目启动会\n参会：北京星河科技有限公司\n",
  "资质/营业执照.txt": "营业执照\n统一社会信用代码：91110108MA01ABCD1X\n名称：北京星河科技有限公司\n",
  "Demo.app/Contents/info.txt": "bundle inner",
};

export interface Dataset {
  base: string;
  src: string;
  dataDir: string;
}

export function makeDataset(prefix: string): Dataset {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), `sfo-e2e-${prefix}-`));
  const src = path.join(base, "dataset");
  const dataDir = path.join(base, "appdata");
  fs.mkdirSync(src, { recursive: true });
  fs.mkdirSync(dataDir, { recursive: true });
  for (const [rel, content] of Object.entries(TEXT_FILES)) {
    const dest = path.join(src, rel);
    fs.mkdirSync(path.dirname(dest), { recursive: true });
    fs.writeFileSync(dest, content, "utf-8");
  }
  const docxDest = path.join(src, "合同", "设备采购合同.docx");
  fs.mkdirSync(path.dirname(docxDest), { recursive: true });
  fs.copyFileSync(FIXTURE_DOCX, docxDest);
  const binDest = path.join(src, "未知", "blob.xyz");
  fs.mkdirSync(path.dirname(binDest), { recursive: true });
  fs.writeFileSync(binDest, Buffer.concat(Array.from({ length: 20 }, () => Buffer.from([0x80, 0x81, 0xff, 0xfe, 0x00, 0x90]))));
  return { base, src, dataDir };
}

export function sha256File(file: string): string {
  return crypto.createHash("sha256").update(fs.readFileSync(file)).digest("hex");
}

/** Snapshot of every regular file under root: relative posix path -> sha256. */
export function snapshotTree(root: string): Record<string, string> {
  const out: Record<string, string> = {};
  if (!fs.existsSync(root)) return out;
  const walk = (dir: string) => {
    for (const name of fs.readdirSync(dir).sort()) {
      const full = path.join(dir, name);
      const st = fs.lstatSync(full);
      if (st.isDirectory()) walk(full);
      else if (st.isFile()) out[path.relative(root, full).split(path.sep).join("/")] = sha256File(full);
    }
  };
  walk(root);
  return out;
}

export async function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.on("error", reject);
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      const port = typeof addr === "object" && addr ? addr.port : 0;
      srv.close(() => resolve(port));
    });
  });
}

export interface ServerHandle {
  proc: ChildProcess;
  base: string;
  port: number;
  stderr: string[];
}

export async function startServer(dataDir: string, port: number): Promise<ServerHandle> {
  const stderr: string[] = [];
  const proc = spawn(PY, ["-m", "tests.p4.e2e_server", "--data-dir", dataDir, "--port", String(port)], {
    cwd: ROOT,
    stdio: ["ignore", "pipe", "pipe"],
  });
  proc.stderr?.on("data", (d) => stderr.push(String(d)));
  const base = `http://127.0.0.1:${port}`;
  const deadline = Date.now() + 30_000;
  while (Date.now() < deadline) {
    try {
      const r = await fetch(`${base}/api/v1/health`);
      if (r.ok) return { proc, base, port, stderr };
    } catch {
      /* not ready yet */
    }
    await new Promise((r) => setTimeout(r, 150));
  }
  proc.kill("SIGKILL");
  throw new Error(`e2e server did not start: ${stderr.join("")}`);
}

export async function stopServer(h: ServerHandle): Promise<void> {
  if (h.proc.exitCode !== null) return;
  await new Promise<void>((resolve) => {
    const t = setTimeout(() => {
      h.proc.kill("SIGKILL");
      resolve();
    }, 3000);
    h.proc.once("exit", () => {
      clearTimeout(t);
      resolve();
    });
    h.proc.kill("SIGTERM");
  });
}

// ------------------------------------------------------------------ API client
export interface ApiResult {
  status: number;
  body: any;
}

export interface ApiClient {
  base: string;
  origin: string;
  csrf: string;
  get(path: string): Promise<ApiResult>;
  post(path: string, body?: unknown): Promise<ApiResult>;
  put(path: string, body?: unknown): Promise<ApiResult>;
  patch(path: string, body?: unknown): Promise<ApiResult>;
}

/** Node-side API client with its own loopback session (for assertions/setup). */
export async function apiClient(base: string): Promise<ApiClient> {
  const origin = base;
  const r = await fetch(`${base}/api/v1/session`, {
    method: "POST",
    headers: { Origin: origin, "Content-Type": "application/json" },
    body: "{}",
  });
  const data: any = await r.json();
  const setCookie = r.headers.get("set-cookie") || "";
  const cookie = setCookie.split(";")[0];
  const csrf = data.csrf_token as string;
  const call = async (method: string, p: string, body?: unknown): Promise<ApiResult> => {
    const headers: Record<string, string> = { "X-CSRF-Token": csrf, Origin: origin, Cookie: cookie };
    if (body !== undefined) headers["Content-Type"] = "application/json";
    const resp = await fetch(`${base}${p}`, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined });
    const ct = resp.headers.get("content-type") || "";
    const out = ct.includes("application/json") ? await resp.json() : await resp.text();
    return { status: resp.status, body: out };
  };
  return {
    base,
    origin,
    csrf,
    get: (p) => call("GET", p),
    post: (p, b) => call("POST", p, b ?? {}),
    put: (p, b) => call("PUT", p, b ?? {}),
    patch: (p, b) => call("PATCH", p, b ?? {}),
  };
}

// ------------------------------------------------------------------ UI helpers
export async function shot(page: Page, name: string, fullPage = true): Promise<void> {
  fs.mkdirSync(SHOTS, { recursive: true });
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage });
}

export async function waitForApp(page: Page, base: string): Promise<void> {
  await page.goto(`${base}/`);
  await expect(page.locator(".provider-chip")).toContainText("fake-workbench-e2e");
  await expect(page.locator('[data-testid="source-root"]')).toBeVisible();
}

/** Create a task through the UI form and start analysis; waits until REVIEW_READY. */
export async function uiCreateAndAnalyze(page: Page, base: string, src: string, goal = "整理医疗设备采购资料"): Promise<string> {
  await waitForApp(page, base);
  await page.fill('[data-testid="source-root"]', src);
  await page.fill('[data-testid="goal"]', goal);
  await page.check('[data-testid="consent-checkbox"]');
  await page.click('[data-testid="create-task"]');
  await expect(page.locator('[data-testid="task-progress"]')).toBeVisible();
  await expect(page.locator('[data-testid="start-analyze"]')).toBeVisible();
  await page.click('[data-testid="start-analyze"]');
  await expect(page.locator('[data-testid="goto-review"]')).toBeVisible({ timeout: 60_000 });
  const taskId = new URL(page.url()).hash.split("/")[2];
  return taskId;
}

/** From the review page: generate taxonomy, confirm it, classify. */
export async function uiTaxonomyAndClassify(page: Page): Promise<void> {
  await expect(page.locator('[data-testid="generate-taxonomy"]')).toBeVisible();
  await page.click('[data-testid="generate-taxonomy"]');
  await expect(page.locator('[data-testid="taxonomy-draft"]')).toBeVisible({ timeout: 60_000 });
  await page.click('[data-testid="confirm-taxonomy"]');
  await expect(page.locator('[data-testid="classify-cta"]')).toBeVisible({ timeout: 20_000 });
  await page.click('[data-testid="classify"]');
  await expect(page.locator('[data-testid="taxonomy-tree"]')).toBeVisible({ timeout: 60_000 });
  await expect(page.locator('[data-testid="file-list"]')).toBeVisible();
}

/** Resolve every NEEDS_REVIEW item via "set category to 其他资料", then batch-confirm the rest. */
export async function uiResolveAllReviews(page: Page): Promise<void> {
  // 1. needs review items one by one
  for (let i = 0; i < 12; i++) {
    const nrBadge = page.locator('[data-testid="tree-needs-review"] .count');
    const count = Number((await nrBadge.textContent()) || "0");
    if (count === 0) break;
    await page.click('[data-testid="tree-needs-review"]');
    const rows = page.locator('[data-testid="file-list"] .file-row');
    await expect(rows).toHaveCount(count);
    await rows.first().click();
    await expect(page.locator('[data-testid="file-detail"] [data-testid="category-select"]')).toBeVisible();
    await page.selectOption('[data-testid="category-select"]', "cat-other");
    await page.click('[data-testid="set-category"]');
    await expect(page.locator('[data-testid="file-list"] .file-row')).toHaveCount(count - 1, { timeout: 20_000 });
  }
  // 2. batch confirm proposed items
  await page.click('[data-testid="tree-proposed"]');
  const proposedRows = page.locator('[data-testid="file-list"] .file-row');
  const proposedCount = await proposedRows.count();
  if (proposedCount > 0) {
    await page.check('[data-testid="select-all"]');
    await expect(page.locator('[data-testid="selected-count"]')).toContainText(`已选 ${proposedCount} 项`);
    await page.click('[data-testid="batch-confirm"]');
    await expect(page.locator('[data-testid="selected-count"]')).toContainText("已选 0 项", { timeout: 20_000 });
  }
  // 3. anything still unconfirmed (proposed filter should be empty; confirm leftovers via all view)
  await page.click('[data-testid="tree-all"]');
  await expect(page.locator('[data-testid="review-complete"]')).toBeVisible({ timeout: 20_000 });
}

/** Full UI flow from the task page to a frozen plan on the preview page. */
export async function uiFlowToPlan(
  page: Page,
  base: string,
  src: string,
  opts: { naming?: boolean } = {},
): Promise<{ taskId: string }> {
  const taskId = await uiCreateAndAnalyze(page, base, src);
  await page.click('[data-testid="goto-review"]');
  await expect(page.locator('[data-testid="taxonomy-empty"], [data-testid="taxonomy-draft"]')).toBeVisible();
  await uiTaxonomyAndClassify(page);
  await uiResolveAllReviews(page);
  if (opts.naming) {
    await page.click('[data-testid="open-naming"]');
    await expect(page.locator('[data-testid="naming-editor"]')).toBeVisible();
    await page.selectOption('[data-testid="naming-separator"]', "-");
    await page.click('[data-testid="naming-save"]');
    await expect(page.locator('[data-testid="naming-editor"]')).toHaveCount(0);
  }
  await page.click('[data-testid="goto-preview"]');
  await expect(page.locator('[data-testid="build-plan"]')).toBeVisible();
  await page.click('[data-testid="build-plan"]');
  await expect(page.locator('[data-testid="plan-summary"]')).toBeVisible();
  await expect(page.locator('[data-testid="confirm-organize"]')).toBeEnabled();
  return { taskId };
}
