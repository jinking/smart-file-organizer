// P4-E2E-02: modifying the plan (rename in review) invalidates the old frozen plan and
// old confirmation; a fresh plan must be generated and confirmed again.
import { test, expect } from "@playwright/test";
import fs from "node:fs";
import path from "node:path";
import {
  apiClient,
  freePort,
  makeDataset,
  shot,
  snapshotTree,
  startServer,
  stopServer,
  uiFlowToPlan,
} from "./helpers";

test("P4-E2E-02 修改计划后旧确认失效，重新生成计划并重新确认才执行", async ({ page }) => {
  const ds = makeDataset("planchange");
  const port = await freePort();
  const srv = await startServer(ds.dataDir, port);
  const srcBefore = snapshotTree(ds.src);
  try {
    const { taskId } = await uiFlowToPlan(page, srv.base, ds.src);
    const api = await apiClient(srv.base);

    // capture the frozen plan v1
    const detail1 = (await api.get(`/api/v1/tasks/${taskId}`)).body;
    const plan1Id = detail1.plan.plan_id;
    const plan1 = (await api.get(`/api/v1/plans/${plan1Id}`)).body;
    expect(plan1.can_confirm).toBe(true);
    const targetRoot = plan1.target_root as string;
    expect(fs.existsSync(targetRoot)).toBe(false);
    await shot(page, "20-plan-v1-frozen");

    // go back to review and rename a confirmed file (any plan-affecting change bumps revision)
    await page.click('[data-testid="back-to-review"]');
    await expect(page.locator('[data-testid="taxonomy-tree"]')).toBeVisible();
    await page.click('[data-testid="tree-all"]');
    await page.fill('[data-testid="search-input"]', "营业执照");
    const row = page.locator('[data-testid="file-list"] .file-row').first();
    await expect(row).toHaveCount(1);
    await expect(row).toHaveAttribute("data-review-state", "USER_CONFIRMED");
    await row.click();
    await expect(page.locator('[data-testid="name-input"]')).toBeVisible();
    await page.fill('[data-testid="name-input"]', "重命名_营业执照.txt");
    await page.click('[data-testid="confirm-item"]');
    // wait for the rename to be persisted (revision bump)
    await expect
      .poll(async () => {
        const d = (await api.get(`/api/v1/tasks/${taskId}`)).body;
        return d.revision as number;
      })
      .toBeGreaterThan(detail1.revision);
    await shot(page, "21-review-renamed");

    // the old plan is now stale: UI shows blockers and disables the confirm button
    await page.click('[data-testid="goto-preview"]');
    await expect(page.locator('[data-testid="plan-summary"]')).toBeVisible();
    await expect(page.locator('[data-testid="plan-blockers"]')).toContainText("计划已过期");
    await expect(page.locator('[data-testid="confirm-organize"]')).toBeDisabled();
    await expect(page.locator('[data-testid="confirm-disabled-reason"]')).toBeVisible();
    await shot(page, "22-plan-stale-blocked");

    // old confirmation is rejected server-side (stale digest/revision) and nothing is written
    const oldConfirm = await api.post(`/api/v1/plans/${plan1Id}/confirm-and-organize`, {
      revision: plan1.revision,
      digest: plan1.digest,
      confirmation: true,
    });
    expect(oldConfirm.status).toBe(409);
    expect(["APPROVAL_STALE", "REVISION_CONFLICT"]).toContain(oldConfirm.body.code);
    expect(fs.existsSync(targetRoot)).toBe(false);
    expect(snapshotTree(ds.src)).toEqual(srcBefore);
    const oldView = (await api.get(`/api/v1/plans/${plan1Id}`)).body;
    expect(oldView.stale).toBe(true);
    expect(oldView.can_confirm).toBe(false);
    expect(oldView.blockers).toContain("PLAN_STALE");

    // rebuild a fresh plan from the UI: reflects the new name and is confirmable
    await page.click('[data-testid="rebuild-plan"]');
    await expect(page.locator('[data-testid="plan-blockers"]')).toHaveCount(0);
    await expect(page.locator('[data-testid="confirm-organize"]')).toBeEnabled();
    await expect(page.locator('[data-testid="plan-table"]')).toContainText("重命名_营业执照.txt");
    const detail2 = (await api.get(`/api/v1/tasks/${taskId}`)).body;
    expect(detail2.plan.plan_id).not.toBe(plan1Id);
    expect(fs.existsSync(targetRoot)).toBe(false);
    await shot(page, "23-plan-v2-rebuilt");

    // confirm the new plan via the fixed button -> executes and includes the renamed file
    await page.click('[data-testid="confirm-organize"]');
    await expect(page.locator('[data-testid="execution-summary"]')).toBeVisible();
    await expect(page.locator('[data-testid="execution-state"]')).toContainText("已完成", { timeout: 60_000 });
    await expect(page.locator('[data-testid="source-integrity"]')).toContainText("原件未变化");
    await expect(page.locator('[data-testid="output-integrity"]')).toContainText("全部副本 SHA-256 一致");
    await shot(page, "24-plan-v2-executed");

    expect(snapshotTree(ds.src)).toEqual(srcBefore);
    const targetSnap = snapshotTree(targetRoot);
    expect(Object.values(targetSnap)).toContain(srcBefore["资质/营业执照.txt"]);
    expect(Object.keys(targetSnap).some((k) => k.endsWith("重命名_营业执照.txt"))).toBe(true);
    expect(Object.keys(targetSnap).length).toBe(6);
  } finally {
    await stopServer(srv);
    fs.rmSync(ds.base, { recursive: true, force: true });
  }
});
