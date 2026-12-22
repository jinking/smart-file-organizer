import { useCallback, useEffect, useState } from "react";
import { errorText, fmtTime, get, post } from "../api";
import type { Job, Meta, TaskDetail, TaskListItem } from "../types";
import type { Route } from "../App";

const STATE_LABEL: Record<string, string> = {
  NEW: "新建",
  ANALYZING: "分析中",
  PAUSED: "已暂停",
  REVIEW_READY: "分析完成",
  CANCELLED: "已取消",
  PLAN_READY: "计划就绪",
  EXECUTING: "整理中",
  COMPLETED: "已完成",
  PARTIAL: "部分完成",
  FAILED: "失败",
  STALE: "源已变化",
};

const BLOCKED_LABEL: Record<string, string> = {
  REMOTE_CONSENT_REQUIRED: "尚未同意远程模型处理数据（语义画像阶段暂停）",
  LLM_API_KEY_MISSING: "未配置模型 API Key（语义画像阶段暂停）",
  CANCELLED_BY_USER: "分析已被用户取消（可继续恢复）",
  PENDING_FILES: "仍有文件待处理（可继续恢复）",
};

export default function TaskPage({
  meta,
  taskId,
  navigate,
}: {
  meta: Meta | null;
  taskId: string | null;
  navigate: (r: Route) => void;
}) {
  const [tasks, setTasks] = useState<TaskListItem[]>([]);
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [sourceRoot, setSourceRoot] = useState("");
  const [goal, setGoal] = useState("");
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);

  const loadTasks = useCallback(async () => {
    try {
      const r = await get<{ tasks: TaskListItem[] }>("/api/v1/tasks");
      setTasks(r.tasks);
    } catch (e) {
      setError(errorText(e));
    }
  }, []);

  const loadDetail = useCallback(async (id: string) => {
    try {
      const d = await get<TaskDetail>(`/api/v1/tasks/${id}`);
      setDetail(d);
      // reflect the consent stored on the task so the checkbox never silently resets
      setConsent(Boolean(d.consent_remote));
    } catch (e) {
      setError(errorText(e));
    }
  }, []);

  useEffect(() => {
    void loadTasks();
  }, [loadTasks]);

  useEffect(() => {
    setDetail(null);
    setError(null);
    setNotice(null);
    setJob(null);
    if (taskId) {
      void loadDetail(taskId);
    }
  }, [taskId, loadDetail]);

  // Poll while a background job is active or analysis is running.
  const active = Boolean(detail && (detail.active_job || detail.state === "ANALYZING"));
  useEffect(() => {
    if (!taskId || !active) return;
    const t = window.setInterval(() => {
      void loadDetail(taskId);
      void loadTasks();
    }, 700);
    return () => window.clearInterval(t);
  }, [taskId, active, loadDetail, loadTasks]);

  // Poll the current job state for error details.
  const jobId = detail?.active_job?.job_id ?? job?.job_id ?? null;
  useEffect(() => {
    if (!jobId) return;
    let stop = false;
    const tick = async () => {
      try {
        const j = await get<Job>(`/api/v1/jobs/${jobId}`);
        if (!stop) setJob(j);
      } catch {
        /* job may be gone after restart */
      }
    };
    void tick();
    const t = window.setInterval(tick, 700);
    return () => {
      stop = true;
      window.clearInterval(t);
    };
  }, [jobId]);

  async function createTask() {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const r = await post<{ task_id: string; revision: number }>("/api/v1/tasks", {
        source_root: sourceRoot.trim(),
        goal: goal.trim(),
        consent_remote: consent,
      });
      setNotice(`任务已创建：${r.task_id.slice(0, 8)}…（尚未分析，源目录未被修改）`);
      void loadTasks();
      navigate({ page: "task", taskId: r.task_id });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function startAnalysis(resume: boolean) {
    if (!detail) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const path = resume ? `/api/v1/tasks/${detail.task_id}/resume-analysis` : `/api/v1/tasks/${detail.task_id}/analyze`;
      const r = await post<{ job_id: string }>(path, {
        revision: detail.revision,
        consent_remote: consent || detail.consent_remote,
      });
      setNotice(resume ? "已请求继续分析（从检查点恢复）" : "分析已启动（仅读取源目录）");
      const j = await get<Job>(`/api/v1/jobs/${r.job_id}`);
      setJob(j);
      void loadDetail(detail.task_id);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function cancelJob() {
    if (!detail?.active_job) return;
    try {
      await post(`/api/v1/jobs/${detail.active_job.job_id}/cancel`);
      setNotice("已请求停止；当前文件处理完成后暂停，不删除任何文件");
    } catch (e) {
      setError(errorText(e));
    }
  }

  const c = detail?.counts;
  const total = c?.files_total ?? 0;
  const profiled = c?.by_status?.["PROFILED"] ?? 0;
  const errored = c?.by_status?.["ERROR"] ?? 0;
  const skipped = (c?.by_status?.["SKIPPED"] ?? 0) + (c?.by_status?.["EXCLUDED"] ?? 0);
  const done = profiled + errored + skipped;
  const pct = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0;

  return (
    <div className="page">
      <section className="card">
        <div className="card-head">
          <h2>新建整理任务</h2>
          <span className="hint">选择一个本地文件夹作为源目录；分析阶段只读原件，不会创建目标目录。</span>
        </div>
        <div className="form-grid">
          <label htmlFor="source-root">源文件夹（绝对路径）</label>
          <input
            id="source-root"
            data-testid="source-root"
            type="text"
            placeholder="例如 /Users/you/Documents/待整理资料"
            value={sourceRoot}
            onChange={(e) => setSourceRoot(e.target.value)}
            spellCheck={false}
          />
          <label htmlFor="goal">业务目的 / 整理目标（可选）</label>
          <input
            id="goal"
            data-testid="goal"
            type="text"
            placeholder="例如：整理医疗设备采购资料，按文档类型归档"
            value={goal}
            onChange={(e) => setGoal(e.target.value)}
          />
        </div>
        {meta && (
          <div className="scope-box">
            <div className="scope-title">远程模型与数据范围</div>
            <div className="scope-grid">
              <div>
                <b>提供商 / 模型：</b>
                {meta.provider.provider} · {meta.provider.model}
                {!meta.provider.api_key_configured && <span className="badge warn">未配置 API Key</span>}
              </div>
              <div>
                <b>远程 LLM 发送内容：</b>
                {meta.data_scope.remote_llm.join("、")}
              </div>
              <div>
                <b>远程 OCR 发送内容：</b>
                {meta.data_scope.remote_ocr.join("、")}
              </div>
              <div>
                <b>远程 Embedding：</b>
                {meta.data_scope.embedding_enabled ? "已启用" : "未启用"}
              </div>
            </div>
            <label className="checkbox-line">
              <input
                type="checkbox"
                data-testid="consent-checkbox"
                checked={consent}
                onChange={(e) => setConsent(e.target.checked)}
              />
              我已知悉上述数据范围，同意将抽样文本与必要元数据发送给远程模型进行语义画像与分类（不发送密钥，不修改原件）
            </label>
          </div>
        )}
        <div className="row gap">
          <button className="primary" data-testid="create-task" disabled={busy || !sourceRoot.trim()} onClick={() => void createTask()}>
            创建任务
          </button>
          {taskId && (
            <button className="ghost" onClick={() => navigate({ page: "home" })}>
              返回任务列表
            </button>
          )}
        </div>
        {error && (
          <div className="banner error" role="alert" data-testid="task-error">
            {error}
          </div>
        )}
        {notice && <div className="banner info">{notice}</div>}
      </section>

      {detail && (
        <section className="card" data-testid="task-progress">
          <div className="card-head">
            <h2>
              任务进度
              <span className="mono muted"> #{detail.task_id.slice(0, 8)}</span>
            </h2>
            <span className={`badge state-${detail.state}`} data-testid="task-state">
              {STATE_LABEL[detail.state] || detail.state}
            </span>
          </div>
          <div className="kv-grid">
            <div>
              <span className="k">源目录</span>
              <span className="v mono">{detail.source_root}</span>
            </div>
            <div>
              <span className="k">业务目的</span>
              <span className="v">{detail.goal || "（未填写）"}</span>
            </div>
            <div>
              <span className="k">任务版本 revision</span>
              <span className="v">{detail.revision}</span>
            </div>
            <div>
              <span className="k">远程数据同意</span>
              <span className="v">{detail.consent_remote ? "已同意" : "未同意"}</span>
            </div>
            <div>
              <span className="k">创建时间</span>
              <span className="v">{fmtTime(detail.created_at)}</span>
            </div>
            <div>
              <span className="k">建议目标目录</span>
              <span className="v mono">{detail.target_root_suggested}</span>
            </div>
          </div>

          <div className="progress-wrap">
            <div className="progress-bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
              <div className="progress-fill" style={{ width: `${pct}%` }} />
            </div>
            <div className="progress-text" data-testid="progress-text">
              已发现 {total} 个对象 · 已画像 {profiled} · 失败 {errored} · 跳过/排除 {skipped} · 待处理{" "}
              {Math.max(0, total - done)}
            </div>
          </div>

          {detail.blocked_reason && (
            <div className="banner warn" data-testid="blocked-reason">
              暂停原因：{BLOCKED_LABEL[detail.blocked_reason] || detail.blocked_reason}
            </div>
          )}
          {job && job.state === "FAILED" && job.error && (
            <div className="banner error">
              后台任务失败：{job.error.code}：{job.error.message}
            </div>
          )}

          <div className="row gap">
            {(detail.state === "NEW" || detail.state === "REVIEW_READY") && (
              <button className="primary" data-testid="start-analyze" disabled={busy || Boolean(detail.active_job)} onClick={() => void startAnalysis(false)}>
                开始分析
              </button>
            )}
            {detail.state === "PAUSED" && (
              <button className="primary" data-testid="resume-analyze" disabled={busy || Boolean(detail.active_job)} onClick={() => void startAnalysis(true)}>
                继续分析（从检查点恢复）
              </button>
            )}
            {detail.active_job && (
              <button className="danger" data-testid="cancel-job" onClick={() => void cancelJob()}>
                停止分析
              </button>
            )}
            {detail.state === "REVIEW_READY" && (
              <button className="primary" data-testid="goto-review" onClick={() => navigate({ page: "review", taskId: detail.task_id })}>
                进入分类审核 →
              </button>
            )}
            {detail.plan && (
              <button className="ghost" data-testid="goto-preview" onClick={() => navigate({ page: "preview", taskId: detail.task_id })}>
                查看整理预览
              </button>
            )}
            {detail.execution && (
              <button className="ghost" data-testid="goto-execution" onClick={() => navigate({ page: "execution", taskId: detail.task_id })}>
                查看执行与报告
              </button>
            )}
          </div>
        </section>
      )}

      <section className="card">
        <div className="card-head">
          <h2>已有任务</h2>
          <span className="hint">共 {tasks.length} 个任务；点击可恢复查看进度。</span>
        </div>
        {tasks.length === 0 ? (
          <div className="empty">暂无任务。在上方输入源文件夹路径创建第一个任务。</div>
        ) : (
          <table className="table">
            <thead>
              <tr>
                <th>源目录</th>
                <th>业务目的</th>
                <th>状态</th>
                <th>更新时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {tasks.map((t) => (
                <tr key={t.task_id} className={taskId === t.task_id ? "selected" : ""}>
                  <td className="mono">{t.source_root}</td>
                  <td>{t.goal || "—"}</td>
                  <td>
                    <span className={`badge state-${t.state}`}>{STATE_LABEL[t.state] || t.state}</span>
                  </td>
                  <td>{fmtTime(t.updated_at)}</td>
                  <td className="row gap-sm">
                    <button className="link" onClick={() => navigate({ page: "task", taskId: t.task_id })}>
                      打开
                    </button>
                    <button className="link" onClick={() => navigate({ page: "review", taskId: t.task_id })}>
                      审核
                    </button>
                    <button className="link" onClick={() => navigate({ page: "execution", taskId: t.task_id })}>
                      执行
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
