// P5: capture the real workbench UI for a live task (read-only screenshots for user review).
// Usage: cd frontend && node ../scripts/p5_ui_shots.mjs <base> <outDir> <taskId> <prefix>
import { chromium } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";

const [base, outDir, taskId, prefix = "ui"] = process.argv.slice(2);
if (!base || !outDir || !taskId) {
  console.error("usage: node p5_ui_shots.mjs <base> <outDir> <taskId> <prefix>");
  process.exit(2);
}
fs.mkdirSync(outDir, { recursive: true });

const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({ viewport: { width: 1480, height: 1000 }, locale: "zh-CN" });
const page = await context.newPage();
const shots = [];
const notes = {};

async function shot(name) {
  const file = path.join(outDir, `${prefix}-${name}.png`);
  await page.screenshot({ path: file, fullPage: true });
  shots.push(file);
}

try {
  await page.goto(base, { waitUntil: "domcontentloaded" });
  await page.waitForSelector(".provider-chip", { timeout: 30000 }).catch(() => {});
  notes.provider = (await page.locator(".provider-chip").innerText().catch(() => "")).trim();
  await page.waitForTimeout(1500);

  await page.goto(`${base}/#/task/${taskId}`, { waitUntil: "domcontentloaded" });
  await page.waitForSelector('[data-testid="task-state"]', { timeout: 30000 });
  await page.waitForTimeout(1200);
  notes.task_state = (await page.locator('[data-testid="task-state"]').innerText()).trim();
  notes.progress = (await page.locator('[data-testid="progress-text"]').innerText().catch(() => "")).trim();
  await shot("01-task-analysis");

  await page.goto(`${base}/#/task/${taskId}/review`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(3000);
  notes.review_text = (await page.locator("main").innerText()).slice(0, 400);
  await shot("02-review");

  await page.goto(`${base}/#/task/${taskId}/preview`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(2500);
  notes.preview_text = (await page.locator("main").innerText()).slice(0, 400);
  await shot("03-preview");

  await page.goto(`${base}/#/task/${taskId}/execution`, { waitUntil: "domcontentloaded" });
  await page.waitForTimeout(2500);
  notes.execution_text = (await page.locator("main").innerText()).slice(0, 500);
  await shot("04-execution");
} catch (err) {
  notes.error = String(err).slice(0, 500);
  await shot("error").catch(() => {});
} finally {
  await browser.close();
}
console.log(JSON.stringify({ taskId, shots, notes }, null, 1));
