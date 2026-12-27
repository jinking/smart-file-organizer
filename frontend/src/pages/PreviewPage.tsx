import { useCallback, useEffect, useMemo, useState, type ReactElement } from "react";
import { errorCode, errorText, formatBytes, fmtTime, get, post, shortSha } from "../api";
import type { PlanEntry, PlanView, TaskDetail } from "../types";
import type { Route } from "../App";

const BLOCKER_LABEL: Record<string, string> = {
  PLAN_STALE: "计划已过期：任务内容在计划生成后发生变化，旧计划与旧确认已失效，请重新生成计划并重新确认",
  UNRESOLVED_REVIEW: "仍有未决的审核项或命名冲突，请返回审核处理",
  TARGET_EXISTS: "目标目录已存在（V1 不覆盖、不复用已有目录），请更换目标目录",
  REVIEW_INCOMPLETE: "审核尚未全部完成（仍有建议项未确认或待审核项未处理）",
  ALREADY_CONFIRMED: "该计划已被确认并消费，不能重复执行",
  EXECUTION_ACTIVE: "任务已有执行正在进行中",
};

const OUTCOME_LABEL: Record<string, string> = {
  ALL_COPY: "全部复制",
  PARTIAL: "部分可执行",
  BLOCKED: "被阻塞",
  NO_OPERATION: "无操作",
};

// V1.1 six preview dimensions from backend/api/service.py::get_plan -> filter_counts
const DIMENSION_FILTERS = [
  { key: "category_changed", label: "分类变更" },
  { key: "renamed", label: "文件重命名" },
  { key: "kept_original", label: "保留原名" },
  { key: "conflict", label: "文件冲突" },
  { key: "skipped", label: "跳过项目" },
  { key: "insufficient_evidence", label: "证据不足" },
] as const;

const NAME_STATUS_LABEL: Record<string, string> = {
  renamed: "建议重命名",
  kept_original: "保留原名",
  manual: "手动命名",
  user_override: "人工覆盖",
  conflict: "命名冲突",
};

const EVIDENCE_LABEL: Record<string, string> = {
  sufficient: "证据充分",
  insufficient: "证据不足",
  metadata_only: "仅元数据",
  missing: "无画像",
};

function matchDimension(e: PlanEntry, dim: string): boolean {
  switch (dim) {
    case "category_changed":
      return Boolean(e.category_changed);
    case "renamed":
      return Boolean(e.renamed);
    case "kept_original":
      return Boolean(e.kept_original);
    case "conflict":
      return Boolean(e.conflict);
    case "skipped":
      return e.operation === "SKIP";
    case "insufficient_evidence":
      return Boolean(e.insufficient_evidence);
    default:
      return true;
  }
}

export default function PreviewPage({ taskId, navigate }: { taskId: string; navigate: (r: Route) => void }) {
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [view, setView] = useState<PlanView | null>(null);
  const [targetRoot, setTargetRoot] = useState("");
  const [q, setQ] = useState("");
  const [opFilter, setOpFilter] = useState("all");
  const [dimensionFilter, setDimensionFilter] = useState("all");
  const [viewMode, setViewMode] = useState<"table" | "tree">("table");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadDetail = useCallback(async (): Promise<TaskDetail | null> => {
    try {
      const d = await get<TaskDetail>(`/api/v1/tasks/${taskId}`);
      setDetail(d);
      return d;
    } catch (e) {
      setError(errorText(e));
      return null;
    }
  }, [taskId]);

  const loadPlan = useCallback(async (planId: string) => {
    try {
      const v = await get<PlanView>(`/api/v1/plans/${planId}`);
      setView(v);
      setTargetRoot(v.target_root);
    } catch (e) {
      setError(errorText(e));
    }
  }, []);

  const reloadAll = useCallback(async () => {
    const d = await loadDetail();
    if (d?.plan?.plan_id) await loadPlan(d.plan.plan_id);
    else setView(null);
  }, [loadDetail, loadPlan]);

  useEffect(() => {
    setView(null);
    setError(null);
    setNotice(null);
    setTargetRoot("");
    setDimensionFilter("all");
    void (async () => {
      const d = await loadDetail();
      if (d) {
        if (d.plan?.plan_id) await loadPlan(d.plan.plan_id);
        else setTargetRoot(d.target_root_suggested);
      }
    })();
  }, [taskId, loadDetail, loadPlan]);

  async function buildPlan() {
    if (!detail) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const out = await post<{ plan: { plan_id: string } }>(`/api/v1/tasks/${taskId}/plans`, {
        revision: detail.revision,
        target_root: targetRoot.trim() || null,
      });
      const v = await get<PlanView>(`/api/v1/plans/${out.plan.plan_id}`);
      setView(v);
      setTargetRoot(v.target_root);
      setNotice("整理计划已生成并冻结（只读预检，尚未创建目标目录，也未复制任何文件）");
      await loadDetail();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
    }
  }

  async function confirmOrganize() {
    if (!view) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      await post(`/api/v1/plans/${view.plan_id}/confirm-and-organize`, {
        revision: view.revision,
        digest: view.digest,
        confirmation: true,
      });
      navigate({ page: "execution", taskId });
    } catch (e) {
      const code = errorCode(e);
      if (code === "APPROVAL_CONSUMED") {
        setError("该计划已被确认并消费（单次确认，不能重复执行）。请查看执行记录。");
      } else if (code === "APPROVAL_STALE" || code === "REVISION_CONFLICT" || code === "TARGET_EXISTS") {
        setError(`确认被拒绝：${errorText(e)}。已刷新计划状态，请重新生成计划。`);
      } else {
        setError(errorText(e));
      }
      await reloadAll();
    } finally {
      setBusy(false);
    }
  }

  const entries = view?.entries ?? [];
  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return entries.filter((e) => {
      if (opFilter !== "all" && e.operation !== opFilter) return false;
      if (!matchDimension(e, dimensionFilter)) return false;
      if (needle) {
        const hay = `${e.source_rel} ${e.target_rel || ""} ${e.original_name || ""} ${e.suggested_name || ""} ${e.name_reason || ""} ${e.skip_reason || ""} ${e.category_name || ""}`.toLowerCase();
        if (!hay.includes(needle)) return false;
      }
      return true;
    });
  }, [entries, q, opFilter, dimensionFilter]);

  // FR-08 目录树：按目标相对路径（COPY 项）或源相对路径（SKIP 项）分组，
  // 每个节点带文件数、预估复制空间、异常与跳过数，叶子显示 原名 → 目标名。
  const tree = useMemo(() => {
    interface TreeNode {
      name: string;
      path: string;
      dirs: Map<string, TreeNode>;
      files: PlanEntry[];
    }
    const root: TreeNode = { name: "(目标目录)", path: "", dirs: new Map(), files: [] };
    const dirKey = (rel: string) => {
      const parts = rel.split("/");
      parts.pop();
      return parts.join("/");
    };
    for (const e of filtered) {
      const rel = e.operation === "COPY" ? e.target_rel || "" : e.source_rel || "";
      const dir = dirKey(rel);
      const parts = dir ? dir.split("/") : [];
      let node = root;
      let acc = "";
      for (const part of parts) {
        acc = acc ? `${acc}/${part}` : part;
        let child = node.dirs.get(part);
        if (!child) {
          child = { name: part, path: acc, dirs: new Map(), files: [] };
          node.dirs.set(part, child);
        }
        node = child;
      }
      node.files.push(e);
    }
    const stats = (node: TreeNode): { files: number; bytes: number; skipped: number; conflicts: number } => {
      let files = node.files.length;
      let bytes = node.files.filter((e) => e.operation === "COPY").reduce((a, e) => a + (e.size || 0), 0);
      let skipped = node.files.filter((e) => e.operation === "SKIP").length;
      let conflicts = node.files.filter((e) => Boolean(e.conflict) || Boolean(e.insufficient_evidence)).length;
      for (const child of node.dirs.values()) {
        const cs = stats(child);
        files += cs.files;
        bytes += cs.bytes;
        skipped += cs.skipped;
        conflicts += cs.conflicts;
      }
      return { files, bytes, skipped, conflicts };
    };
    return { root, stats };
  }, [filtered]);

  return (
    <div className="page">
      {error && (
        <div className="banner error" role="alert" data-testid="preview-error">
          {error}
        </div>
      )}
      {notice && <div className="banner info">{notice}</div>}

      {detail && (
        <section className="card">
          <div className="card-head">
            <h2>
              整理预览与最终确认
              <span className="mono muted"> #{detail.task_id.slice(0, 8)}</span>
            </h2>
            <div className="row gap-sm wrap">
              <span className="badge">任务版本 rev {detail.revision}</span>
              {detail.review_complete ? <span className="badge ok">审核完成</span> : <span className="badge warn">审核未完成</span>}
            </div>
          </div>
          <div className="hint">
            源目录：<span className="mono">{detail.source_root}</span> · 目标目录将在确认后由执行器排他创建；本页不会写入源目录或目标目录。
          </div>
          {!view && (
            <div className="plan-create" data-testid="plan-create">
              <div className="form-grid">
                <label htmlFor="target-root">目标目录（默认系统推荐：源目录同级新目录；必须不存在）</label>
                <input
                  id="target-root"
                  data-testid="target-root-input"
                  type="text"
                  className="mono"
                  value={targetRoot || detail.target_root_suggested}
                  onChange={(e) => setTargetRoot(e.target.value)}
                  spellCheck={false}
                />
              </div>
              <div className="row gap">
                <button className="primary" data-testid="build-plan" disabled={busy} onClick={() => void buildPlan()}>
                  生成整理计划（只读预检）
                </button>
                <button className="ghost" onClick={() => navigate({ page: "review", taskId })}>
                  ← 返回审核
                </button>
              </div>
            </div>
          )}
        </section>
      )}

      {view && (
        <>
          <section className="card" data-testid="plan-summary">
            <div className="card-head">
              <h2>
                冻结计划 <span className="mono muted">{view.plan_id.slice(0, 8)}…</span>
              </h2>
              <span className={`badge ${view.validation_status === "DRAFT" ? "ok" : "warn"}`} data-testid="plan-validation">
                {view.validation_status === "DRAFT" ? "预检通过（待确认）" : view.validation_status}
              </span>
            </div>
            {view.blockers.length > 0 && (
              <div className="banner warn" data-testid="plan-blockers">
                <b>无法确认：</b>
                <ul>
                  {view.blockers.map((b) => (
                    <li key={b}>{BLOCKER_LABEL[b] || b}</li>
                  ))}
                </ul>
              </div>
            )}
            <div className="kv-grid">
              <div>
                <span className="k">计划版本 / 任务版本</span>
                <span className="v">
                  plan rev {view.revision} · task rev {view.task_revision_now ?? detail?.revision}
                </span>
              </div>
              <div>
                <span className="k">计划摘要 SHA-256</span>
                <span className="v mono" title={view.digest} data-testid="plan-digest">
                  {shortSha(view.digest)}
                </span>
              </div>
              <div>
                <span className="k">分类版本 / 命名版本</span>
                <span className="v">
                  taxonomy v{view.taxonomy_version} · naming v{view.naming_version}
                </span>
              </div>
              <div>
                <span className="k">操作结论</span>
                <span className="v">
                  {OUTCOME_LABEL[view.outcome] || view.outcome}
                  {view.no_operation && "（无 COPY 项：确认后不会创建空目录）"}
                </span>
              </div>
              <div>
                <span className="k">源目录</span>
                <span className="v mono">{view.source_root}</span>
              </div>
              <div>
                <span className="k">目标目录</span>
                <span className="v mono" data-testid="plan-target">
                  {view.target_root}
                </span>
              </div>
              <div>
                <span className="k">文件总数</span>
                <span className="v" data-testid="plan-files-total">
                  {view.files_total}
                </span>
              </div>
              <div>
                <span className="k">复制 / 跳过</span>
                <span className="v" data-testid="plan-copy-skip">
                  COPY {view.copy_count} · SKIP {view.skip_count}
                </span>
              </div>
              <div>
                <span className="k">预计复制空间</span>
                <span className="v" data-testid="plan-bytes">
                  {formatBytes(view.bytes_to_copy)}
                </span>
              </div>
              <div>
                <span className="k">生成时间</span>
                <span className="v">{fmtTime(view.created_at)}</span>
              </div>
              {view.previous_execution_id && (
                <div>
                  <span className="k">剩余计划来源</span>
                  <span className="v mono">execution {view.previous_execution_id.slice(0, 8)}…（未决项 {view.unresolved_previous_items ?? 0}）</span>
                </div>
              )}
              <div>
                <span className="k">目标目录已存在</span>
                <span className="v">{view.target_exists ? "是（将拒绝执行）" : "否"}</span>
              </div>
              <div>
                <span className="k">是否最新计划</span>
                <span className="v">{view.stale ? "否（已过期）" : "是"}</span>
              </div>
              {view.approval && (
                <div>
                  <span className="k">确认记录</span>
                  <span className="v">
                    已确认于 {fmtTime(view.approval.confirmed_at)}
                    {view.execution_id ? ` · execution ${view.execution_id.slice(0, 8)}…` : ""}
                  </span>
                </div>
              )}
            </div>
            {view.skip_by_reason && Object.keys(view.skip_by_reason).length > 0 && (
              <div className="hint">
                跳过原因统计：
                {Object.entries(view.skip_by_reason)
                  .map(([k, v]) => `${k} × ${v}`)
                  .join(" · ")}
              </div>
            )}
          </section>

          <section className="card">
            <div className="filter-chips" data-testid="plan-filter-summary">
              <span className="filter-chips-label">V1.1 校验维度：</span>
              {DIMENSION_FILTERS.map((f) => (
                <button
                  key={f.key}
                  type="button"
                  className={`filter-chip ${dimensionFilter === f.key ? "active" : ""}`}
                  data-testid={`plan-filter-chip-${f.key}`}
                  onClick={() => setDimensionFilter(dimensionFilter === f.key ? "all" : f.key)}
                >
                  {f.label} <b>{view.filter_counts?.[f.key] ?? 0}</b>
                </button>
              ))}
            </div>
            <div className="card-head">
              <h2>全量文件映射（显示 {filtered.length} / 共 {entries.length} 项）</h2>
              <div className="row gap-sm wrap">
                <select
                  data-testid="plan-dimension-filter"
                  value={dimensionFilter}
                  onChange={(e) => setDimensionFilter(e.target.value)}
                  aria-label="维度筛选"
                >
                  <option value="all">全部维度</option>
                  {DIMENSION_FILTERS.map((f) => (
                    <option key={f.key} value={f.key}>
                      {f.label} ({view.filter_counts?.[f.key] ?? 0})
                    </option>
                  ))}
                </select>
                <select data-testid="plan-op-filter" value={opFilter} onChange={(e) => setOpFilter(e.target.value)} aria-label="操作筛选">
                  <option value="all">全部操作</option>
                  <option value="COPY">仅 COPY</option>
                  <option value="SKIP">仅 SKIP</option>
                </select>
                <div className="segmented" role="tablist" aria-label="视图切换">
                  <button
                    type="button"
                    className={`ghost ${viewMode === "table" ? "active" : ""}`}
                    data-testid="plan-view-table"
                    onClick={() => setViewMode("table")}
                  >
                    表格
                  </button>
                  <button
                    type="button"
                    className={`ghost ${viewMode === "tree" ? "active" : ""}`}
                    data-testid="plan-view-tree"
                    onClick={() => setViewMode("tree")}
                  >
                    目录树
                  </button>
                </div>
                <input
                  data-testid="plan-search"
                  type="search"
                  placeholder="搜索路径 / 原文件名 / 建议名 / 理由…"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                  aria-label="搜索计划项"
                />
              </div>
            </div>
            <div className="hint">
              原始路径 → 目标路径 → 执行操作：每个文件均有明确的 COPY 或 SKIP 状态。筛选仅影响查看，不改变执行范围；执行范围始终是冻结计划中的全部条目，分析、审核与预览均不写入源目录或目标目录。
            </div>
            {viewMode === "tree" && (
              <div className="plan-tree" data-testid="plan-tree">
                {(function renderNode(node: typeof tree.root, depth: number): ReactElement {
                  const st = tree.stats(node);
                  return (
                    <div key={node.path || "root"} className="plan-tree-node">
                      <div className="plan-tree-row" style={{ paddingLeft: 8 + depth * 18 }}>
                        <span className="mono">{depth === 0 ? node.name : `${node.name}/`}</span>
                        <span className="muted small">
                          {st.files} 项 · {formatBytes(st.bytes)}
                          {st.skipped > 0 ? ` · 跳过 ${st.skipped}` : ""}
                          {st.conflicts > 0 ? ` · 异常 ${st.conflicts}` : ""}
                        </span>
                      </div>
                      {[...node.dirs.values()].map((child) => renderNode(child, depth + 1))}
                      {node.files.map((e) => (
                        <div key={e.file_id} className="plan-tree-row plan-tree-file" style={{ paddingLeft: 8 + (depth + 1) * 18 }}>
                          <span className={`badge ${e.operation === "COPY" ? "ok" : "muted"}`}>{e.operation}</span>
                          <span>
                            <span className="mono muted">{e.original_name || e.source_rel}</span>
                            <span className="compare-arrow">→</span>
                            <span className="mono">{e.suggested_name || (e.operation === "COPY" ? e.target_rel : "—")}</span>
                          </span>
                          <span className="muted small">
                            {formatBytes(e.size)}
                            {e.skip_reason ? ` · ${e.skip_reason}` : ""}
                            {e.conflict ? " · 命名冲突" : ""}
                            {e.insufficient_evidence ? " · 证据不足" : ""}
                          </span>
                        </div>
                      ))}
                    </div>
                  );
                })(tree.root, 0)}
                {filtered.length === 0 && (
                  <div className="empty" data-testid="plan-tree-empty">
                    当前筛选条件下没有条目。
                  </div>
                )}
              </div>
            )}
            {viewMode === "table" && (
            <div className="table-scroll">
              <table className="table" data-testid="plan-table">
                <thead>
                  <tr>
                    <th>#</th>
                    <th>操作</th>
                    <th>原路径</th>
                    <th>目标路径</th>
                    <th>原名 / 建议名与命名理由</th>
                    <th>大小</th>
                    <th>分类</th>
                    <th>审核状态</th>
                    <th>证据状态</th>
                    <th>跳过原因</th>
                  </tr>
                </thead>
                <tbody>
                  {filtered.map((e, i) => (
                    <tr key={e.file_id} data-testid={`plan-entry-${i}`} className={e.operation === "SKIP" ? "row-skip" : ""}>
                      <td>{i + 1}</td>
                      <td>
                        <span className={`badge ${e.operation === "COPY" ? "ok" : "muted"}`}>{e.operation}</span>
                      </td>
                      <td className="mono">{e.source_rel}</td>
                      <td className="mono" data-testid={`plan-target-rel-${i}`}>
                        {e.target_rel || "—"}
                      </td>
                      <td className="name-compare-cell" data-testid={`plan-name-compare-${i}`}>
                        <div className="name-compare">
                          <span className="mono muted" title={e.original_name || ""}>
                            {e.original_name || "—"}
                          </span>
                          <span className="compare-arrow">→</span>
                          <span className="mono" title={e.suggested_name || ""}>
                            {e.suggested_name || "—"}
                          </span>
                        </div>
                        <div className="entry-tags">
                          {e.name_status && (
                            <span
                              className={`badge ${e.conflict ? "warn" : e.name_status === "kept_original" ? "ok" : "muted"}`}
                              data-testid={`plan-name-status-${i}`}
                            >
                              {NAME_STATUS_LABEL[e.name_status] || e.name_status}
                            </span>
                          )}
                        </div>
                        {e.name_reason && (
                          <div className="small muted" data-testid={`plan-name-reason-${i}`}>
                            {e.name_reason}
                          </div>
                        )}
                      </td>
                      <td>{formatBytes(e.size)}</td>
                      <td>
                        <div>{e.category_name || e.category_id || "—"}</div>
                        {e.category_changed && (
                          <span className="badge warn" data-testid={`plan-category-changed-${i}`}>
                            分类变更{e.previous_category_name ? `：${e.previous_category_name}` : ""}
                          </span>
                        )}
                      </td>
                      <td>{e.review_state || "—"}</td>
                      <td>
                        <span
                          className={`badge ${e.insufficient_evidence ? "warn" : "ok"}`}
                          data-testid={`plan-evidence-status-${i}`}
                        >
                          {EVIDENCE_LABEL[e.evidence_status || ""] || e.evidence_status || "—"}
                        </span>
                      </td>
                      <td>{e.skip_reason || "—"}</td>
                    </tr>
                  ))}
                  {filtered.length === 0 && (
                    <tr data-testid="plan-empty">
                      <td colSpan={10} className="empty">
                        当前筛选条件下没有条目。
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
            )}
          </section>

          <section className="card confirm-card" data-testid="confirm-panel">
            <div className="confirm-warning">
              <b>本次仅创建副本，原件不移动、不删除、不覆盖。</b>
              <span>
                确认后服务端将重新校验源文件摘要、目标路径与冲突，再逐项复制并校验 SHA-256；任何安全冲突都会停止后续复制。
              </span>
            </div>
            <div className="row gap wrap">
              <button className="ghost" data-testid="back-to-review" onClick={() => navigate({ page: "review", taskId })}>
                ← 返回修改
              </button>
              <button className="ghost" data-testid="rebuild-plan" disabled={busy} onClick={() => void buildPlan()}>
                重新生成计划
              </button>
              <span className="spacer" />
              <button
                className="primary big"
                data-testid="confirm-organize"
                disabled={busy || !view.can_confirm}
                onClick={() => void confirmOrganize()}
                title={view.can_confirm ? "提交当前计划版本与摘要，开始仅复制整理" : "当前计划不可确认"}
              >
                确认并开始整理
              </button>
            </div>
            {!view.can_confirm && (
              <div className="hint" data-testid="confirm-disabled-reason">
                按钮已禁用：{view.blockers.map((b) => BLOCKER_LABEL[b] || b).join("；")}
              </div>
            )}
          </section>
        </>
      )}
    </div>
  );
}
