// V1.1-E2E-01: real-browser acceptance for the upgraded review workbench.
// Covers: 3-pane layout + 4-step nav, original/suggested name comparison,
// naming rationale + field evidence, keep-original / use-suggestion / manual name,
// evidence-backed relations panel, category edit entry, evidence sufficiency and
// pending-review / execution blocker hints. No source writes.
import { test, expect } from "@playwright/test";
import { apiClient, freePort, makeDataset, shot, startServer, stopServer, uiCreateAndAnalyze, uiTaxonomyAndClassify } from "./helpers";

test("V1.1-E2E-01 审核工作台升级：命名对比、字段证据、三操作、关联面板与阻塞提示", async ({ page }) => {
  const ds = makeDataset("v11-review");
  const port = await freePort();
  const srv = await startServer(ds.dataDir, port);
  try {
    const taskId = await uiCreateAndAnalyze(page, srv.base, ds.src);
    await page.click('[data-testid="goto-review"]');
    await uiTaxonomyAndClassify(page);
    const api = await apiClient(srv.base);

    // four-stage navigation and three-pane layout preserved
    await expect(page.locator("nav.steps .step")).toHaveCount(4);
    await expect(page.locator(".review-grid > .tree")).toBeVisible();
    await expect(page.locator(".review-grid > .filelist")).toBeVisible();
    await expect(page.locator(".review-grid > .detail-pane")).toBeVisible();

    // pending review count + execution blockers
    await expect(page.locator('[data-testid="pending-review-count"]')).toContainText("待审核");
    await expect(page.locator('[data-testid="execution-blockers"]')).toContainText("执行阻塞提示");
    const detailRes = await api.get(`/api/v1/tasks/${taskId}`);
    expect(detailRes.status).toBe(200);
    expect(typeof detailRes.body.pending_review_count).toBe("number");
    expect(Array.isArray(detailRes.body.execution_blockers)).toBe(true);

    // select a parsed contract file
    const contractRow = page.locator('[data-testid="file-list"] .file-row', { hasText: "设备采购合同.docx" }).first();
    await expect(contractRow).toBeVisible();
    await contractRow.click();
    await expect(page.locator('[data-testid="naming-compare"]')).toBeVisible();
    await expect(page.locator('[data-testid="naming-original"]')).toContainText("设备采购合同.docx");
    await expect(page.locator('[data-testid="naming-suggested"]')).toBeVisible();
    await expect(page.locator('[data-testid="naming-reason"]')).toBeVisible();
    await expect(page.locator('[data-testid="naming-field-evidence"]')).toBeVisible();
    await expect(page.locator('[data-testid="evidence-summary"]')).toBeVisible();
    await expect(page.locator('[data-testid="evidence-fields"]')).toBeVisible();
    await expect(page.locator('[data-testid="relations-panel"]')).toBeVisible();
    await expect(page.locator('[data-testid="category-select"]')).toBeVisible();
    await shot(page, "v11-01-review-upgraded");

    // only evidence-backed relations are rendered
    const relItems = page.locator('[data-testid="relations-panel"] .relation-item');
    const relCount = await relItems.count();
    for (let i = 0; i < relCount; i++) {
      await expect(relItems.nth(i).locator(".evidence-item").first()).toBeVisible();
    }
    const fileId = await contractRow.getAttribute("data-file-id");
    expect(fileId).toBeTruthy();
    const fdRes = await api.get(`/api/v1/tasks/${taskId}/files/${fileId}`);
    expect(fdRes.status).toBe(200);
    for (const rel of fdRes.body.relations || []) {
      expect(rel.evidence.length).toBeGreaterThan(0);
    }
    expect(fdRes.body.evidence_summary).toBeTruthy();
    expect(Array.isArray(fdRes.body.evidence_summary.fields)).toBe(true);
    expect(fdRes.body.file_identity.all_correspond).toBe(true);

    // three explicit naming actions, verified through persisted server fields
    const decision = async () => {
      const r = await api.get(`/api/v1/tasks/${taskId}/files/${fileId}`);
      return r.body.decision?.server_fields?.name_decision || null;
    };
    await page.click('[data-testid="keep-original"]');
    await expect.poll(async () => (await decision())?.choice).toBe("keep_original");
    await expect(page.locator('[data-testid="naming-user-kept-original"]')).toBeVisible();

    await page.click('[data-testid="use-suggestion"]');
    await expect.poll(async () => (await decision())?.choice).toBe("use_suggestion");
    await expect(page.locator('[data-testid="naming-user-use-suggestion"]')).toBeVisible();

    await page.fill('[data-testid="name-input"]', "人工指定合同名称");
    await page.click('[data-testid="manual-name"]');
    await expect.poll(async () => (await decision())?.choice).toBe("manual");
    await expect(page.locator('[data-testid="naming-user-manual"]')).toBeVisible();
    const fdManual = await api.get(`/api/v1/tasks/${taskId}/files/${fileId}`);
    expect(fdManual.body.decision.name_override).toContain("人工指定合同名称");

    // METADATA_ONLY file must never masquerade as parsed content
    const metaRow = page.locator('[data-testid="file-list"] .file-row', { hasText: "blob.xyz" }).first();
    if (await metaRow.count()) {
      await metaRow.click();
      await expect(page.locator('[data-testid="detail-metadata-only"]')).toBeVisible();
      await expect(page.locator('[data-testid="evidence-status"]')).toContainText("仅元数据");
      await expect(page.locator('[data-testid="evidence-metadata-only-notice"]')).toBeVisible();
      await shot(page, "v11-02-metadata-only-review");
    }
  } finally {
    await stopServer(srv);
  }
});
