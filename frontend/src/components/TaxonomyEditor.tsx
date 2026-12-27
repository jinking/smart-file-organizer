import { useState } from "react";
import type { Category, TaxonomyDoc } from "../types";

interface EditCat {
  category_id: string;
  name: string;
  definition: string;
  parent_id: string | null;
  include: string;
  exclude: string;
  representative_file_ids: string[];
}

function splitRules(text: string): string[] {
  return text
    .split(/[,，\n]/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function newCategoryId(): string {
  return `cat-user-${Math.random().toString(36).slice(2, 8)}`;
}

export default function TaxonomyEditor({
  doc,
  busy,
  onCancel,
  onSave,
}: {
  doc: TaxonomyDoc;
  busy: boolean;
  onCancel: () => void;
  onSave: (payload: { primary_dimension: string; rationale: string; categories: Category[] }) => void;
}) {
  const [dimension, setDimension] = useState(doc.primary_dimension);
  const [rationale, setRationale] = useState(doc.rationale);
  const [mergeFrom, setMergeFrom] = useState<string | null>(null);
  const [mergeInto, setMergeInto] = useState<string>("");
  const [cats, setCats] = useState<EditCat[]>(() =>
    doc.categories.map((c) => ({
      category_id: c.category_id,
      name: c.name,
      definition: c.definition,
      parent_id: c.parent_id,
      include: (c.include_rules || []).join("，"),
      exclude: (c.exclude_rules || []).join("，"),
      representative_file_ids: [...(c.representative_file_ids || [])],
    })),
  );

  function update(idx: number, patch: Partial<EditCat>) {
    setCats((prev) => prev.map((c, i) => (i === idx ? { ...c, ...patch } : c)));
  }

  function addCategory() {
    setCats((prev) => [
      ...prev,
      {
        category_id: newCategoryId(),
        name: "",
        definition: "",
        parent_id: null,
        include: "",
        exclude: "",
        representative_file_ids: [],
      },
    ]);
  }

  function removeCategory(idx: number) {
    setCats((prev) => prev.filter((_, i) => i !== idx));
  }

  function mergeCategories() {
    if (!mergeFrom || !mergeInto || mergeFrom === mergeInto) return;
    setCats((prev) => {
      const from = prev.find((c) => c.category_id === mergeFrom);
      const into = prev.find((c) => c.category_id === mergeInto);
      if (!from || !into) return prev;
      const merged: EditCat = {
        ...into,
        definition: into.definition.trim() ? into.definition : from.definition,
        include: [into.include, from.include].filter(Boolean).join("，"),
        exclude: [into.exclude, from.exclude].filter(Boolean).join("，"),
        representative_file_ids: [...new Set([...into.representative_file_ids, ...from.representative_file_ids])],
      };
      // Any category whose parent was the merged-away category now points at the survivor.
      const rehomed = prev
        .filter((c) => c.category_id !== mergeFrom)
        .map((c) => (c.parent_id === mergeFrom ? { ...c, parent_id: mergeInto } : c))
        .map((c) => (c.category_id === mergeInto ? merged : c));
      return rehomed;
    });
    setMergeFrom(null);
    setMergeInto("");
  }

  // Split the category at ``idx`` into a new sibling: the new category starts
  // with the rule words moved over by the user, so the original keeps its
  // identity and the new one can be renamed/edited freely.
  function splitCategory(idx: number) {
    setCats((prev) => {
      const src = prev[idx];
      if (!src) return prev;
      const next: EditCat = {
        category_id: newCategoryId(),
        name: `${src.name || "未命名"}（拆分）`,
        definition: "",
        parent_id: src.parent_id,
        include: "",
        exclude: "",
        representative_file_ids: [],
      };
      return [...prev, next];
    });
  }

  function save() {
    const categories: Category[] = cats.map((c) => ({
      category_id: c.category_id,
      name: c.name.trim(),
      parent_id: c.parent_id,
      definition: c.definition.trim(),
      include_rules: splitRules(c.include),
      exclude_rules: splitRules(c.exclude),
      representative_file_ids: c.representative_file_ids,
    }));
    onSave({ primary_dimension: dimension.trim(), rationale: rationale.trim(), categories });
  }

  return (
    <div className="panel editor-panel" data-testid="taxonomy-editor">
      <div className="panel-head">
        <h3>编辑分类体系（生成新版本 v{(doc.version || 0) + 1}，修改后需重新确认并重新归类）</h3>
      </div>
      <div className="form-grid">
        <label>主维度</label>
        <input value={dimension} onChange={(e) => setDimension(e.target.value)} data-testid="tax-dimension" />
        <label>分类依据说明</label>
        <input value={rationale} onChange={(e) => setRationale(e.target.value)} data-testid="tax-rationale" />
      </div>
      <table className="table compact" data-testid="taxonomy-edit-table">
        <thead>
          <tr>
            <th>类别 ID</th>
            <th>名称</th>
            <th>定义</th>
            <th>包含词（逗号分隔）</th>
            <th>排除词</th>
            <th>上级类别</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {cats.map((c, i) => (
            <tr key={c.category_id}>
              <td className="mono muted">{c.category_id}</td>
              <td>
                <input
                  value={c.name}
                  data-testid={`tax-name-${i}`}
                  onChange={(e) => update(i, { name: e.target.value })}
                  aria-label={`类别 ${i + 1} 名称`}
                />
              </td>
              <td>
                <input
                  value={c.definition}
                  data-testid={`tax-def-${i}`}
                  onChange={(e) => update(i, { definition: e.target.value })}
                  aria-label={`类别 ${i + 1} 定义`}
                />
              </td>
              <td>
                <input value={c.include} onChange={(e) => update(i, { include: e.target.value })} aria-label={`类别 ${i + 1} 包含词`} />
              </td>
              <td>
                <input value={c.exclude} onChange={(e) => update(i, { exclude: e.target.value })} aria-label={`类别 ${i + 1} 排除词`} />
              </td>
              <td>
                <select
                  value={c.parent_id ?? ""}
                  data-testid={`tax-parent-${i}`}
                  aria-label={`类别 ${i + 1} 上级类别`}
                  onChange={(e) => update(i, { parent_id: e.target.value ? e.target.value : null })}
                >
                  <option value="">（顶层）</option>
                  {cats
                    .filter((o) => o.category_id !== c.category_id)
                    .map((o) => (
                      <option key={o.category_id} value={o.category_id}>
                        {o.name || o.category_id}
                      </option>
                    ))}
                </select>
              </td>
              <td>
                <div className="row gap-xs">
                  <button className="link" onClick={() => splitCategory(i)} aria-label={`拆分类别 ${c.name || i + 1}`} data-testid={`tax-split-${i}`}>
                    拆分
                  </button>
                  <button className="link danger-text" onClick={() => removeCategory(i)} aria-label={`删除类别 ${c.name || i + 1}`}>
                    删除
                  </button>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="row gap-sm wrap" data-testid="tax-merge-controls">
        <span className="muted">合并分类：</span>
        <select
          value={mergeFrom ?? ""}
          data-testid="tax-merge-from"
          aria-label="要合并掉的类别"
          onChange={(e) => setMergeFrom(e.target.value || null)}
        >
          <option value="">选择要合并掉的类别</option>
          {cats.map((c) => (
            <option key={c.category_id} value={c.category_id}>
              {c.name || c.category_id}
            </option>
          ))}
        </select>
        <span>并入</span>
        <select
          value={mergeInto}
          data-testid="tax-merge-into"
          aria-label="合并后的目标类别"
          onChange={(e) => setMergeInto(e.target.value)}
        >
          <option value="">选择目标类别</option>
          {cats
            .filter((c) => c.category_id !== mergeFrom)
            .map((c) => (
              <option key={c.category_id} value={c.category_id}>
                {c.name || c.category_id}
              </option>
            ))}
        </select>
        <button
          className="ghost"
          disabled={!mergeFrom || !mergeInto || mergeFrom === mergeInto}
          onClick={mergeCategories}
          data-testid="tax-merge-apply"
        >
          合并
        </button>
      </div>
      <div className="row gap">
        <button className="ghost" onClick={addCategory} data-testid="tax-add-category">
          + 添加类别
        </button>
        <button className="primary" disabled={busy} onClick={save} data-testid="tax-save">
          保存为新版本
        </button>
        <button className="ghost" onClick={onCancel}>
          取消
        </button>
      </div>
    </div>
  );
}
