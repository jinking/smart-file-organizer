import { useCallback, useEffect, useMemo, useState } from "react";
import { errorCode, errorText, get, patch, post, put, sleep } from "../api";
import type { Category, FileRow, FilesResponse, Job, Meta, NamingPolicy, TaskDetail, TaxonomyPayload } from "../types";
import type { Route } from "../App";
import TaxonomyEditor from "../components/TaxonomyEditor";
import NamingEditor from "../components/NamingEditor";
import FileDetailPanel from "../components/FileDetailPanel";

const REVIEW_LABEL: Record<string, string> = {
  PROPOSED: "建议",
  NEEDS_REVIEW: "待审核",
  USER_CONFIRMED: "用户已确认",
  SKIPPED: "跳过",
  NONE: "未归类",
};

const PAGE_SIZE = 100;

const BLOCKER_LABEL: Record<string, string> = {
  TAXONOMY_NOT_CONFIRMED: "分类体系尚未确认",
  REVIEW_INCOMPLETE: "仍有待审核或待确认的文件",
  NAME_CONFLICT: "存在命名冲突",
};

export default function ReviewPage({ taskId, navigate }: { taskId: string; navigate: (r: Route) => void }) {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [detail, setDetail] = useState<TaskDetail | null>(null);
  const [tax, setTax] = useState<TaxonomyPayload | null>(null);
  const [rows, setRows] = useState<FileRow[]>([]);
  const [filesTotal, setFilesTotal] = useState<number | null>(null);
  const [policy, setPolicy] = useState<NamingPolicy | null>(null);
  const [filter, setFilter] = useState("all");
  const [catFilter, setCatFilter] = useState<string | null>(null);
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [activeId, setActiveId] = useState<string | null>(null);
  const [refreshToken, setRefreshToken] = useState(0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [job, setJob] = useState<Job | null>(null);
  const [showTaxEditor, setShowTaxEditor] = useState(false);
  const [showNaming, setShowNaming] = useState(false);

  // Backend caps a single page at 500 items.  Keep loading pages until
  // every file is present so counts, filters and bulk actions never act on a
  // silently truncated list (previously page_size=500 was the whole world).
  const PAGE_FETCH = 500;

  const reload = useCallback(async () => {
    try {
      const [d, t, p, m] = await Promise.all([
        get<TaskDetail>(`/api/v1/tasks/${taskId}`),
        get<TaxonomyPayload>(`/api/v1/tasks/${taskId}/taxonomy`),
        get<{ policy: NamingPolicy }>(`/api/v1/tasks/${taskId}/naming-policy`),
        get<Meta>("/api/v1/meta"),
      ]);
      let items: FileRow[] = [];
      let page = 1;
      let total = 0;
      for (;;) {
        const f = await get<FilesResponse>(
          `/api/v1/tasks/${taskId}/files?page_size=${PAGE_FETCH}&page=${page}&sort=path`,
        );
        items = items.concat(f.items);
        total = f.total;
        page += 1;
        if (f.items.length === 0 || items.length >= f.total || page > 200) break;
      }
      setDetail(d);
      setTax(t);
      setRows(items);
      setFilesTotal(total);
      setPolicy(p.policy);
      setMeta(m);
      setRefreshToken((x) => x + 1);
    } catch (e) {
      setError(errorText(e));
    }
  }, [taskId]);

  useEffect(() => {
    void reload();
  }, [reload]);

  useEffect(() => {
    setPage(1);
  }, [filter, catFilter, q]);

  async function runJob(start: () => Promise<{ job_id: string }>) {
    setBusy(true);
    setError(null);
    setNotice(null);
    setJob(null);
    try {
      const r = await start();
      let j = await get<Job>(`/api/v1/jobs/${r.job_id}`);
      setJob(j);
      while (j.state === "QUEUED" || j.state === "RUNNING") {
        await sleep(350);
        j = await get<Job>(`/api/v1/jobs/${r.job_id}`);
        setJob(j);
      }
      if (j.state === "FAILED") {
        setError(`后台任务失败：${j.error?.code}：${j.error?.message}`);
      } else {
        setNotice("操作完成");
      }
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
      await reload();
    }
  }

  async function simpleAction(fn: () => Promise<unknown>, okMessage: string): Promise<boolean> {
    setBusy(true);
    setError(null);
    setNotice(null);
    let ok = false;
    try {
      await fn();
      ok = true;
      setNotice(okMessage);
    } catch (e) {
      const code = errorCode(e);
      if (code === "REVISION_CONFLICT") setNotice("数据已被其他操作更新，已刷新最新状态，请重试。");
      setError(errorText(e));
    } finally {
      setBusy(false);
      await reload();
    }
    return ok;
  }

  const generateTaxonomy = () =>
    runJob(() => post(`/api/v1/tasks/${taskId}/taxonomy/generate`, { revision: detail!.revision }));

  const confirmTaxonomy = () =>
    simpleAction(
      () =>
        post(`/api/v1/tasks/${taskId}/taxonomy/confirm`, {
          revision: detail!.revision,
          taxonomy_version: tax!.latest!.version,
        }),
      "分类体系已确认（确认分类体系不等于授权整理）",
    );

  const classify = () =>
    runJob(() => post(`/api/v1/tasks/${taskId}/classify`, { revision: detail!.revision, use_model: true }));

  const saveTaxonomy = (payload: { primary_dimension: string; rationale: string; categories: Category[] }) =>
    simpleAction(async () => {
      await put(`/api/v1/tasks/${taskId}/taxonomy`, { expected_revision: detail!.revision, ...payload });
      setShowTaxEditor(false);
    }, "已保存为新的分类体系版本，请确认后再归类");

  const saveNaming = (payload: { templates: Record<string, string[]>; separator: string }) =>
    simpleAction(async () => {
      await put(`/api/v1/tasks/${taskId}/naming-policy`, { revision: detail!.revision, ...payload });
      setShowNaming(false);
    }, "命名规则已更新（生成新的命名版本）");

  async function itemAction(
    action: "confirm" | "set_category" | "skip" | "keep_original" | "use_suggestion",
    opts: { category_id?: string | null; name?: string | null },
  ) {
    if (!activeId || !detail) return;
    const okMessage =
      action === "confirm" ? "已确认此项" :
      action === "skip" ? "已跳过此项" :
      action === "keep_original" ? "已保留原文件名" :
      action === "use_suggestion" ? "已采用建议文件名" : "已更新分类";
    await simpleAction(
      () =>
        patch(`/api/v1/tasks/${taskId}/reviews`, {
          revision: detail.revision,
          action,
          file_ids: [activeId],
          category_id: opts.category_id ?? null,
          name: opts.name ?? null,
        }),
      okMessage,
    );
  }

  async function batchConfirm() {
    if (!detail || selected.size === 0) return;
    const count = selected.size;
    const ok = await simpleAction(
      () =>
        patch(`/api/v1/tasks/${taskId}/reviews`, {
          revision: detail.revision,
          action: "batch_confirm",
          file_ids: [...selected],
        }),
      `已批量确认 ${count} 项`,
    );
    if (ok) setSelected(new Set());
  }

  async function batchSkip() {
    if (!detail || selected.size === 0) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    let revision = detail.revision;
    try {
      for (const fid of selected) {
        const r = await patch<{ revision: number }>(`/api/v1/tasks/${taskId}/reviews`, {
          revision,
          action: "skip",
          file_ids: [fid],
        });
        revision = r.revision;
      }
      setSelected(new Set());
      setNotice(`已跳过 ${selected.size} 项`);
    } catch (e) {
      setError(errorText(e));
    } finally {
      setBusy(false);
      await reload();
    }
  }

  const categories: Category[] = tax?.confirmed?.taxonomy.categories ?? tax?.latest?.taxonomy.categories ?? [];
  const confirmed = tax?.confirmed ?? null;
  const latest = tax?.latest ?? null;

  const filtered = useMemo(() => {
    const needle = q.trim().toLowerCase();
    return rows.filter((r) => {
      const st = r.decision?.review_state || "NONE";
      if (filter === "needs_review" && st !== "NEEDS_REVIEW") return false;
      if (filter === "proposed" && st !== "PROPOSED") return false;
      if (filter === "confirmed" && st !== "USER_CONFIRMED") return false;
      if (filter === "skipped" && st !== "SKIPPED") return false;
      if (filter === "unclassified" && st !== "NONE") return false;
      if (filter === "error" && r.file_status !== "ERROR") return false;
      if (filter === "insufficient" && r.name?.evidence_sufficient !== false) return false;
      if (filter === "kept_original" && !r.name?.kept_original) return false;
      if (filter === "renamed" && (!r.name?.renamed || r.name?.kept_original)) return false;
      if (filter === "conflict" && !r.name?.conflict) return false;
      if (catFilter && r.decision?.category_id !== catFilter) return false;
      if (needle) {
        const hay = `${r.relative_path} ${r.original_name} ${r.profile?.title || ""}`.toLowerCase();
        if (!hay.includes(needle)) return false;
      }
      return true;
    });
  }, [rows, filter, catFilter, q]);

  const paged = filtered.slice((page - 1) * PAGE_SIZE, page * PAGE_SIZE);
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE));
  const catCount = (id: string) => rows.filter((r) => r.decision?.category_id === id).length;

  function toggle(id: string) {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function toggleAll() {
    const allSelected = paged.length > 0 && paged.every((r) => selected.has(r.file_id));
    setSelected((prev) => {
      const next = new Set(prev);
      for (const r of paged) {
        if (allSelected) next.delete(r.file_id);
        else next.add(r.file_id);
      }
      return next;
    });
  }

  const decisions = detail?.decisions;
  // Use the server's true file total (also returned on every files page) for
  // "全部文件": rows.length is only the number of loaded rows.
  const allFileCount = filesTotal ?? rows.length;
  const needClassify = Boolean(confirmed && allFileCount > 0 && (decisions?.unclassified ?? 0) === allFileCount);
  const hasDecisions = Boolean(confirmed && allFileCount > 0 && !needClassify);

  return (
    <div className="page">
      {error && (
        <div className="banner error" role="alert" data-testid="review-error">
          {error}
        </div>
      )}
      {notice && <div className="banner info">{notice}</div>}
      {job && (job.state === "QUEUED" || job.state === "RUNNING") && (
        <div className="banner info" data-testid="job-running">
          后台任务进行中：{job.kind} …（分类体系生成/归类可能需要数十秒）
        </div>
      )}

      {detail && (
        <section className="card">
          <div className="card-head">
            <h2>
              分类与命名审核
              <span className="mono muted"> #{detail.task_id.slice(0, 8)}</span>
            </h2>
            <div className="row gap-sm wrap">
              <span className="badge">任务版本 rev {detail.revision}</span>
              {decisions && (
                <>
                  <span className="badge">全部 {decisions.total}</span>
                  <span className="badge warn" data-testid="pending-review-count">
                    待审核 {detail.pending_review_count ?? (decisions.needs_review + decisions.proposed + decisions.unclassified)}
                  </span>
                  <span className="badge ok">已确认 {decisions.confirmed}</span>
                  <span className="badge muted">跳过 {decisions.skipped}</span>
                </>
              )}
              {detail.review_complete && <span className="badge ok" data-testid="review-complete">审核完成</span>}
            </div>
          </div>
          <div className="hint">
            源目录：<span className="mono">{detail.source_root}</span> · 原件未修改 · 修改分类、名称、命名规则或跳过项都会使旧计划与旧确认失效
          </div>
          {filesTotal !== null && rows.length < filesTotal && (
            <div className="banner info" data-testid="files-truncated">
              文件数量较多：已加载 {rows.length} / {filesTotal} 项（分页上限），当前统计与批量操作仅覆盖已加载部分。
            </div>
          )}
          <div className="blockers" data-testid="execution-blockers">
            <b>执行阻塞提示：</b>
            {(detail.execution_blockers || []).length > 0 ? (
              <span className="warn-text">{(detail.execution_blockers || []).map((b) => BLOCKER_LABEL[b] || b).join("；")}</span>
            ) : (
              <span className="ok-text">无（仍须人工确认整理计划后方可执行）</span>
            )}
            {detail.global_validation && (
              <span className="muted small">
                　全局校验：有证据关联 {detail.global_validation.relations?.total ?? 0} 条 · 校验问题 {detail.global_validation.issues?.length ?? 0} 项 · 单文件单一主归档位置
              </span>
            )}
          </div>
        </section>
      )}

      {tax && !latest && (
        <section className="card" data-testid="taxonomy-empty">
          <div className="card-head">
            <h2>分类体系</h2>
          </div>
          <p className="hint">分析已完成。下一步：基于全部文件的语义画像生成分类体系草稿（聚类只产生候选，不直接等于目录）。</p>
          <button className="primary" data-testid="generate-taxonomy" disabled={busy || !detail} onClick={() => void generateTaxonomy()}>
            生成分类体系
          </button>
        </section>
      )}

      {tax && latest && !confirmed && (
        <section className="card" data-testid="taxonomy-draft">
          <div className="card-head">
            <h2>
              分类体系草稿 v{latest.version}
              <span className="badge warn">未确认</span>
            </h2>
            <div className="row gap-sm">
              <button className="ghost" data-testid="edit-taxonomy" disabled={busy} onClick={() => setShowTaxEditor((v) => !v)}>
                {showTaxEditor ? "收起编辑" : "编辑分类体系"}
              </button>
              <button className="primary" data-testid="confirm-taxonomy" disabled={busy} onClick={() => void confirmTaxonomy()}>
                确认分类体系 v{latest.version}
              </button>
            </div>
          </div>
          <div className="hint">
            主维度：{latest.taxonomy.primary_dimension} · {latest.taxonomy.rationale}
          </div>
          <div className="chip-row" data-testid="taxonomy-chips">
            {latest.taxonomy.categories.map((c) => (
              <span className="chip" key={c.category_id}>
                {c.name}
                <span className="muted"> · {c.definition.slice(0, 24)}</span>
              </span>
            ))}
            {latest.taxonomy.categories.length === 0 && <span className="muted">（该任务没有可归类类别，可直接确认空分类体系）</span>}
          </div>
          {showTaxEditor && (
            <TaxonomyEditor doc={latest.taxonomy} busy={busy} onCancel={() => setShowTaxEditor(false)} onSave={(p) => void saveTaxonomy(p)} />
          )}
        </section>
      )}

      {confirmed && needClassify && (
        <section className="card" data-testid="classify-cta">
          <div className="card-head">
            <h2>
              分类体系 v{confirmed.version} 已确认 <span className="badge ok">已确认</span>
            </h2>
          </div>
          <p className="hint">确认分类体系后，逐文件在已确认类别下归类（规则基线 + 模型复核），低证据/冲突项进入待审核队列。</p>
          <div className="row gap">
            <button className="primary" data-testid="classify" disabled={busy} onClick={() => void classify()}>
              开始归类
            </button>
            <button className="ghost" data-testid="edit-taxonomy" disabled={busy} onClick={() => setShowTaxEditor((v) => !v)}>
              编辑分类体系
            </button>
          </div>
          {showTaxEditor && (
            <TaxonomyEditor doc={confirmed.taxonomy} busy={busy} onCancel={() => setShowTaxEditor(false)} onSave={(p) => void saveTaxonomy(p)} />
          )}
        </section>
      )}

      {confirmed && hasDecisions && (
        <>
          {showTaxEditor && (
            <section className="card">
              <TaxonomyEditor doc={confirmed.taxonomy} busy={busy} onCancel={() => setShowTaxEditor(false)} onSave={(p) => void saveTaxonomy(p)} />
            </section>
          )}
          <div className="review-grid">
            <aside className="tree" data-testid="taxonomy-tree">
              <div className="tree-title">分类树</div>
              <button
                className={`tree-item ${catFilter === null && filter === "all" ? "active" : ""}`}
                data-testid="tree-all"
                onClick={() => {
                  setCatFilter(null);
                  setFilter("all");
                }}
              >
                <span>全部文件</span>
                <span className="count">{allFileCount}</span>
              </button>
              {confirmed.taxonomy.categories.map((c) => (
                <button
                  key={c.category_id}
                  className={`tree-item ${catFilter === c.category_id ? "active" : ""}`}
                  data-testid={`tree-cat-${c.category_id}`}
                  title={c.definition}
                  onClick={() => {
                    setCatFilter(c.category_id);
                    setFilter("all");
                  }}
                >
                  <span>{c.name}</span>
                  <span className="count">{catCount(c.category_id)}</span>
                </button>
              ))}
              <div className="tree-sep" />
              <button className={`tree-item ${filter === "needs_review" ? "active" : ""}`} data-testid="tree-needs-review" onClick={() => { setCatFilter(null); setFilter("needs_review"); }}>
                <span>待审核</span>
                <span className="count">{detail?.decisions.needs_review ?? 0}</span>
              </button>
              <button className={`tree-item ${filter === "proposed" ? "active" : ""}`} data-testid="tree-proposed" onClick={() => { setCatFilter(null); setFilter("proposed"); }}>
                <span>待确认建议</span>
                <span className="count">{detail?.decisions.proposed ?? 0}</span>
              </button>
              <button className={`tree-item ${filter === "confirmed" ? "active" : ""}`} data-testid="tree-confirmed" onClick={() => { setCatFilter(null); setFilter("confirmed"); }}>
                <span>用户已确认</span>
                <span className="count">{detail?.decisions.confirmed ?? 0}</span>
              </button>
              <button className={`tree-item ${filter === "skipped" ? "active" : ""}`} data-testid="tree-skipped" onClick={() => { setCatFilter(null); setFilter("skipped"); }}>
                <span>已跳过</span>
                <span className="count">{detail?.decisions.skipped ?? 0}</span>
              </button>
            </aside>

            <section className="filelist">
              <div className="filelist-toolbar">
                <select
                  data-testid="filter-select"
                  value={filter}
                  onChange={(e) => {
                    setFilter(e.target.value);
                    if (e.target.value !== "all") setCatFilter(null);
                  }}
                  aria-label="筛选"
                >
                  <option value="all">全部</option>
                  <option value="needs_review">待审核</option>
                  <option value="proposed">待确认建议</option>
                  <option value="confirmed">已确认</option>
                  <option value="skipped">已跳过</option>
                  <option value="unclassified">未归类</option>
                  <option value="error">解析失败</option>
                  <option value="insufficient">命名证据不足</option>
                  <option value="kept_original">保留原名</option>
                  <option value="renamed">建议重命名</option>
                  <option value="conflict">命名冲突</option>
                </select>
                <input
                  data-testid="search-input"
                  type="search"
                  placeholder="搜索文件名 / 标题…"
                  value={q}
                  onChange={(e) => setQ(e.target.value)}
                  aria-label="搜索"
                />
                <label className="checkbox-line compact">
                  <input type="checkbox" data-testid="select-all" checked={paged.length > 0 && paged.every((r) => selected.has(r.file_id))} onChange={toggleAll} />
                  全选本页
                </label>
              </div>
              <div className="filelist-meta" data-testid="filelist-meta">
                共 {filtered.length} 项（当前筛选）{pages > 1 ? ` · 第 ${page}/${pages} 页` : ""}
              </div>
              <div className="filelist-rows" data-testid="file-list">
                {paged.map((r) => {
                  const st = r.decision?.review_state || "NONE";
                  const reasons = r.decision?.review_reasons || [];
                  return (
                    <div
                      key={r.file_id}
                      className={`file-row ${activeId === r.file_id ? "active" : ""}`}
                      data-testid={`file-row-${r.file_id}`}
                      data-file-id={r.file_id}
                      data-review-state={st}
                      onClick={() => setActiveId(r.file_id)}
                    >
                      <input
                        type="checkbox"
                        checked={selected.has(r.file_id)}
                        data-testid={`row-check-${r.file_id}`}
                        aria-label={`选择 ${r.original_name}`}
                        onClick={(e) => e.stopPropagation()}
                        onChange={() => toggle(r.file_id)}
                      />
                      <div className="file-main">
                        <div className="file-name">
                          <span title={r.relative_path}>{r.original_name}</span>
                          <span className={`badge review-${st}`}>{REVIEW_LABEL[st] || st}</span>
                          {reasons.length > 0 && <span className="badge warn">{reasons.length} 项异常</span>}
                          {r.name?.kept_original && <span className="badge ok">保留原名</span>}
                          {r.name?.evidence_sufficient === false && <span className="badge warn">命名证据不足</span>}
                        </div>
                        <div className="file-compare small">
                          原名 <span className="mono">{r.original_name}</span> → 建议 <span className="mono" data-testid={`suggested-name-${r.file_id}`}>{r.name?.name || r.original_name}</span>
                          {r.name?.conflict && <span className="warn-text">（命名冲突）</span>}
                          {r.name?.quality?.semantic_duplicate_count ? <span className="warn-text">（语义重复 {r.name.quality.semantic_duplicate_count}）</span> : null}
                        </div>
                        <div className="file-target mono">→ {r.name?.target_rel || (st === "SKIPPED" ? "（跳过，不复制）" : "（无目标路径）")}</div>
                        {r.file_status === "ERROR" && <div className="warn-text">解析失败：{r.error}</div>}
                      </div>
                    </div>
                  );
                })}
                {paged.length === 0 && <div className="empty">当前筛选条件下没有文件。</div>}
              </div>
              {pages > 1 && (
                <div className="pager">
                  <button className="ghost" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>
                    上一页
                  </button>
                  <span>
                    {page} / {pages}
                  </span>
                  <button className="ghost" disabled={page >= pages} onClick={() => setPage((p) => p + 1)}>
                    下一页
                  </button>
                </div>
              )}
            </section>

            <FileDetailPanel
              taskId={taskId}
              fileId={activeId}
              categories={confirmed.taxonomy.categories}
              busy={busy}
              refreshToken={refreshToken}
              onAction={itemAction}
              onSelectFile={setActiveId}
            />
          </div>

          <div className="bottombar" data-testid="review-bottombar">
            <span className="selected-count" data-testid="selected-count">
              已选 {selected.size} 项
            </span>
            <button className="primary" data-testid="batch-confirm" disabled={busy || selected.size === 0} onClick={() => void batchConfirm()}>
              批量确认所选
            </button>
            <button className="ghost" data-testid="batch-skip" disabled={busy || selected.size === 0} onClick={() => void batchSkip()}>
              跳过所选
            </button>
            <button className="ghost" data-testid="open-naming" disabled={busy || !policy} onClick={() => setShowNaming(true)}>
              命名规则
            </button>
            <span className="spacer" />
            {!detail?.review_complete && (
              <span className="hint warn-text" data-testid="review-hint">
                待审核 {detail?.pending_review_count ?? 0} 项
                {(detail?.execution_blockers || []).length > 0 &&
                  ` · 阻塞：${(detail?.execution_blockers || []).map((b) => BLOCKER_LABEL[b] || b).join("；")}`}
                ，请逐项处理后再生成整理计划
              </span>
            )}
            <button className="primary" data-testid="goto-preview" onClick={() => navigate({ page: "preview", taskId })}>
              预览整理方案 →
            </button>
          </div>
        </>
      )}

      {showNaming && policy && meta && (
        <div className="modal-backdrop" role="dialog" aria-modal="true" onClick={() => setShowNaming(false)}>
          <div className="modal" onClick={(e) => e.stopPropagation()}>
            <NamingEditor
              policy={policy}
              fields={meta.naming.fields}
              separators={meta.naming.separators}
              busy={busy}
              onCancel={() => setShowNaming(false)}
              onSave={(p) => void saveNaming(p)}
            />
          </div>
        </div>
      )}
    </div>
  );
}
