import { useCallback, useEffect, useState } from "react";
import { downloadWithAuth, errorText, formatBytes, fmtTime, get, post, shortSha } from "../api";
import type { ExecutionReport, TaskDetail } from "../types";
import type { Route } from "../App";

const STATE_LABEL: Record<string, string> = {
  QUEUED: "排队中",
  EXECUTING: "整理中",
  COMPLETED: "已完成",
  PARTIAL: "部分完成",
  FAILED: "失败",
  CANCELLED: "已取消",
};

const ITEM_LABEL: Record<string, string> = {
  PENDING: "待执行",
  COPYING: "复制中",
  TEMP_WRITTEN: "临时副本已写入",
  PUBLISHED: "已发布",
  VERIFIED: "已校验",
  FAILED: "失败",
  NOT_RUN: "未执行",
  CANCELLED: "已取消",
  RECOVERY_REQUIRED: "需人工处理",
  CLEANED: "已清理（用户确认）",
  SKIPPED: "跳过",
};

const OUTCOME_LABEL: Record<string, string> = {
  ALL_COPY: "全部复制完成",
  NO_OPERATION: "无操作（没有 COPY 项）",
  PARTIAL: "部分完成",
  FAILED: "失败",
  CANCELLED: "已取消",
};

export default function ExecutionPage({ taskId, navigate }: { taskId: string; navigate: (r: Route) => void }) {
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [rep, setRep] = useState<ExecutionReport | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const d = await get<TaskDetail>(`/api/v1/tasks/${taskId}`);
      setDetail(d);
      if (d.execution?.execution_id) {
        const r = await get<ExecutionReport>(`/api/v1/executions/${d.execution.execution_id}`);
        setRep(r);
      } else {
        setRep(null);
      }
    } catch (e) {
      setError(errorText(e));
    }
  }, [taskId]);

  useEffect(() => {
    setRep(null);
    setError(null);
    setNotice(null);
    void load();
  }, [load]);

  const running = Boolean(rep && (rep.state === "QUEUED" || rep.state === "EXECUTING" || rep.running));
  useEffect(() => {
    if (!running || !rep) return;
    const t = window.setInterval(async () => {
      try {
        const r = await get<ExecutionReport>(`/api/v1/executions/${rep.execution_id}`);
        setRep(r);
      } catch {
        /* transient */
      }
    }, 400);
    return () => window.clearInterval(t);
  }, [running, rep]);

  async function act(fn: () => Promise<unknown>, okMessage: string) {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await fn();
      setNotice(okMessage);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
      await load();
    }
  }

  async function reconcile() {
    if (!rep) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await post<{ reconciled: boolean; report: ExecutionReport }>(`/api/v1/executions/${rep.execution_id}/reconcile`);
      setRep(r.report);
      setNotice(
        r.reconciled
          ? "对账完成：仅认领已发布且摘要一致的副本，清理本次未发布的临时文件；未复制任何文件。"
          : "该执行已是终态，无需对账。",
      );
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function remainingPlan() {
    if (!rep) return;
    setBusy(true);
    setError(null);
    try {
      await post(`/api/v1/executions/${rep.execution_id}/remaining-plan`, {});
      navigate({ page: "preview", taskId });
    } catch (e) {
      setError(errorText(e));
      setBusy(false);
    }
  }

  async function cleanup() {
    if (!rep) return;
    const ok = window.confirm("确定要清理本次执行已发布且未被修改的副本吗？\n只删除本次执行生成、摘要仍一致的文件；原件不受任何影响。");
    if (!ok) return;
    await act(
      () => post(`/api/v1/executions/${rep.execution_id}/cleanup`, { confirmation: true }),
      "已清理本次执行生成且未被修改的副本（原件保持不变）",
    );
  }

  async function download(format: "json" | "csv") {
    if (!rep) return;
    try {
      await downloadWithAuth(
        `/api/v1/executions/${rep.execution_id}/report?format=${format}`,
        `execution_${rep.execution_id.slice(0, 8)}_report.${format}`,
      );
    } catch (e) {
      setError(errorText(e));
    }
  }

  const remainingCopy = rep
    ? rep.items.filter((it) => it.operation === "COPY" && !["VERIFIED", "CLEANED"].includes(it.state)).length
    : 0;
  const progressPct = rep && rep.counts.copy_planned > 0
    ? Math.min(100, Math.round(((rep.counts.verified + rep.counts.cleaned) / rep.counts.copy_planned) * 100))
    : 0;

  return (
    <div className="page">
      {error && (
        <div className="banner error" role="alert" data-testid="execution-error">
          {error}
        </div>
      )}
      {notice && <div className="banner info">{notice}</div>}

      {!rep && detail && (
        <section className="card" data-testid="execution-empty">
          <div className="card-head">
            <h2>执行与报告</h2>
          </div>
          <p className="hint">该任务尚无执行记录。整理只能在「整理预览」页由你点击「确认并开始整理」后触发。</p>
          <div className="row gap">
            <button className="primary" onClick={() => navigate({ page: "preview", taskId })}>
              前往整理预览
            </button>
            <button className="ghost" onClick={() => navigate({ page: "review", taskId })}>
              返回分类审核
            </button>
          </div>
        </section>
      )}

      {rep && (
        <>
          <section className="card" data-testid="execution-summary">
            <div className="card-head">
              <h2>
                整理进度与结果
                <span className="mono muted"> #{rep.execution_id.slice(0, 8)}</span>
              </h2>
              <div className="row gap-sm wrap">
                <span className={`badge state-${rep.state}`} data-testid="execution-state">
                  {STATE_LABEL[rep.state] || rep.state}
                </span>
                {rep.outcome && <span className="badge" data-testid="execution-outcome">{OUTCOME_LABEL[rep.outcome] || rep.outcome}</span>}
                {rep.recovery_required && <span className="badge warn">需人工处理</span>}
                {rep.counts.closed && <span className="badge ok">计数闭合</span>}
              </div>
            </div>

            <div className="progress-wrap">
              <div className="progress-bar" role="progressbar" aria-valuenow={progressPct} aria-valuemin={0} aria-valuemax={100}>
                <div className="progress-fill" style={{ width: `${progressPct}%` }} />
              </div>
              <div className="progress-text" data-testid="execution-progress">
                已校验 {rep.counts.verified} / 计划复制 {rep.counts.copy_planned} · 失败 {rep.counts.failed} · 未执行{" "}
                {rep.counts.not_run} · 需人工处理 {rep.counts.recovery_required} · 已清理 {rep.counts.cleaned}
              </div>
            </div>

            {rep.error && (
              <div className="banner warn" data-testid="execution-error-text">
                执行记录错误：{rep.error}
              </div>
            )}

            {rep.can_reconcile && (
              <div className="banner warn" data-testid="reconcile-panel">
                <b>检测到执行被中断（服务重启或进程退出）。系统不会自动继续复制。</b>
                <div>
                  请先对账：只核对日志与目标文件，认领已发布且摘要一致的副本，清理本次未发布的临时文件；不复制、不覆盖、不删除未知文件。
                </div>
                <div className="row gap">
                  <button className="primary" data-testid="reconcile" disabled={busy} onClick={() => void reconcile()}>
                    对账（不自动续跑）
                  </button>
                </div>
              </div>
            )}

            {!running && rep.state !== "COMPLETED" && rep.state !== "QUEUED" && (
              <div className="banner info" data-testid="recovery-panel">
                {rep.state === "PARTIAL" || rep.state === "FAILED" || rep.state === "CANCELLED" ? (
                  <div>
                    <b>未全部完成。</b> 已成功的副本不会被删除；剩余项需生成「剩余计划」并重新由你确认后才会复制（新目标目录，不复用旧目录）。
                    {remainingCopy === 0 && " 当前没有剩余可复制项。"}
                  </div>
                ) : null}
                <div className="row gap wrap">
                  {rep.can_remaining_plan && remainingCopy > 0 && (
                    <button className="primary" data-testid="remaining-plan" disabled={busy} onClick={() => void remainingPlan()}>
                      生成剩余计划（{remainingCopy} 项，需重新确认）
                    </button>
                  )}
                  {rep.can_cleanup && rep.counts.verified > 0 && (
                    <button className="ghost" data-testid="cleanup" disabled={busy} onClick={() => void cleanup()}>
                      清理本次已发布副本（需确认）
                    </button>
                  )}
                </div>
              </div>
            )}

            {rep.can_cancel && (
              <div className="row gap">
                <button className="danger" data-testid="cancel-execution" disabled={busy || !rep.can_cancel} onClick={() => void act(() => post(`/api/v1/executions/${rep.execution_id}/cancel`), "已请求取消：停止后续复制，已成功副本保留")}>
                  取消执行（停止后续复制）
                </button>
              </div>
            )}

            <div className="kv-grid">
              <div>
                <span className="k">源目录（原件只读）</span>
                <span className="v mono">{rep.source_root}</span>
              </div>
              <div>
                <span className="k">目标目录</span>
                <span className="v mono" data-testid="execution-target">
                  {rep.target_root}
                </span>
              </div>
              <div>
                <span className="k">计划摘要</span>
                <span className="v mono" title={rep.plan_digest}>
                  {shortSha(rep.plan_digest)}
                </span>
              </div>
              <div>
                <span className="k">计划版本 / 分类 / 命名</span>
                <span className="v">
                  rev {rep.plan_revision} · taxonomy v{rep.taxonomy_version} · naming v{rep.naming_version}
                </span>
              </div>
              <div>
                <span className="k">确认记录</span>
                <span className="v" data-testid="execution-approval">
                  {rep.approval
                    ? `${rep.approval.channel} · ${rep.approval.actor} · ${fmtTime(rep.approval.confirmed_at)}`
                    : "—"}
                </span>
              </div>
              <div>
                <span className="k">开始 / 结束</span>
                <span className="v">
                  {fmtTime(rep.started_at)} → {fmtTime(rep.finished_at)}
                  {rep.duration_s != null ? `（${rep.duration_s.toFixed(2)}s）` : ""}
                </span>
              </div>
              <div>
                <span className="k">计划字节 / 已写入</span>
                <span className="v">
                  {formatBytes(rep.bytes_planned)} / {formatBytes(rep.bytes_written)}
                </span>
              </div>
              <div>
                <span className="k">文件总数 / COPY / SKIP</span>
                <span className="v">
                  {rep.counts.files_total} / {rep.counts.copy_planned} / {rep.counts.skip_total}
                </span>
              </div>
              <div>
                <span className="k">原件完整性</span>
                <span className="v" data-testid="source-integrity">
                  {rep.source_integrity.computed === false
                    ? "执行完成后校验（进行中不重复重哈希）"
                    : rep.source_integrity.all_unchanged
                      ? `原件未变化（校验 ${rep.source_integrity.checked} 项）`
                      : `检测到变化（校验 ${rep.source_integrity.checked} 项）`}
                </span>
              </div>
              <div>
                <span className="k">副本完整性</span>
                <span className="v" data-testid="output-integrity">
                  {rep.output_integrity.computed === false
                    ? "执行完成后校验（进行中不重复重哈希）"
                    : rep.output_integrity.checked === 0
                      ? "尚未校验副本"
                      : rep.output_integrity.all_verified
                        ? `全部副本 SHA-256 一致（校验 ${rep.output_integrity.checked} 项）`
                        : `存在不一致（校验 ${rep.output_integrity.checked} 项）`}
                </span>
              </div>
            </div>
            {rep.job?.state === "FAILED" && rep.job.error && (
              <div className="banner error">执行任务异常：{rep.job.error.code}：{rep.job.error.message}</div>
            )}

            <div className="row gap wrap">
              <button className="ghost" data-testid="download-json" onClick={() => void download("json")}>
                下载 JSON 报告
              </button>
              <button className="ghost" data-testid="download-csv" onClick={() => void download("csv")}>
                下载 CSV 报告
              </button>
              <span className="spacer" />
              <button className="ghost" onClick={() => navigate({ page: "preview", taskId })}>
                查看计划
              </button>
              <button className="ghost" onClick={() => navigate({ page: "task", taskId })}>
                返回任务
              </button>
            </div>
          </section>

          <section className="card">
            <div className="card-head">
              <h2>逐项结果（{rep.items.length} 项）</h2>
            </div>
            <div className="table-scroll">
              <table className="table" data-testid="execution-items">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>操作</th>
                    <th>源路径</th>
                    <th>目标路径</th>
                    <th>状态</th>
                    <th>大小</th>
                    <th>已写入</th>
                    <th>预期 SHA-256</th>
                    <th>实际 SHA-256</th>
                    <th>错误 / 跳过原因</th>
                  </tr>
                </thead>
                <tbody>
                  {rep.items.map((it) => (
                    <tr key={it.file_id} data-testid={`exec-item-${it.seq}`} data-item-state={it.state}>
                      <td>{it.seq + 1}</td>
                      <td>
                        <span className={`badge ${it.operation === "COPY" ? "ok" : "muted"}`}>{it.operation}</span>
                      </td>
                      <td className="mono">{it.source_rel}</td>
                      <td className="mono">{it.target_rel || "—"}</td>
                      <td>
                        <span className={`badge item-${it.state}`} data-testid={`exec-item-state-${it.seq}`}>
                          {ITEM_LABEL[it.state] || it.state}
                        </span>
                      </td>
                      <td>{formatBytes(it.size)}</td>
                      <td>{formatBytes(it.bytes_written)}</td>
                      <td className="mono" title={it.expected_sha256 || ""}>
                        {shortSha(it.expected_sha256)}
                      </td>
                      <td className="mono" title={it.actual_sha256 || ""}>
                        {shortSha(it.actual_sha256)}
                      </td>
                      <td>{it.error || it.skip_reason || "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}
    </div>
  );
}
