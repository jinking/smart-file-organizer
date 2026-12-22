// P4-E2E-03: interrupted execution must never auto-resume. The user reconciles in the UI
// (no copying), sees PARTIAL, builds a remaining plan (new target dir, must be confirmed
// again) and confirms it through the fixed button.
import { test, expect } from "@playwright/test";
import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import {
  PY,
  ROOT,
  apiClient,
  freePort,
  makeDataset,
  shot,
  snapshotTree,
  startServer,
  stopServer,
} from "./helpers";

interface SeedSummary {
  task_id: string;
  plan_id: string;
  execution_id: string;
  target_root: string;
  crashed: boolean;
  execution_state: string;
  published: { file_id: string; target_rel: string; state: string }[];
  copy_total: number;
}

function seedInterrupted(dataDir: string, src: string, origin: string): SeedSummary {
  const r = spawnSync(
    PY,
    ["-m", "tests.p4.seed_interrupted", "--data-dir", dataDir, "--source", src, "--origin", origin],
    { cwd: ROOT, encoding: "utf-8" },
  );
  if (r.status !== 0) throw new Error(`seed_interrupted failed: ${r.stderr || r.stdout}`);
  return JSON.parse(r.stdout.trim().split("\n").pop() as string) as SeedSummary;
}

test("P4-E2E-03 中断恢复不自动整理：对账→剩余计划→重新确认→补齐副本", async ({ page }) => {
  const ds = makeDataset("recovery");
  const port = await freePort();
  const base = `http://127.0.0.1:${port}`;
  const srcBefore = snapshotTree(ds.src);

  // 1. Pre-seed an interrupted execution (crashed after the first publish) before the server starts.
  const seed = seedInterrupted(ds.dataDir, ds.src, base);
  expect(seed.crashed).toBe(true);
  expect(seed.execution_state).toBe("EXECUTING");
  expect(seed.published.length).toBe(1);
  expect(seed.copy_total).toBeGreaterThanOrEqual(2);
  const target1 = seed.target_root;
  const target1AfterCrash = snapshotTree(target1);
  expect(Object.keys(target1AfterCrash).length).toBe(1);

  const srv = await startServer(ds.dataDir, port);
  try {
    // 2. Open the execution page: interrupted state is shown, reconcile offered, nothing runs.
    await page.goto(`${base}/#/task/${seed.task_id}/execution`);
    await expect(page.locator(".provider-chip")).toContainText("fake-workbench-e2e");
    await expect(page.locator('[data-testid="execution-summary"]')).toBeVisible();
    await expect(page.locator('[data-testid="execution-state"]')).toContainText("整理中");
    await expect(page.locator('[data-testid="reconcile-panel"]')).toContainText("系统不会自动继续复制");
    await expect(page.locator('[data-testid="reconcile"]')).toBeVisible();
    await shot(page, "30-interrupted-detected");

    // server-side: state EXECUTING, not running, can reconcile
    const api = await apiClient(srv.base);
    const stuck = (await api.get(`/api/v1/executions/${seed.execution_id}`)).body;
    expect(stuck.state).toBe("EXECUTING");
    expect(stuck.running).toBe(false);
    expect(stuck.can_reconcile).toBe(true);
    // remaining plan before reconcile is refused
    const early = await api.post(`/api/v1/executions/${seed.execution_id}/remaining-plan`, {});
    expect(early.status).toBe(409);
    expect(early.body.code).toBe("RECOVERY_REQUIRED");

    // wait a while: no auto-resume, target files unchanged, source unchanged
    await page.waitForTimeout(2500);
    expect(snapshotTree(target1)).toEqual(target1AfterCrash);
    expect(snapshotTree(ds.src)).toEqual(srcBefore);
    const still = (await api.get(`/api/v1/executions/${seed.execution_id}`)).body;
    expect(still.state).toBe("EXECUTING");
    expect(still.running).toBe(false);

    // 3. Reconcile in the UI (claims published output by digest, never copies)
    await page.click('[data-testid="reconcile"]');
    await expect(page.locator('[data-testid="execution-state"]')).toContainText("部分完成", { timeout: 20_000 });
    await expect(page.locator('[data-testid="reconcile-panel"]')).toHaveCount(0);
    await expect(page.locator('[data-testid="recovery-panel"]')).toBeVisible();
    await expect(page.locator('[data-testid="execution-progress"]')).toContainText("已校验 1 /");
    await expect(page.locator('[data-testid="reconcile-panel"]')).toHaveCount(0);
    await shot(page, "31-reconciled-partial");
    // reconcile never copies: target1 still holds exactly the single published file
    expect(snapshotTree(target1)).toEqual(target1AfterCrash);
    expect(snapshotTree(ds.src)).toEqual(srcBefore);

    // 4. Generate the remaining plan -> preview page with a NEW, non-existing target directory
    const remainingBtn = page.locator('[data-testid="remaining-plan"]');
    await expect(remainingBtn).toContainText(`生成剩余计划（${seed.copy_total - 1} 项，需重新确认）`);
    await remainingBtn.click();
    await expect(page.locator('[data-testid="plan-summary"]')).toBeVisible({ timeout: 20_000 });
    await expect(page.locator('[data-testid="confirm-organize"]')).toBeEnabled();
    const target2 = ((await page.locator('[data-testid="plan-target"]').textContent()) || "").trim();
    expect(target2).not.toBe(target1);
    expect(fs.existsSync(target2)).toBe(false);
    await expect(page.locator('[data-testid="plan-copy-skip"]')).toContainText(`COPY ${seed.copy_total - 1}`);
    await expect(page.locator('[data-testid="plan-table"]')).toContainText("ALREADY_VERIFIED");
    // the new plan is the task's latest plan (not stale) and carries a fresh digest
    await expect(page.locator('[data-testid="plan-summary"]')).toContainText("是否最新计划");
    await expect(page.locator('[data-testid="plan-blockers"]')).toHaveCount(0);
    // before re-confirmation nothing is written to the new target
    expect(fs.existsSync(target2)).toBe(false);
    expect(snapshotTree(ds.src)).toEqual(srcBefore);
    await shot(page, "32-remaining-plan-preview");

    // 5. Confirm again through the fixed button -> completes the remaining copies
    await page.click('[data-testid="confirm-organize"]');
    await expect(page.locator('[data-testid="execution-summary"]')).toBeVisible();
    await expect(page.locator('[data-testid="execution-state"]')).toContainText("已完成", { timeout: 60_000 });
    await expect(page.locator('[data-testid="execution-outcome"]')).toContainText("全部复制完成");
    await expect(page.locator('[data-testid="execution-target"]')).toHaveText(target2);
    await expect(page.locator('[data-testid="execution-progress"]')).toContainText(
      `已校验 ${seed.copy_total - 1} / 计划复制 ${seed.copy_total - 1}`,
    );
    await expect(page.locator('[data-testid="source-integrity"]')).toContainText("原件未变化");
    await expect(page.locator('[data-testid="output-integrity"]')).toContainText("全部副本 SHA-256 一致");
    await shot(page, "33-recovery-completed");

    // 6. Verify on disk: combined outputs across both target dirs == copy_total, all SHA match sources
    expect(snapshotTree(ds.src)).toEqual(srcBefore);
    const target1Snap = snapshotTree(target1);
    const target2Snap = snapshotTree(target2);
    expect(Object.keys(target1Snap).length).toBe(1);
    expect(Object.keys(target2Snap).length).toBe(seed.copy_total - 1);

    const rep1 = (await api.get(`/api/v1/executions/${seed.execution_id}`)).body;
    const latestExecId = rep1.execution_id;
    const detail = (await api.get(`/api/v1/tasks/${seed.task_id}`)).body;
    expect(detail.execution.execution_id).not.toBe(latestExecId);
    const rep2 = (await api.get(`/api/v1/executions/${detail.execution.execution_id}`)).body;
    expect(rep2.state).toBe("COMPLETED");
    expect(rep2.approval.channel).toBe("fixed_ui");
    const verified1 = rep1.items.filter((it: any) => it.operation === "COPY" && it.state === "VERIFIED");
    const verified2 = rep2.items.filter((it: any) => it.operation === "COPY" && it.state === "VERIFIED");
    expect(verified1.length).toBe(1);
    expect(verified2.length).toBe(seed.copy_total - 1);
    for (const it of verified1) {
      expect(target1Snap[it.target_rel]).toBe(srcBefore[it.source_rel]);
    }
    for (const it of verified2) {
      expect(target2Snap[it.target_rel]).toBe(srcBefore[it.source_rel]);
    }
    // distinct source digests copied across both dirs equal the source digests of the verified items
    const outShas = [...Object.values(target1Snap), ...Object.values(target2Snap)].sort();
    const expectedShas = [...verified1, ...verified2].map((it: any) => it.expected_sha256 as string).sort();
    expect(outShas).toEqual(expectedShas);
  } finally {
    await stopServer(srv);
    fs.rmSync(ds.base, { recursive: true, force: true });
  }
});
