"""Generate the V1.1 old-vs-new filename comparison report from acceptance databases.

Read-only: never modifies any acceptance SQLite database or dataset.
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from pathlib import Path


SOURCES = [
    ("P5 dev 99", "artifacts/acceptance/v11_20261223_final/dev"),
    ("P5 blind 101", "artifacts/acceptance/v11_20261223_final/blind"),
    ("独立调优集 v1 (32)", "artifacts/acceptance/v11_independent_20261223_r3"),
    ("独立盲测集 v2 (32)", "artifacts/acceptance/v11_blind_v2_20261223"),
]


def load_rows(root: Path) -> list[dict]:
    db = root / "appdata" / "organizer.sqlite"
    metrics_path = root / "v11_regression_metrics.json"
    if not metrics_path.exists():
        metrics_path = root / "v11_independent_metrics.json"
    metrics = json.loads(metrics_path.read_text(encoding="utf-8"))
    execution_id = metrics["execution_id"]
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    query = """
        SELECT ei.seq, ei.source_rel, ei.target_rel, ei.operation, ei.skip_reason,
               ei.state, ei.expected_sha256, ei.actual_sha256,
               f.original_name, f.detected_type
        FROM execution_items ei
        LEFT JOIN files f ON f.id = ei.file_id
        WHERE ei.execution_id = ?
        ORDER BY ei.seq
    """
    rows = []
    for r in conn.execute(query, (execution_id,)):
        d = dict(r)
        original = d["original_name"] or Path(d["source_rel"]).name
        target = Path(d["target_rel"]).name if d["target_rel"] else ""
        d["original_name"] = original
        d["target_name"] = target
        d["renamed"] = bool(d["target_rel"]) and target != original
        rows.append(d)
    conn.close()
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    all_rows: list[dict] = []
    summary = []
    for label, rel in SOURCES:
        root = (Path.cwd() / rel).resolve()
        if not (root / "appdata" / "organizer.sqlite").exists():
            continue
        rows = load_rows(root)
        copied = sum(1 for r in rows if r["operation"] == "COPY")
        skipped = sum(1 for r in rows if r["operation"] == "SKIP")
        renamed = sum(1 for r in rows if r["operation"] == "COPY" and r["renamed"])
        kept = copied - renamed
        summary.append((label, len(rows), copied, skipped, renamed, kept))
        for r in rows:
            r["dataset"] = label
        all_rows.extend(rows)

    csv_path = out_dir / "name_comparison.csv"
    fields = ["dataset", "seq", "source_rel", "target_rel", "original_name",
              "target_name", "operation", "renamed", "skip_reason", "state",
              "detected_type", "expected_sha256", "actual_sha256"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(all_rows)

    lines = [
        "# V1.1 新旧文件名对比报告",
        "",
        "数据来源：四套验收数据库的 `execution_items` 与 `files` 表（只读），按冻结计划的实际 COPY/SKIP 映射导出。",
        "完整逐条明细见同目录 `name_comparison.csv`。",
        "",
        "## 汇总",
        "",
        "| 数据集 | 文件数 | COPY | SKIP | 重命名 | 保留原名 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for label, total, copied, skipped, renamed, kept in summary:
        lines.append(f"| {label} | {total} | {copied} | {skipped} | {renamed} | {kept} |")

    lines += [
        "",
        "## 代表性对比样本",
        "",
        "### 独立盲测集 v2（未参与调优，含 10 类场景）",
        "",
        "| 原始文件名 | 目标文件名 | 场景/说明 |",
        "|---|---|---|",
    ]
    v2 = [r for r in all_rows if r["dataset"].startswith("独立盲测集 v2")]
    by_source = {r["source_rel"]: r for r in v2}
    # Pick one from each scenario group by recognizable prefixes/patterns.
    picks = []
    for needle in ("2028-06-01", "2028-06-02", "2028-06-03", "dump_88", "q_09", "zz01", "tmp", "n_"):
        for r in v2:
            if needle in r["source_rel"] and r not in picks:
                picks.append(r)
                break
    for r in picks[:12]:
        lines.append(f"| `{r['original_name']}` | `{r['target_name'] or '—'}` | {r['operation']} / {r['state']} |")

    lines += [
        "",
        "### P5 dev 99（原始文件名已由 P5 脱敏为 d####）",
        "",
        "| 原始文件名 | 目标文件名 | 说明 |",
        "|---|---|---|",
    ]
    dev = [r for r in all_rows if r["dataset"].startswith("P5 dev")]
    for r in dev[:10]:
        lines.append(f"| `{r['original_name']}` | `{r['target_name'] or '—'}` | {r['operation']} / {r['state']} |")

    lines += [
        "",
        "## 口径说明",
        "",
        "- P5 dev/blind 的原始文件名在 P5 阶段已脱敏为 `d####`/`b####`，因此“保留原名”并不等于命名质量合格；",
        "  完整口径下 `key_token_retention` 与 `readability_proxy` 仍低于验收目标，详见主验收报告。",
        "- 独立盲测集 v2 使用全新实体与编号，不参与任何代码调优；其 9/9 指标通过，但为离线确定性 provider/OCR，",
        "  不能等同真实模型盲测。",
        "- 目标文件名为冻结计划中的实际输出名，扩展名与原件完全一致；COPY 执行后均校验 SHA-256。",
        "",
    ]
    (out_dir / "name_comparison_report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {csv_path} ({len(all_rows)} rows) and name_comparison_report.md")
    print("summary:", summary)


if __name__ == "__main__":
    main()
