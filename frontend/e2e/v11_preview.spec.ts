// V1.1-E2E-02: real-browser acceptance for the upgraded plan preview page.
// Covers: full original -> target -> COPY/SKIP mapping, original/suggested name
// comparison + naming rationale, evidence sufficiency, all six V1.1 filter
// dimensions (matching backend filter_counts), preserved manual authorization,
// and no writes to source or target before confirmation.
import { test, expect } from "@playwright/test";
import fs from "node:fs";
import { apiClient, freePort, makeDataset, shot, snapshotTree, startServer, stopServer, uiFlowToPlan } from "./helpers";

const DIMENSIONS = [
  { key: "category_changed", field: "category_changed" },
  { key: "renamed", field: "renamed" },
  { key: "kept_original", field: "kept_original" },
  { key: "conflict", field: "conflict" },
  { key: "skipped", field: "operation" },
  { key: "insufficient_evidence", field: "insufficient_evidence" },
] as const;

test("V1.1-E2E-02 整理方案预览：完整映射、6 类筛选、命名理由与证据状态、授权与只读", async ({ page }) => {
  const ds = makeDataset("v11-preview");
  const port = await freePort();
  const srv = await startServer(ds.dataDir, port);
  const srcBefore = snapshotTree(ds.src);
  try {
    const { taskId } = await uiFlowToPlan(page, srv.base, ds.src);
    const api = await apiClient(srv.base);
    const detail = await api.get(`/api/v1/tasks/${taskId}`);
    expect(detail.status).toBe(200);
    const planId = detail.body.plan?.plan_id;
    expect(planId).toBeTruthy();
    const pvRes = await api.get(`/api/v1/plans/${planId}`);
    expect(pvRes.status).toBe(200);
    const view = pvRes.body;
    const entries: any[] = view.entries;
    expect(entries.length).toBe(7);

    // every file has an explicit COPY or SKIP state; frozen plan matches displayed mapping
    for (const e of entries) {
      expect(["COPY", "SKIP"]).toContain(e.operation);
      expect(typeof e.original_name).toBe("string");
      // COPY rows always carry a concrete suggested name; SKIP rows with no profile may honestly be null
      if (e.operation === "COPY") expect(typeof e.suggested_name).toBe("string");
      expect(["sufficient", "insufficient", "metadata_only", "missing"]).toContain(e.evidence_status);
    }
    const frozenIds = (view.frozen_plan?.entries || []).map((e: any) => e.file_id);
    expect(entries.map((e) => e.file_id)).toEqual(frozenIds);

    // full mapping rendered: source path -> target path -> operation
    await expect(page.locator('[data-testid="plan-files-total"]')).toHaveText("7");
    await expect(page.locator('[data-testid^="plan-entry-"]')).toHaveCount(7);
    for (let i = 0; i < entries.length; i++) {
      const row = page.locator(`[data-testid="plan-entry-${i}"]`);
      await expect(row).toContainText(entries[i].source_rel);
      await expect(row).toContainText(entries[i].operation);
      const targetText = ((await page.locator(`[data-testid="plan-target-rel-${i}"]`).textContent()) || "").trim();
      expect(targetText).toBe(entries[i].target_rel || "—");
      await expect(row.locator(`[data-testid="plan-name-compare-${i}"]`)).toContainText(entries[i].original_name);
      await expect(row.locator(`[data-testid="plan-name-compare-${i}"]`)).toContainText(entries[i].suggested_name || "—");
      await expect(row.locator(`[data-testid="plan-evidence-status-${i}"]`)).toBeVisible();
      if (entries[i].name_reason) {
        await expect(row.locator(`[data-testid="plan-name-reason-${i}"]`)).toContainText(entries[i].name_reason);
      }
    }
    await shot(page, "v11-03-preview-upgraded");

    // six filter dimensions: counts from backend and rendered rows agree
    const counts: Record<string, number> = view.filter_counts;
    expect(counts).toBeTruthy();
    for (const d of DIMENSIONS) {
      await expect(page.locator(`[data-testid="plan-filter-chip-${d.key}"]`)).toContainText(String(counts[d.key]));
      await page.selectOption('[data-testid="plan-dimension-filter"]', d.key);
      const expectedIds = entries
        .filter((e) => (d.key === "skipped" ? e.operation === "SKIP" : Boolean(e[d.field])))
        .map((e) => e.file_id);
      await expect(page.locator('[data-testid^="plan-entry-"]')).toHaveCount(expectedIds.length);
      if (expectedIds.length === 0) await expect(page.locator('[data-testid="plan-empty"]')).toBeVisible();
      for (let i = 0; i < expectedIds.length; i++) {
        const row = page.locator(`[data-testid="plan-entry-${i}"]`);
        await expect(row).toContainText(entries.find((e) => e.file_id === expectedIds[i])!.source_rel);
      }
    }
    await page.selectOption('[data-testid="plan-dimension-filter"]', "all");
    await expect(page.locator('[data-testid^="plan-entry-"]')).toHaveCount(7);

    // chip toggle and combined filters only affect the view, never the plan
    await page.click('[data-testid="plan-filter-chip-kept_original"]');
    await expect(page.locator('[data-testid^="plan-entry-"]')).toHaveCount(counts.kept_original);
    await page.click('[data-testid="plan-filter-chip-kept_original"]');
    await expect(page.locator('[data-testid^="plan-entry-"]')).toHaveCount(7);
    await page.selectOption('[data-testid="plan-op-filter"]', "COPY");
    await page.selectOption('[data-testid="plan-dimension-filter"]', "renamed");
    const copyRenamed = entries.filter((e) => e.operation === "COPY" && e.renamed).length;
    await expect(page.locator('[data-testid^="plan-entry-"]')).toHaveCount(copyRenamed);
    await page.fill('[data-testid="plan-search"]', "合同");
    const rowsAfterSearch = await page.locator('[data-testid^="plan-entry-"]').count();
    expect(rowsAfterSearch).toBeLessThanOrEqual(copyRenamed);

    // manual authorization preserved and no writes before confirmation
    await expect(page.locator('[data-testid="confirm-organize"]')).toBeVisible();
    expect(view.can_confirm).toBe(true);
    expect(fs.existsSync(view.target_root)).toBe(false);
    expect(snapshotTree(ds.src)).toEqual(srcBefore);
    const pvAfter = await api.get(`/api/v1/plans/${planId}`);
    expect(pvAfter.body.entries.map((e: any) => e.file_id)).toEqual(frozenIds);
  } finally {
    await stopServer(srv);
  }
});
