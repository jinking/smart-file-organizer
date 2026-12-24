import { useEffect, useState } from "react";
import { errorText, formatBytes, get, shortSha } from "../api";
import type { Category, EvidenceItem, FileDetail, FileRelation, NameQuality } from "../types";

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

const SOURCE_LABEL: Record<string, string> = {
  TEXT_SEGMENT: "正文提取",
  OCR: "OCR",
  FILENAME_INFERENCE: "文件名推断",
  METADATA: "文件元数据",
  USER_CONFIRMATION: "用户确认",
};

const RELATION_LABEL: Record<string, string> = {
  same_project: "同一项目",
  same_organization: "同一企业或机构",
  companion_material: "配套业务材料",
  version_relation: "文件版本关系",
  exact_duplicate: "完全重复文件",
  similar_content: "内容相似文件",
};

const EVIDENCE_STATUS_LABEL: Record<string, string> = {
  sufficient: "正文/OCR 证据充分",
  insufficient: "部分关键字段缺少证据",
  metadata_only: "仅元数据/文件名推断（未解析正文）",
  user_confirmed: "用户已确认",
  missing: "无画像",
};

function reasonText(r: string): string {
  return REASON_LABEL[r] ? `${REASON_LABEL[r]}（${r}）` : r;
}

function sourceLabel(s?: string | null): string {
  const key = String(s || "");
  return SOURCE_LABEL[key] || key || "未知来源";
}

function QualityLine({ q, label }: { q?: NameQuality; label: string }) {
  if (!q) return null;
  const items: string[] = [];
  if (q.legal === false) items.push("非法字符");
  else if (q.legal === true) items.push("合法");
  if (q.extension_preserved === false) items.push("扩展名未保留");
  if (typeof q.semantic_duplicate_count === "number") items.push(`语义重复 ${q.semantic_duplicate_count}`);
  if (q.folder_duplicate) items.push(`与目录重复 ${q.folder_duplicate}`);
  if (q.key_tokens_preserved === false) items.push("关键信息缺失");
  if (q.readable === true) items.push("可读");
  if (q.readable === false) items.push("可读性不足");
  return (
    <div className="muted small" data-testid={label}>
      {items.join(" · ")}
    </div>
  );
}

function EvidenceLine({ ev, testId }: { ev: EvidenceItem; testId?: string }) {
  return (
    <div className="evidence-item" data-testid={testId}>
      {ev.field && <span className="badge muted">{ev.field}</span>}
      <span className="source-tag">{sourceLabel(ev.source)}</span>
      <span className="quote">“{ev.quote || ""}”</span>
      <span className="mono muted">定位：{ev.locator || ev.source_ref || "—"}</span>
    </div>
  );
}

export default function FileDetailPanel({
  taskId,
  fileId,
  categories,
  busy,
  refreshToken,
  onAction,
  onSelectFile,
}: {
  taskId: string;
  fileId: string | null;
  categories: Category[];
  busy: boolean;
  refreshToken: number;
  onAction: (
    action: "confirm" | "set_category" | "skip" | "keep_original" | "use_suggestion",
    opts: { category_id?: string | null; name?: string | null },
  ) => Promise<void>;
  onSelectFile?: (fileId: string) => void;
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
        setNameInput("");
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
        在中间列表中选择一个文件，查看命名对比、字段证据、文件关联与归类操作。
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
  const nm = detail.name;
  const evSummary = detail.evidence_summary || null;
  const identity = detail.file_identity || null;
  const parsed = detail.extraction?.content_parsed ?? evSummary?.content_parsed ?? false;
  const allRelations: FileRelation[] = detail.relations || [];
  // Never render a relation without traceable evidence.
  const supportedRelations = allRelations.filter((rel) => Array.isArray(rel.evidence) && rel.evidence.length > 0);
  const fieldEvidence = nm?.field_evidence || {};
  const fieldEvidenceEntries = Object.entries(fieldEvidence).filter(([, evs]) => Array.isArray(evs) && evs.length > 0);
  const nameChoice = (d?.server_fields?.name_decision as { choice?: string } | undefined)?.choice || null;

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
          {!parsed && <span className="badge warn" data-testid="detail-metadata-only">未解析正文</span>}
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

      <h4>证据充分性与身份对应</h4>
      <div className="evidence-summary" data-testid="evidence-summary">
        {evSummary ? (
          <>
            <div className="row gap-sm wrap">
              <span
                className={`badge ${evSummary.status === "sufficient" ? "ok" : evSummary.status === "metadata_only" || evSummary.status === "insufficient" ? "warn" : "muted"}`}
                data-testid="evidence-status"
              >
                {EVIDENCE_STATUS_LABEL[evSummary.status] || evSummary.label || evSummary.status}
              </span>
              <span className="muted small">正文已解析：{evSummary.content_parsed ? "是" : "否"}</span>
            </div>
            {!evSummary.content_parsed && (
              <div className="warn-text small" data-testid="evidence-metadata-only-notice">
                该文件未解析正文，不得将元数据或文件名推断伪装为正文已解析。
              </div>
            )}
            {identity && (
              <div className="identity-box" data-testid="file-identity">
                <div>
                  <b>原始文件名：</b>
                  <span className="mono">{identity.original_name}</span>　<b>展示名称：</b>
                  <span className="mono">{identity.display_name}</span>
                </div>
                <div>
                  <b>证据文件 ID：</b>
                  <span className="mono">{identity.evidence_file_ids.join(", ") || identity.file_id}</span>　
                  <b>身份对应：</b>
                  {identity.all_correspond ? <span className="ok-text">一致</span> : <span className="warn-text">不一致</span>}
                </div>
                {identity.extraction_metadata_name && identity.extraction_metadata_name !== identity.original_name && (
                  <div className="warn-text small">
                    解析元数据中的原名为 <span className="mono">{identity.extraction_metadata_name}</span>，与原始文件名不同（可能为匿名化文件名对应的原始记录）。
                  </div>
                )}
              </div>
            )}
            <div className="evidence-fields" data-testid="evidence-fields">
              {evSummary.fields.map((item) => (
                <div key={item.field} className={`evidence-field ${item.sufficient ? "" : "insufficient"}`}>
                  <div className="row gap-sm wrap">
                    <span className="badge muted">{item.field}</span>
                    <span className="mono small">{String(item.value)}</span>
                    {!item.sufficient && <span className="badge warn">无证据</span>}
                  </div>
                  {item.sources.slice(0, 3).map((src, i) => (
                    <div className="small muted" key={i}>
                      [{sourceLabel(src.source)}] “{src.quote || ""}” · {src.locator || src.source_ref || "—"}
                    </div>
                  ))}
                </div>
              ))}
              {evSummary.fields.length === 0 && <div className="muted small">无可展示的关键字段。</div>}
            </div>
          </>
        ) : (
          <div className="muted small">暂无证据摘要。</div>
        )}
      </div>

      <h4>原文件名与建议文件名对比</h4>
      <div className="naming-compare" data-testid="naming-compare">
        <div className="naming-col">
          <div className="sub-title">原文件名</div>
          <div className="mono break-all" data-testid="naming-original">{f.original_name}</div>
          <QualityLine q={nm?.original_quality} label="naming-original-quality" />
        </div>
        <div className="naming-arrow" aria-hidden="true">→</div>
        <div className="naming-col">
          <div className="sub-title">建议文件名</div>
          <div className="mono break-all" data-testid="naming-suggested">{nm?.name || f.original_name}</div>
          <div className="row gap-sm wrap">
            {nm?.kept_original && <span className="badge ok" data-testid="naming-kept-original">保留原名</span>}
            {nm?.renamed && !nm?.kept_original && <span className="badge" data-testid="naming-renamed">建议重命名</span>}
            {nm?.strategy && <span className="badge muted">策略：{nm.strategy}</span>}
            {nm?.template && <span className="badge muted">模板：{nm.template}</span>}
            {nm?.conflict && <span className="badge warn">命名冲突</span>}
            {nameChoice === "keep_original" && <span className="badge ok" data-testid="naming-user-kept-original">用户决策：保留原名</span>}
            {nameChoice === "use_suggestion" && <span className="badge ok" data-testid="naming-user-use-suggestion">用户决策：采用建议</span>}
            {nameChoice === "manual" && <span className="badge ok" data-testid="naming-user-manual">用户决策：手动命名</span>}
          </div>
          <QualityLine q={nm?.quality} label="naming-suggested-quality" />
          {nm?.target_rel && <div className="mono muted small break-all">目标：{nm.target_rel}</div>}
        </div>
        <div className="naming-detail" data-testid="naming-reason">
          <div className="sub-title">命名理由</div>
          <div>{nm?.reason_text || "—"}</div>
          {nm?.reason_codes && nm.reason_codes.length > 0 && (
            <div className="chip-row">
              {nm.reason_codes.map((code) => <span className="chip" key={code}>{code}</span>)}
            </div>
          )}
          {nm?.dedup_removed && nm.dedup_removed.length > 0 && (
            <div className="small muted">已去重字段：{nm.dedup_removed.join("、")}</div>
          )}
          {nm?.key_tokens && nm.key_tokens.length > 0 && (
            <div className="small muted">保留关键信息：{nm.key_tokens.join("、")}</div>
          )}
          {nm && nm.evidence_sufficient === false && (
            <div className="warn-text small">证据不足，按规则保留原文件名，不以猜测重命名为建议。</div>
          )}
        </div>
        <div className="naming-detail" data-testid="naming-field-evidence">
          <div className="sub-title">命名字段证据（来源与原文引用）</div>
          {(nm?.evidence_sources || []).length > 0 && (
            <div className="small muted">证据来源：{(nm?.evidence_sources || []).map(sourceLabel).join("、")}</div>
          )}
          {fieldEvidenceEntries.length > 0 ? (
            <div className="evidence-list">
              {fieldEvidenceEntries.map(([field, evs]) => (
                <div key={field}>
                  <div className="small muted">字段：{field}</div>
                  {evs.slice(0, 3).map((ev, i) => <EvidenceLine key={i} ev={ev} />)}
                </div>
              ))}
            </div>
          ) : (
            <div className="small muted">无可用字段证据。</div>
          )}
        </div>
      </div>

      <h4>文件关联（仅展示有证据支持）</h4>
      <div className="relations-panel" data-testid="relations-panel">
        {supportedRelations.length > 0 ? (
          supportedRelations.map((rel) => (
            <div className="relation-item" key={rel.id} data-testid={`relation-${rel.relation_type}`}>
              <div className="row gap-sm wrap">
                <span className="badge">{RELATION_LABEL[rel.relation_type] || rel.relation_type}</span>
                <span>{rel.summary}</span>
              </div>
              <div className="small">
                {rel.files.map((part) => (
                  <span key={part.file_id} className="muted">
                    {part.file_id === fileId ? "本文件" : (
                      <button
                        className="link-btn"
                        type="button"
                        onClick={() => onSelectFile?.(part.file_id)}
                        data-testid={`relation-jump-${part.file_id}`}
                      >
                        {part.original_name || part.relative_path || part.file_id}
                      </button>
                    )}
                    {part.category_name && <span className="muted">（{part.category_name}）</span>}　↔　
                  </span>
                ))}
              </div>
              <div className="evidence-list">
                {rel.evidence.slice(0, 4).map((ev, i) => <EvidenceLine key={i} ev={ev} />)}
              </div>
            </div>
          ))
        ) : (
          <div className="muted small" data-testid="relations-empty">暂无有证据支持的文件关联。</div>
        )}
      </div>

      <h4>语义画像</h4>
      {detail.profile ? (
        <div className="profile-box">
          <div>
            <b>文件格式：</b>
            {prof?.file_format || "—"}　<b>文档类型：</b>
            {prof?.document_type || "—"}　<b>业务归属：</b>
            {prof?.business_category || "—"}
          </div>
          <div>
            <b>标题：</b>
            {prof?.title || "—"}　<b>依据：</b>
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
                <EvidenceLine key={i} ev={ev} />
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
            {detail.extraction.status}　<b>正文已解析：</b>
            {detail.extraction.content_parsed ? "是" : "否"}　<b>片段数：</b>
            {detail.extraction.segments_total}
            {detail.extraction.truncated ? "（界面仅展示前 12 段）" : ""}
          </div>
          {detail.extraction.metadata_original_name && (
            <div className="small muted">解析元数据原始名：<span className="mono">{detail.extraction.metadata_original_name}</span></div>
          )}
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
          <div className="sub-title">命名决策（用户手工命名优先于自动建议）</div>
          <div className="row gap wrap" data-testid="naming-actions">
            <button
              className="secondary"
              data-testid="keep-original"
              disabled={busy}
              onClick={() => void onAction("keep_original", {})}
            >
              保留原名
            </button>
            <button
              className="secondary"
              data-testid="use-suggestion"
              disabled={busy}
              onClick={() => void onAction("use_suggestion", {})}
            >
              采用建议
            </button>
            <button
              className="ghost"
              data-testid="manual-name"
              disabled={busy || !nameInput.trim()}
              onClick={() => void onAction("confirm", { name: nameInput.trim() })}
            >
              保存手动名称
            </button>
          </div>
          <div className="form-grid">
            <label htmlFor="detail-category">目标分类（修改分类入口）</label>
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
            <label htmlFor="detail-name">手动修改文件名（留空使用建议名称；仅改文件名，不改扩展名）</label>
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
