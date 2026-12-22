import { useState } from "react";
import type { NamingPolicy } from "../types";

const TEMPLATE_LABELS: Record<string, string> = {
  document: "普通文档",
  contract: "合同",
  test_report: "检测报告",
  qualification: "企业资质",
  meeting_minutes: "会议纪要",
  original: "代码/压缩包/可执行/未知（原名优先）",
};

export default function NamingEditor({
  policy,
  fields,
  separators,
  busy,
  onCancel,
  onSave,
}: {
  policy: NamingPolicy;
  fields: string[];
  separators: string[];
  busy: boolean;
  onCancel: () => void;
  onSave: (payload: { templates: Record<string, string[]>; separator: string }) => void;
}) {
  const [separator, setSeparator] = useState(policy.separator);
  const [text, setText] = useState<Record<string, string>>(() => {
    const out: Record<string, string> = {};
    for (const [k, v] of Object.entries(policy.templates || {})) out[k] = (v || []).join(", ");
    return out;
  });

  function save() {
    const templates: Record<string, string[]> = {};
    for (const [k, v] of Object.entries(text)) {
      const parts = v
        .split(/[,，\n]/)
        .map((s) => s.trim())
        .filter(Boolean);
      if (parts.length) templates[k] = parts;
    }
    onSave({ templates, separator });
  }

  return (
    <div className="panel editor-panel" data-testid="naming-editor">
      <div className="panel-head">
        <h3>命名规则（生成新版本 v{policy.version + 1}；模板只能使用白名单字段，缺失字段自动省略）</h3>
      </div>
      <div className="hint">
        可用字段白名单：<code>{fields.join(" · ")}</code>（字段来自画像与证据，不编造；全部缺失时保留原名；扩展名始终保留）
      </div>
      <table className="table compact">
        <thead>
          <tr>
            <th>文件类型</th>
            <th>模板字段顺序（逗号分隔）</th>
          </tr>
        </thead>
        <tbody>
          {Object.keys(text).map((k) => (
            <tr key={k}>
              <td>{TEMPLATE_LABELS[k] || k}</td>
              <td>
                <input
                  value={text[k]}
                  data-testid={`naming-template-${k}`}
                  onChange={(e) => setText({ ...text, [k]: e.target.value })}
                  aria-label={`${k} 模板字段`}
                />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <div className="row gap">
        <label className="inline-label">
          分隔符
          <select value={separator} onChange={(e) => setSeparator(e.target.value)} data-testid="naming-separator">
            {separators.map((s) => (
              <option key={s} value={s}>
                {s === " " ? "空格" : s}
              </option>
            ))}
          </select>
        </label>
        <button className="primary" disabled={busy} onClick={save} data-testid="naming-save">
          保存命名规则
        </button>
        <button className="ghost" onClick={onCancel}>
          取消
        </button>
      </div>
    </div>
  );
}
