import { useEffect, useState } from "react";
import { errorText, formatBytes, get, shortSha } from "../api";
import type { Category, FileDetail } from "../types";

const REVIEW_LABEL: Record<string, string> = {
  PROPOSED: "模型建议（待确认）",
  NEEDS_REVIEW: "待审核",
  USER_CONFIRMED: "用户已确认",
  SKIPPED: "已跳过",
};

const REASON_LABEL: Record<string, string> = {
  LOW_CONFIDENCE_RULE_ONLY: "仅规则命中，置信度低",
  NO_CANDIDATE: "无合适候选类别",
  MODEL_LOW_CONFIDENCE: "模型置信度低",
  METADATA_ONLY: "仅元数据，缺少正文证据",
  METADATA_ONLY_NO_TEXT: "仅元数据，无正文",
  PARSE_FAILED: "解析失败",
  NAME_CONFLICT: "命名冲突",
  NAME_CONFLICT_USER_OVERRIDE: "用户自定义名称冲突",
  CATEGORY_CONFLICT: "与排除规则冲突",
  AMBIGUOUS: "候选类别歧义",
  SOURCE_UNAVAILABLE: "源文件不可用",
  FAKE_UNCERTAIN: "不确定",
};

function reasonText(r: string): string {
  return REASON_LABEL[r] ? `${REASON_LABEL[r]}（${r}）` : r;
}

export default function FileDetailPanel({
  taskId,
  fileId,
  categories,
  busy,
  refreshToken,
  onAction,
}: {
  taskId: string;
  fileId: string | null;
  categories: Category[];
  busy: boolean;
  refreshToken: number;
  onAction: (action: "confirm" | "set_category" | "skip", opts: { category_id?: string | null; name?: string | null }) => Promise<void>;
}) {
  const [detail, setDetail] = useState<FileDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [categoryId, setCategoryId] = useState<string>("");
  const [nameInput, setNameInput] = useState<string>("");

  useEffect(() => {
    let cancelled = false;
    if (!fileId) {
      setDetail(null);
      return;
    }
    setError(null);
    get<FileDetail>(`/api/v1/tasks/${taskId}/files/${fileId}`)
      .then((d) => {
        if (cancelled) return;
        setDetail(d);
        setCategoryId(d.decision?.category_id || "");
        setNameInput(d.decision?.name_override || "");
      })
      .catch((e) => {
        if (!cancelled) setError(errorText(e));
      });
    return () => {
      cancelled = true;
    };
  }, [taskId, fileId, refreshToken]);

  if (!fileId) {
    return (
      <div className="detail-pane empty" data-testid="file-detail-empty">
        在中间列表中选择一个文件，查看画像证据、解析状态与归类操作。
      </div>
    );
  }
  if (error) {
    return (
      <div className="detail-pane" data-testid="file-detail">
        <div className="banner error">{error}</div>
      </div>
    );
  }
  if (!detail) {
    return (
      <div className="detail-pane" data-testid="file-detail">
        <div className="empty">加载中…</div>
      </div>
    );
  }

  const f = detail.file;
  const d = detail.decision;
  const prof = detail.profile?.profile;
  const evidence = prof?.evidence || [];
  const state = d?.review_state || "NONE";
  const suggestedName = detail.name?.target_rel || f.original_name;

  return (
    <div className="detail-pane" data-testid="file-detail">
      <div className="detail-head">
        <div className="detail-title" data-testid="detail-original-name">
          {f.original_name}
        </div>
        <div className="mono muted" data-testid="detail-relative-path">
          {f.relative_path}
        </div>
        <div className="row gap-sm wrap">
          <span className={`badge review-${state}`} data-testid="detail-review-state">
            {REVIEW_LABEL[state] || state}
          </span>
          {d?.needs_review && <span className="badge warn">需重点审核</span>}
          {f.kind !== "file" && <span className="badge muted">非普通文件：{f.kind}</span>}
        </div>
      </div>

      <div className="meta-grid">
        <div>
          <span className="k">大小</span>
          <span className="v">{formatBytes(f.size)}</span>
        </div>
        <div>
          <span className="k">检测类型</span>
          <span className="v">{f.detected_type || "未知"}</span>
        </div>
        <div>
          <span className="k">处理状态</span>
          <span className="v">{f.status}</span>
        </div>
        <div>
          <span className="k">SHA-256</span>
          <span className="v mono" title={f.sha256 || ""}>
            {shortSha(f.sha256)}
          </span>
        </div>
        {f.skip_reason && (
          <div>
            <span className="k">跳过原因</span>
            <span className="v">{f.skip_reason}</span>
          </div>
        )}
        {f.error && (
          <div>
            <span className="k">错误</span>
            <span className="v">{f.error}</span>
          </div>
        )}
      </div>

      <h4>语义画像</h4>
      {detail.profile ? (
        <div className="profile-box">
          <div>
            <b>标题：</b>
            {prof?.title || "—"}　<b>文档类型：</b>
            {prof?.document_type || "—"}　<b>依据：</b>
            {detail.profile.basis || prof?.basis || "—"}
          </div>
          <div>
            <b>摘要：</b>
            {prof?.summary || "—"}
          </div>
          <div>
            <b>领域 / 用途：</b>
            {prof?.domain || "—"} / {prof?.business_purpose || "—"}
          </div>
          {detail.profile.needs_review && (
            <div className="warn-text">
              画像需复核：{(detail.profile.review_reasons || []).join("、") || "证据不足"}
            </div>
          )}
          {evidence.length > 0 && (
            <div className="evidence-list">
              <div className="sub-title">证据（来自解析片段与元数据）</div>
              {evidence.slice(0, 6).map((ev, i) => (
                <div className="evidence-item" key={i}>
                  <span className="badge muted">{ev.field || "?"}</span>
                  <span className="mono muted">{ev.source || ""}</span>
                  <span className="quote">“{ev.quote || ""}”</span>
                  <span className="mono muted">定位：{ev.locator || ev.source_ref || "—"}</span>
                </div>
              ))}
            </div>
          )}
        </div>
      ) : (
        <div className="empty">无可用语义画像（该对象可能被跳过或解析失败）。</div>
      )}

      <h4>解析结果</h4>
      {detail.extraction ? (
        <div className="extraction-box">
          <div>
            <b>方式：</b>
            {detail.extraction.method}　<b>状态：</b>
            {detail.extraction.status}　<b>片段数：</b>
            {detail.extraction.segments_total}
            {detail.extraction.truncated ? "（界面仅展示前 12 段）" : ""}
          </div>
          {detail.extraction.warnings.length > 0 && (
            <div className="warn-text">警告：{detail.extraction.warnings.join("；")}</div>
          )}
          {detail.extraction.segments.slice(0, 4).map((s) => (
            <div className="segment" key={s.segment_id}>
              <div className="mono muted">
                {s.segment_id} · {s.locator} · {s.source_method}
              </div>
              <pre>{s.text}</pre>
            </div>
          ))}
        </div>
      ) : (
        <div className="empty">无解析记录。</div>
      )}

      <h4>归类与审核</h4>
      <div className="decision-box">
        {d ? (
          <>
            <div>
              <b>当前分类：</b>
              {categories.find((c) => c.category_id === d.category_id)?.name || d.category_id || "（无）"}
              {d.source && <span className="muted">（来源：{d.source}）</span>}
            </div>
            {d.rationale && (
              <div>
                <b>理由：</b>
                {d.rationale}
              </div>
            )}
            {d.review_reasons.length > 0 && (
              <div className="warn-text">待审核原因：{d.review_reasons.map(reasonText).join("；")}</div>
            )}
            {d.candidates.length > 0 && (
              <div>
                <b>候选：</b>
                {d.candidates
                  .map((c) => `${categories.find((x) => x.category_id === c.category_id)?.name || c.category_id || "?"}（${c.reason || ""}）`)
                  .join("；")}
              </div>
            )}
            {d.evidence_refs.length > 0 && (
              <div>
                <b>证据引用：</b>
                <span className="mono">{d.evidence_refs.join(", ")}</span>
              </div>
            )}
            <div className="muted">
              建议目标路径：<span className="mono">{suggestedName}</span>
              {detail.name?.template && `（模板：${detail.name.template}）`}
            </div>
          </>
        ) : (
          <div className="empty">尚未归类。请先在左侧生成并确认分类体系，然后开始归类。</div>
        )}
      </div>

      {d && (
        <div className="action-box" data-testid="detail-actions">
          <div className="form-grid">
            <label htmlFor="detail-category">目标分类</label>
            <select
              id="detail-category"
              data-testid="category-select"
              value={categoryId}
              onChange={(e) => setCategoryId(e.target.value)}
            >
              <option value="">（不修改分类）</option>
              {categories.map((c) => (
                <option key={c.category_id} value={c.category_id}>
                  {c.name}
                </option>
              ))}
            </select>
            <label htmlFor="detail-name">目标名称（留空使用建议名称；仅改文件名，不改扩展名）</label>
            <input
              id="detail-name"
              data-testid="name-input"
              type="text"
              value={nameInput}
              placeholder={detail.name?.name || f.original_name}
              onChange={(e) => setNameInput(e.target.value)}
            />
          </div>
          <div className="row gap wrap">
            <button
              className="primary"
              data-testid="confirm-item"
              disabled={busy}
              onClick={() => void onAction("confirm", { name: nameInput.trim() || null })}
            >
              确认此项
            </button>
            <button
              className="secondary"
              data-testid="set-category"
              disabled={busy || !categoryId}
              onClick={() => void onAction("set_category", { category_id: categoryId, name: nameInput.trim() || null })}
            >
              设为该分类
            </button>
            <button
              className="ghost"
              data-testid="skip-item"
              disabled={busy}
              onClick={() => void onAction("skip", { name: nameInput.trim() || null })}
            >
              跳过（不复制）
            </button>
          </div>
          {detail.reviews.length > 0 && (
            <div className="reviews">
              <div className="sub-title">审核记录</div>
              {detail.reviews.slice(-5).map((r, i) => (
                <div key={i} className="mono muted">
                  {r.timestamp} · {r.action} · {r.actor} · rev {r.revision}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
