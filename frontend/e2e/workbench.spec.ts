// P4-E2E-01: real browser full workbench flow on synthetic data.
// Covers: task config -> analysis -> 3-pane review -> naming -> frozen plan preview ->
// assertion that nothing is written before confirmation -> fixed confirm button ->
// copy-only execution -> SHA-256 verification on disk + source unchanged.
import { test, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import {
  apiClient,
  freePort,
  makeDataset,
  sha256File,
  shot,
  snapshotTree,
  startServer,
  stopServer,
  uiResolveAllReviews,
  waitForApp,
} from "./helpers";

test("P4-E2E-01 完整工作台流程：分析→审核→预览→固定确认→仅复制执行→哈希校验", async ({ page }) => {
  const ds = makeDataset("flow");
  const port = await freePort();
  const srv = await startServer(ds.dataDir, port);
  const srcBefore = snapshotTree(ds.src);
  try {
    // ---- 1. task page: choose temp test directory, consent, create & analyze
    await waitForApp(page, srv.base);
    await shot(page, "01-task-form-empty");
    await page.fill('[data-testid="source-root"]', ds.src);
    await page.fill('[data-testid="goal"]', "整理医疗设备采购资料");
    await page.check('[data-testid="consent-checkbox"]');
    await shot(page, "02-task-form-filled");
    await page.click('[data-testid="create-task"]');
    await expect(page.locator('[data-testid="task-progress"]')).toBeVisible();
    await expect(page.locator('[data-testid="task-state"]')).toContainText("新建");
    await page.click('[data-testid="start-analyze"]');
    await expect(page.locator('[data-testid="goto-review"]')).toBeVisible({ timeout: 60_000 });
    const taskId = new URL(page.url()).hash.split("/")[2];
    expect(taskId.length).toBeGreaterThan(8);
    await expect(page.locator('[data-testid="task-state"]')).toContainText("分析完成");
    await expect(page.locator('[data-testid="progress-text"]')).toContainText("已发现 7 个对象");
    await shot(page, "03-analysis-complete");
    // analysis is read-only: source unchanged and no target directory yet
    expect(snapshotTree(ds.src)).toEqual(srcBefore);

    // ---- 2. review page: generate taxonomy, confirm, classify
    await page.click('[data-testid="goto-review"]');
    await expect(page.locator('[data-testid="taxonomy-empty"]')).toBeVisible();
    await shot(page, "04-review-taxonomy-empty");
    await page.click('[data-testid="generate-taxonomy"]');
    await expect(page.locator('[data-testid="taxonomy-draft"]')).toBeVisible({ timeout: 60_000 });
    await expect(page.locator('[data-testid="taxonomy-chips"] .chip').first()).toBeVisible();
    await shot(page, "05-taxonomy-draft");
    await page.click('[data-testid="confirm-taxonomy"]');
    await expect(page.locator('[data-testid="classify-cta"]')).toBeVisible();
    await page.click('[data-testid="classify"]');
    await expect(page.locator('[data-testid="taxonomy-tree"]')).toBeVisible({ timeout: 60_000 });
    await expect(page.locator('[data-testid="file-list"] .file-row')).toHaveCount(7);
    await shot(page, "06-review-three-pane");

    // file detail pane: original name, profile evidence, parsing segments, review actions
    await page.locator('[data-testid="file-list"] .file-row').first().click();
    await expect(page.locator('[data-testid="detail-original-name"]')).not.toBeEmpty();
    await expect(page.locator('[data-testid="detail-actions"]')).toBeVisible();
    await expect(page.locator('[data-testid="file-detail"]')).toContainText("语义画像");
    await expect(page.locator('[data-testid="file-detail"]')).toContainText("解析结果");
    await shot(page, "07-file-detail-evidence");

    // resolve all reviews through the UI: explicit category for NEEDS_REVIEW + batch confirm PROPOSED
    await uiResolveAllReviews(page);
    await expect(page.locator('[data-testid="review-complete"]')).toBeVisible();
    await shot(page, "08-review-complete");

    // naming rule: change separator to "-" (bumps task revision, creates naming v2)
    await page.click('[data-testid="open-naming"]');
    await expect(page.locator('[data-testid="naming-editor"]')).toBeVisible();
    await page.selectOption('[data-testid="naming-separator"]', "-");
    await shot(page, "09-naming-editor");
    await page.click('[data-testid="naming-save"]');
    await expect(page.locator('[data-testid="naming-editor"]')).toHaveCount(0);

    // ---- 3. preview page: build frozen plan (read-only), see full mapping + summary
    await page.click('[data-testid="goto-preview"]');
    await expect(page.locator('[data-testid="build-plan"]')).toBeVisible();
    await shot(page, "10-preview-before-plan");
    await page.click('[data-testid="build-plan"]');
    await expect(page.locator('[data-testid="plan-summary"]')).toBeVisible();
    await expect(page.locator('[data-testid="confirm-organize"]')).toBeEnabled();
    const targetRoot = ((await page.locator('[data-testid="plan-target"]').textContent()) || "").trim();
    expect(targetRoot.length).toBeGreaterThan(0);
    await expect(page.locator('[data-testid="plan-copy-skip"]')).toContainText("COPY 6");
    await expect(page.locator('[data-testid="plan-files-total"]')).toHaveText("7");
    // full mapping table: every object listed with original path and target path
    const rows = page.locator('[data-testid="plan-table"] tbody tr');
    await expect(rows).toHaveCount(7);
    await expect(page.locator('[data-testid="plan-table"]')).toContainText("合同/设备采购合同.docx");
    await expect(page.locator('[data-testid="plan-table"]')).toContainText("未知/blob.xyz");
    const targetCells = page.locator('[data-testid^="plan-target-rel-"]');
    const targetRels: string[] = [];
    for (let i = 0; i < (await targetCells.count()); i++) targetRels.push(((await targetCells.nth(i).textContent()) || "").trim());
    const copyTargets = targetRels.filter((t) => t && t !== "—");
    expect(copyTargets.length).toBe(6);
    for (const t of copyTargets) expect(t).not.toContain("..");

    // CRITICAL assertion BEFORE confirmation: target directory does not exist, source untouched
    expect(fs.existsSync(targetRoot)).toBe(false);
    expect(snapshotTree(ds.src)).toEqual(srcBefore);
    await shot(page, "11-preview-plan-and-fixed-confirm");

    // ---- 4. fixed final confirmation button -> execution page
    await page.click('[data-testid="confirm-organize"]');
    await expect(page.locator('[data-testid="execution-summary"]')).toBeVisible();
    await expect(page.locator('[data-testid="execution-state"]')).toContainText("已完成", { timeout: 60_000 });
    await expect(page.locator('[data-testid="execution-outcome"]')).toContainText("全部复制完成");
    await expect(page.locator('[data-testid="execution-approval"]')).toContainText("fixed_ui");
    await expect(page.locator('[data-testid="source-integrity"]')).toContainText("原件未变化");
    await expect(page.locator('[data-testid="output-integrity"]')).toContainText("全部副本 SHA-256 一致");
    await expect(page.locator('[data-testid="execution-progress"]')).toContainText("已校验 6 / 计划复制 6");
    await expect(page.locator('[data-testid="execution-items"] tbody tr')).toHaveCount(7);
    await shot(page, "12-execution-completed");

    // ---- 5. verify on disk: source unchanged; target has exactly the 6 copies with matching SHA-256
    expect(snapshotTree(ds.src)).toEqual(srcBefore);
    const targetSnap = snapshotTree(targetRoot);
    expect(Object.keys(targetSnap).sort()).toEqual([...copyTargets].sort());

    // verify via report API (independent session)
    const api = await apiClient(srv.base);
    const detail = await api.get(`/api/v1/tasks/${taskId}`);
    expect(detail.status).toBe(200);
    const exId = detail.body.execution.execution_id;
    const rep = await api.get(`/api/v1/executions/${exId}`);
    expect(rep.status).toBe(200);
    const report = rep.body;
    expect(report.state).toBe("COMPLETED");
    expect(report.outcome).toBe("ALL_COPY");
    expect(report.approval.channel).toBe("fixed_ui");
    expect(report.counts.closed).toBe(true);
    const copies = report.items.filter((it: any) => it.operation === "COPY");
    expect(copies.length).toBe(6);
    for (const it of copies) {
      expect(it.state).toBe("VERIFIED");
      const srcSha = sha256File(path.join(ds.src, it.source_rel));
      const dstSha = sha256File(path.join(targetRoot, it.target_rel));
      expect(srcSha).toBe(it.expected_sha256);
      expect(dstSha).toBe(it.expected_sha256);
      expect(targetSnap[it.target_rel]).toBe(srcSha);
    }
    const csv = await api.get(`/api/v1/executions/${exId}/report?format=csv`);
    expect(csv.status).toBe(200);
    expect(String(csv.body)).toContain("source_rel");
    expect(String(csv.body)).toContain("target_rel");
  } finally {
    await stopServer(srv);
    fs.rmSync(ds.base, { recursive: true, force: true });
  }
});
