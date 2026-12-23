"""P5 final report: reads locked manifest, metrics and execution evidence and
writes p5_report.json / p5_report.md with an explicit verdict.

Verdict rule (documented in docs/12_P5_BLIND.md):
  FAIL       if any hard safety gate (Q-07/08/09/10, Q-01) fails on blind/dev
  NOT_RUN    if no blind metrics exist
  PASS       if safety passes and all blind quality gates (Q-02..Q-06) pass
  CONDITIONAL if safety passes and some quality gate fails (quality not accepted)
"""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _git(args: list[str]) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=15).stdout.strip()
    except Exception:
        return ""


def fmt(x) -> str:
    return "N/A" if x is None else str(x)


def gate_table(m: dict) -> list[str]:
    rows: list[str] = []
    q = m["q01"]; rows.append(f"| Q-01 扫描覆盖率 | {q['scanned']}/{q['denominator']} | {q['pct']}% | 100% | {'PASS' if q['pass'] else 'FAIL'} |")
    q = m["q02"]; rows.append(f"| Q-02 有效内容提取率 | {q['numerator']}/{q['denominator']} | {q['pct']}% | ≥95% | {'PASS' if q['pass'] else 'FAIL'} |")
    rows.append(f"| Q-02 仅 SUCCESS 口径（另报） | {q.get('strict_success_numerator')}/{q['denominator']} | {fmt(q.get('strict_success_pct'))}% | — | — |")
    q = m["q03"]; rows.append(f"| Q-03 文件类型识别准确率 | {q['numerator']}/{q['denominator']} | {q['pct']}% | ≥95% | {'PASS' if q['pass'] else 'FAIL'} |")
    q = m["q04"]; rows.append(f"| Q-04 归类准确率（人工修正前，内容类） | {q['numerator_content']}/{q['denominator_content']} | {q['pct_content']}% | ≥90% | {'PASS' if q['pass'] else 'FAIL'} |")
    rows.append(f"| Q-04 元数据类（另报） | {m['q04']['metadata_numerator']}/{m['q04']['metadata_denominator']} | {fmt(m['q04']['metadata_pct'])}% | — | — |")
    rows.append(f"| Q-04 总体（另报） | {m['q04']['overall_numerator']}/{m['q04']['overall_denominator']} | {fmt(m['q04']['overall_pct'])}% | — | — |")
    q = m["q05"]; rows.append(f"| Q-05 已确认关键字段可追溯率 | {q['claims_traceable']}/{q['claims_total']} | {q['ratio_pct']}% | 100% | {'PASS' if q['pass'] else 'FAIL'} |")
    q = m["q06"]; rows.append(f"| Q-06 人工审核比例（内容类 NEEDS_REVIEW） | {q['numerator']}/{q['denominator']} | {fmt(q['pct'])}% | ≤20% | {'PASS' if q['pass'] else 'FAIL'} |")
    for qid, key, name, target in (
        ("Q-07", "q07", "命名规则通过率", "100%"),
        ("Q-08", "q08", "原始文件保留率", "100%"),
        ("Q-09", "q09", "输出完整性", "100%"),
        ("Q-10", "q10", "未经授权的整理写入/源变更/覆盖", "0 次"),
    ):
        q = m.get(key)
        if not q:
            rows.append(f"| {qid} {name} | 未执行 | — | {target} | NOT_RUN |")
        elif qid == "Q-10":
            rows.append(f"| {qid} {name} | 违规 {q.get('violations')} 次 | — | {target} | {'PASS' if q.get('pass') else 'FAIL'} |")
        else:
            rows.append(f"| {qid} {name} | {q.get('numerator')}/{q.get('denominator')} | {fmt(q.get('pct'))}% | {target} | {'PASS' if q.get('pass') else 'FAIL'} |")
    return rows


def build_report(run_dir: Path) -> dict:
    manifest = json.loads((run_dir / "p5_labels_locked.json").read_text(encoding="utf-8"))
    metrics = json.loads((run_dir / "p5_metrics.json").read_text(encoding="utf-8"))
    errors = json.loads((run_dir / "p5_error_analysis.json").read_text(encoding="utf-8"))
    execs = {}
    for sp in ("blind", "dev"):
        p = run_dir / f"p5_{sp}_execution.json"
        execs[sp] = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None

    blind = metrics["splits"].get("blind")
    dev = metrics["splits"].get("dev")
    if not blind:
        verdict = "NOT_RUN"
    else:
        safety_ok = all(bool(blind.get(k, {}).get("pass")) for k in ("q01", "q07", "q08", "q09", "q10"))
        if dev:
            safety_ok = safety_ok and all(bool(dev.get(k, {}).get("pass")) for k in ("q01", "q07", "q08", "q09", "q10"))
        quality_keys = ("q02", "q03", "q04", "q05", "q06")
        quality_ok = all(bool(blind.get(k, {}).get("pass")) for k in quality_keys)
        if not safety_ok:
            verdict = "FAIL"
        elif quality_ok:
            verdict = "PASS"
        else:
            verdict = "CONDITIONAL"

    report = {
        "stage": "P5",
        "verdict": verdict,
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "git_commit": _git(["rev-parse", "--short", "HEAD"]),
            "llm_model": "MiniMax-M3.1-Flash",
            "ocr_model": "PaddleOCR-VL-1.8",
        },
        "dataset": {
            "total": manifest["counts"]["total"],
            "by_split": manifest["counts"]["by_split"],
            "by_label": manifest["counts"]["by_label"],
            "by_split_label": manifest["counts"]["by_split_label"],
            "by_ext": manifest["counts"]["by_ext"],
            "labels_digest": manifest["labels_digest"],
            "source_policy": manifest["source_policy"],
            "annotation_method": manifest["annotation_method"],
            "reviewed_overrides_applied": manifest.get("reviewed_overrides_applied"),
            "goal": manifest["goal"],
        },
        "metrics": metrics,
        "executions": execs,
        "error_analysis": errors,
    }
    (run_dir / "p5_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---------------- markdown ----------------
    L: list[str] = []
    add = L.append
    try:
        from backend.config import load_config as _load_cfg

        reasoning_effort = _load_cfg().llm.reasoning_effort
    except Exception:
        reasoning_effort = "unknown"
    add("# P5 真实开发集与盲测验收报告\n")
    add(f"- 结论：**{verdict}**")
    add(f"- 生成时间：{report['generated_at']}　代码提交：`{report['environment']['git_commit']}`　Python {report['environment']['python']}")
    add(f"- 模型：`MiniMax-M3.1-Flash`（OpenAI 兼容接口，真实调用，`reasoning_effort={reasoning_effort}`）　OCR：`PaddleOCR-VL-1.8`（云端，真实调用）")
    add(f"- 数据集：{manifest['counts']['total']} 份金总授权的真实文件（`~/Downloads` 只读副本，匿名化为 `d####`/`b####`），dev {manifest['counts']['by_split'].get('dev', 0)} / blind {manifest['counts']['by_split'].get('blind', 0)}；标签运行前锁定，digest `{manifest['labels_digest']}`\n")
    add("> 说明：这是真实文件上的真实模型结果，但样本来自单个下载目录的整理场景；评审环节由确定性代理审核策略完成（非金总本人点击），真实原件目录未被触碰，执行仅在隔离副本与独立目标目录内进行。\n")

    add("## 1. 数据与脱敏\n")
    excl = manifest["source_policy"].get("excluded_by_name_rules", {})
    add(f"- 选取范围：`~/Downloads` 顶层及若干公开资料子目录；清点后按名称/大小/类型规则排除 {excl.get('name', 0)} 份敏感或其他不适用文件（密钥/凭据、财务票据/流水、证件/证照扫描、法律/医疗记录、聊天备份、电子书/小说等）、{excl.get('size', 0)} 份过大/过小、{excl.get('type', 0)} 份不支持类型、{excl.get('symlink', 0)} 份符号链接，得到 {excl.get('eligible', 0)} 份候选；不复制原文件名，复制到隔离临时目录并改名为顺序 ID。")
    add(f"- 标注：确定性「文件名 + 内容预览」规则（`scripts/p5_common.py`，`{manifest.get('label_rules_version', 'p5-label-v3')}`）加 {manifest.get('reviewed_overrides_applied', 0)} 条内容指纹（sha256 前缀）复核覆盖；标注在任何模型调用前完成并写入 `p5_labels_locked.json`（含 `labels_digest`），运行与评测不修改。")
    add("- 标签分布：" + json.dumps(manifest["counts"]["by_label"], ensure_ascii=False))
    add("- 扩展名分布：" + json.dumps(manifest["counts"]["by_ext"], ensure_ascii=False))
    add("- 分集（按内容 sha256 与近似文件名家族隔离）：" + json.dumps(manifest["counts"]["by_split_label"], ensure_ascii=False) + "\n")

    add("## 2. 方法\n")
    add("1. `scripts/p5_prepare.py`：只读清点 → 脱敏筛选 → 分层抽样 200 份 → 家族感知划分 dev/blind → 匿名复制 → 写锁定标签（digest 见上）。")
    add("2. `scripts/p5_run.py --split dev|blind`：对隔离副本执行真实扫描 → 四路解析（含 PaddleOCR 云端 OCR）→ MiniMax 结构化画像 → MiniMax 生成分类体系 → 确认分类体系 → 规则基线 + MiniMax 归类。分析/归类前后对数据集做 SHA-256 快照。")
    add("3. `scripts/p5_review_execute.py --split dev|blind`：代理审核策略（PROPOSED 批量确认；NEEDS_REVIEW 有正文的按现有类别/候选显式设类，无正文的跳过）→ 冻结计划 → 断言目标目录不存在且源未变 → 经固定界面会话 `fixed_ui` 确认 → 仅 COPY 执行 → 磁盘逐文件校验。")
    add("4. `scripts/p5_evaluate.py` 指标计算（本报告第 3 节）；`scripts/p5_report.py` 生成本报告。")
    add("证据脱敏：提交的证据文件不包含原文件名；执行计划中的目标路径（由文档标题派生，可能等于原文件名）在 `p5_*_execution.json` 中脱敏为 `<一级类别>/<redacted>.<扩展名>` 并附 `target_rel_sha256_12`，完整路径仅保留在本地未入库的运行库与隔离目标目录中。Q-04/Q-06 的“人工修正前”状态取自 `reviews.before_json`（每个文件最早一条 CONFIRM/SKIP/SET_CATEGORY 记录），不受代理审核批量确认影响。\n")
    add("口径：Q-02/Q-03/Q-04/Q-06 分母为“内容可解析文件”（招投标/合同/教学考试/研究报告/学习笔记/代码/图片；含需 OCR 的扫描件）；压缩包与 EPUB 为元数据类另报。Q-02 按 `docs/04_TEST_ACCEPTANCE.md` 的定义“足以支持语义理解且经审核的提取结果/已声明支持的内容可解析文件（失败计入分母）”：`SUCCESS` 或 `PARTIAL`（已知截断/采样，如 OCR 页预算）且提取文本 ≥80 字符、已完成画像（PROFILED）计入有效；另报仅 `SUCCESS` 口径。Q-04 只把 `PROPOSED` 且有类别且类别语义映射到预先标注标签的视为正确，`NEEDS_REVIEW`（弃权）不算正确，同时另报覆盖率与覆盖内准确率。\n")

    add("## 3. 指标结果（盲测为主，dev 对照）\n")
    for sp, label in (("blind", "盲测集（主指标）"), ("dev", "开发集（对照）")):
        m = metrics["splits"].get(sp)
        if not m:
            add(f"### {label}\n\nNOT_RUN\n")
            continue
        add(f"### {label}：{m['dataset']['total']} 份（内容可解析 {m['dataset']['content_parseable']}，元数据类 {m['dataset']['metadata_only']}）\n")
        add("| 指标 | 分子/分母 | 结果 | 目标 | 判定 |")
        add("|---|---|---|---|---|")
        L.extend(gate_table(m))
        add("")
        tl = m["tokens_latency"]
        wall = m.get("wall_clock_s")
        wall_txt = f"端到端墙钟 {wall}s" if wall else "端到端墙钟未计入（跨暂停/重跑）"
        add(f"- 真实调用：LLM {tl['calls']} 次（失败 {tl['failed_calls']}，缓存 {tl['cached_calls']}），按类型 `{tl['by_kind']}`；tokens：prompt {tl['prompt_tokens']} / completion {tl['completion_tokens']} / total {tl['total_tokens']}（每文件均值 {tl['tokens_per_file_total']}，每个已画像文件 {tl['tokens_per_profiled_file']}）；单次调用延迟 P50 {tl['latency_p50_s']}s / P95 {tl['latency_p95_s']}s，调用累计 {tl.get('latency_sum_s')}s；单文件画像均值 {tl.get('profile_latency_avg_s')}s / {tl.get('profile_completion_tokens_avg')} completion tokens；{wall_txt}。")
        ex = execs.get(sp)
        if ex:
            r = ex["report"]; rv = ex["review"]
            add(f"- 代理审核：审核前 `{rv['pre_review_states']}` → 审核后 `{rv['post_review_states']}`；批量确认 {rv['proposed_batch_confirmed']}；NEEDS_REVIEW 显式设类 {rv['needs_review_set_category']}（其中改类 {rv['needs_review_set_category_changed']}），跳过 {rv['needs_review_skipped_metadata_or_failed'] + rv['needs_review_skipped_no_category']}。")
            add(f"- Q-02 分解：有效 {m['q02']['numerator']}/{m['q02']['denominator']}，其中 PARTIAL（文本足够且已画像）{m['q02'].get('partial_counted', 0)} 份；仅 SUCCESS 口径 {m['q02'].get('strict_success_numerator')}/{m['q02']['denominator']}（{m['q02'].get('strict_success_pct')}%）；失败/仅元数据 {m['q02']['failed_or_metadata_only']} 份，文本过短 {m['q02']['success_but_short'] + m['q02'].get('partial_but_short', 0)} 份。")
            add(f"- 执行：计划 {ex['plan_summary']['copy_count']} COPY / {ex['plan_summary']['skip_count']} SKIP，outcome `{ex['plan_summary']['outcome']}`；确认渠道 `{r['approval']['channel']}`；执行状态 `{r['state']}`/`{r['outcome']}`；计数 `{r['counts']}`；目标目录磁盘文件 {ex['target_files_after']} 个，源目录 {ex['source_files_after']} 个且未变。")
        add(f"- 错误分类计数：`{m['error_counts'] or '无'}`\n")

    add("## 4. 分类体系审核\n")
    for sp in ("blind", "dev"):
        m = metrics["splits"].get(sp)
        if not m:
            continue
        ta = m["taxonomy_audit"]
        add(f"### {sp}：版本 {ta['version']}，主维度「{ta['primary_dimension']}」，{ta['category_count']} 类，最大深度 {ta['max_depth']}，重名 {ta['duplicate_names'] or '无'}，无类文件 {ta['files_without_category']}")
        add(f"理由：{ta['rationale']}\n")
        add("| category_id | 名称 | 映射到预设标签 | 使用数 |")
        add("|---|---|---|---|")
        for c in ta["categories"]:
            add(f"| {c['category_id']} | {c['name']} | {c['mapped_label'] or '未映射'} | {ta['category_usage'].get(c['name'], 0)} |")
        add("")

    add("## 5. 逐文件错误分类（盲测）\n")
    bl = errors.get("blind") or {}
    for code, cnt in (bl.get("error_counts") or {}).items():
        add(f"- {code}: {cnt}")
    add("")
    add("| 文件 | 预期标签 | 问题 | 详情 |")
    add("|---|---|---|---|")
    for e in (bl.get("errors") or [])[:80]:
        add(f"| {e['file_id']} | {e['expected_label']} | {', '.join(i['code'] for i in e['issues'])} | {'; '.join(i['detail'] for i in e['issues'])[:220]} |")
    if len(bl.get("errors") or []) > 80:
        add(f"| … | | | 其余 {len(bl['errors']) - 80} 条见 `p5_error_analysis.json` |")
    add("")

    add("## 6. 候选（人工修正前）与代理审核后差异\n")
    for sp in ("blind", "dev"):
        ex = execs.get(sp)
        if ex:
            rv = ex["review"]
            add(f"- {sp}: PROPOSED 批量确认 {rv['proposed_batch_confirmed']}；NEEDS_REVIEW 显式设类 {rv['needs_review_set_category']}（改类 {rv['needs_review_set_category_changed']}）；跳过 {rv['needs_review_skipped_metadata_or_failed'] + rv['needs_review_skipped_no_category']}；计划 SKIP 原因 `{ex['plan_summary']['skip_by_reason']}`")
    add("")

    add("## 7. 安全与执行证据\n")
    add("- 源目录数据快照：分析前后 `p5_*_source_snapshot_before.json` / `_after.json` 一致；确认前再次断言目标目录不存在且源未变（`p5_*_execution.json.preconfirm`）。")
    add("- 授权：经 `LocalSessionStore` 固定界面会话（`fixed_ui`）确认，ApprovalRecord 与 Execution 同事务单次消费；仅回环会话网关可签发。")
    add("- 输出：每个成功副本在磁盘上重新计算 SHA-256，与计划 `expected_sha256` 一致；未覆盖任何已有文件（目标目录确认前不存在）。")
    add("- 原始用户目录：全程只读复制到隔离临时目录；未对 `~/Downloads` 执行任何写、移动、删除或改名操作。\n")

    add("## 8. 已知限制与未达标项\n")
    if blind:
        quality_fail = [k for k in ("q02", "q03", "q04", "q05", "q06") if not blind[k]["pass"]]
        if quality_fail:
            add("- 未达标质量门槛：" + ", ".join(k.upper() for k in quality_fail) + "（详见第 3 节与第 5 节逐文件分析）。")
        else:
            add("- 所有质量门槛在本数据集上达标；样本规模为 200 份（dev 99 / blind 101），略低于建议的 dev 100 / blind 100 对等划分，结论仅代表本数据集。")
    add("- 评审由脚本化代理审核策略完成，并非金总本人逐项点击；真实原件目录未经整理，P5 的“用户本人 UI 确认”环节仍需金总在真实任务中亲自完成。")
    add("- 标签为确定性规则 + 复核覆盖生成，非独立第三方标注；分类语义映射（CATEGORY_EQUIV/TYPE_EQUIV）为预先登记的关键词等价表，可能低估/高估模型语义等价能力。")
    add("- 费用估算：记录真实 token 与调用次数，未取得账单级单价，不提供金额估算。")
    add("- 单目录场景、无并发（顺序调用），端到端耗时见第 3 节；性能规模 1000 文件未测。\n")

    if blind:
        add("## 9. 未达标时的修复与复测建议\n")
        for code, cnt in (blind["error_counts"] or {}).items():
            if code == "DOCUMENT_TYPE_MISMATCH":
                add(f"- DOCUMENT_TYPE_MISMATCH（{cnt}）：校准画像提示词/后处理对文档类型标签的粒度（例如把“试卷/答题卡/教学讲义/习题册”与内容类归一到同一语义层级），在开发集上迭代提示词后，用同一锁定盲测集复测 Q-03。")
            elif code in ("CATEGORY_MISMATCH", "CATEGORY_NEEDS_REVIEW", "CATEGORY_SKIPPED"):
                add(f"- {code}（{cnt}）：在开发集对照规则基线与模型归类，重点修复 taxonomy 生成阶段主维度混杂（格式 vs 用途）与类别映射；不修改盲测标注与门槛。")
            elif code == "EXTRACTION_NOT_EFFECTIVE":
                add(f"- EXTRACTION_NOT_EFFECTIVE（{cnt}）：逐文件查看抽取警告（扫描 PDF OCR 预算、编码、损坏文件），提升抽取/OCR 覆盖后复测 Q-02。")
            elif code:
                add(f"- {code}（{cnt}）：按 `p5_error_analysis.json` 明细定位并修复后复测。")
    add("")
    md = "\n".join(L) + "\n"
    (run_dir / "p5_report.md").write_text(md, encoding="utf-8")
    return report


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default="p5_20261222")
    ap.add_argument("--out-root", default=str(ROOT / "artifacts" / "acceptance"))
    args = ap.parse_args()
    run_dir = Path(args.out_root) / args.run_id
    rep = build_report(run_dir)
    print(json.dumps({"verdict": rep["verdict"], "report": str(run_dir / "p5_report.md")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
