"""P2 acceptance verification on a synthetic development set (real models).

Pipeline: real scan -> extract -> MiniMax profile -> normalized labels / candidate
clusters -> taxonomy (MiniMax) -> confirm -> rule-only classification -> model
classification -> review (batch confirm + explicit resolution) -> naming -> plan
draft preview. Also compares structured-feature clustering vs local hashing
embedding vs remote embedding (gated), and rule-only vs model-assisted
classification.

Writes artifacts/acceptance/<run_id>/ (p2_report.{json,md}, taxonomy.json,
decisions.json, naming_comparison.json, plan_preview.json, dataset_manifest.json).
Only synthetic fixtures are used; the source dataset is never modified and the
target directory is never created.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.classification.classify import classify_task, decisions_with_files  # noqa: E402
from backend.classification.clustering import ClusterInput, cluster_vectors  # noqa: E402
from backend.classification.errors import ClassificationError  # noqa: E402
from backend.classification.embeddings import (  # noqa: E402
    LocalHashingEmbedder,
    build_embedding_provider,
    embedding_text_redacted,
)
from backend.classification.features import profile_embedding_text  # noqa: E402
from backend.classification.metrics import pairwise_clustering_metrics, purity_metrics  # noqa: E402
from backend.classification.normalize import normalize_profile_labels  # noqa: E402
from backend.classification.review import batch_confirm, review_file, review_queue  # noqa: E402
from backend.classification.taxonomy import (  # noqa: E402
    build_collection_context,
    confirm_taxonomy,
    generate_taxonomy,
    validate_taxonomy_business,
    validate_taxonomy_schema,
)
from backend.config import load_config  # noqa: E402
from backend.domain.models import utc_now  # noqa: E402
from backend.naming.naming import format_date, split_name  # noqa: E402
from backend.naming.policy import ensure_naming_policy  # noqa: E402
from backend.pipeline.analyze import AnalyzeResult, analyze_task, create_task  # noqa: E402
from backend.planning.plan import (  # noqa: E402
    build_plan_draft,
    canonical_plan_digest,
    plan_preview,
    validate_plan_schema,
)
from backend.profiling.privacy import redact_text  # noqa: E402
from backend.storage import Store  # noqa: E402
from tests.p1.util import FIXTURES, snapshot_tree, write_file  # noqa: E402

MAIN_GROUPS = ("contract", "test_report", "meeting_minutes", "qualification", "procurement")

# Ordered keyword hints: category name -> truth group (first match wins).
CATEGORY_HINTS: list[tuple[str, tuple[str, ...]]] = [
    ("contract", ("合同", "协议")),
    ("test_report", ("检测", "检验", "质检", "测试")),
    ("qualification", ("资质", "许可", "执照", "证照", "认证")),
    ("meeting_minutes", ("会议", "纪要")),
    ("procurement", ("招标", "采购", "投标", "询价", "公告")),
]

SYNTHETIC_TEXT: dict[str, tuple[str, str]] = {
    "合同/维保服务合同.txt": (
        "contract",
        "维保服务合同\n合同编号：HT-2026-002\n甲方：北京星河科技有限公司\n乙方：上海明远医疗设备有限公司\n"
        "服务内容：彩色多普勒超声诊断仪年度维护保养，服务期限 2026-12-01 至 2027-11-30。\n合同金额：人民币 80,000 元。\n",
    ),
    "检测报告/超声诊断仪检测报告.txt": (
        "test_report",
        "产品检测报告\n检测编号：JC-2026-088\n产品名称：彩色多普勒超声诊断仪\n产品型号：XH-9000\n"
        "受检单位：上海明远医疗设备有限公司\n检测日期：2026-11-05\n检测结论：合格\n",
    ),
    "检测报告/监护仪检测报告.txt": (
        "test_report",
        "产品检测报告\n检测编号：JC-2026-101\n产品名称：便携式监护仪\n产品型号：PM-200\n"
        "受检单位：上海明远医疗设备有限公司\n检测日期：2026-11-18\n检测结论：合格\n",
    ),
    "会议纪要/周例会纪要.txt": (
        "meeting_minutes",
        "会议纪要\n时间：2026-12-08\n主题：医疗设备采购项目周例会\n"
        "参会：北京星河科技有限公司、上海明远医疗设备有限公司\n议定事项：确认到货计划与安装排期。\n",
    ),
    "资质/医疗器械经营许可证.txt": (
        "qualification",
        "医疗器械经营许可证\n许可证编号：京朝药监械经营许20260001号\n企业名称：上海明远医疗设备有限公司\n"
        "法定代表人：李明远\n住所：上海市浦东新区张江路 88 号\n经营范围：第二类、第三类医疗器械\n"
        "发证日期：2026-03-10\n有效期至：2031-03-09\n",
    ),
    "资质/营业执照.txt": (
        "qualification",
        "营业执照\n统一社会信用代码：91110108MA01ABCD2X\n名称：北京星河科技有限公司\n类型：有限责任公司\n"
        "法定代表人：王星河\n注册资本：人民币 1000 万元\n成立日期：2018-06-20\n住所：北京市海淀区中关村大街 1 号\n",
    ),
    "采购/招标公告.txt": (
        "procurement",
        "公开招标公告\n项目编号：CG-2026-025\n项目名称：医疗设备采购项目\n采购人：北京星河科技有限公司\n"
        "采购内容：彩色多普勒超声诊断仪 2 台、便携式监护仪 5 台\n预算金额：人民币 1,320,000 元\n",
    ),
}

FIXTURE_FILES: list[tuple[str, str, str]] = [
    ("合同/设备采购合同.docx", "contract_zh.docx", "contract"),
    ("合同/设备采购合同.pdf", "normal_zh.pdf", "contract"),
    ("重复/设备采购合同副本.docx", "contract_zh.docx", "contract"),
    ("会议纪要/项目启动会纪要.txt", "notes_zh.txt", "meeting_minutes"),
    ("扫描件/扫描合同.pdf", "scanned_zh.pdf", "contract"),
    ("旧版/legacy_zh.doc", "legacy_zh.doc", "contract"),
    ("归档/资料.zip", "archive.zip", "other"),
]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build_dataset(dataset: Path) -> list[dict]:
    if dataset.exists():
        shutil.rmtree(dataset)
    dataset.mkdir(parents=True)
    manifest: list[dict] = []
    for rel, fixture, truth in FIXTURE_FILES:
        dest = dataset / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(FIXTURES / fixture, dest)
        manifest.append({"relative_path": rel, "truth_group": truth, "origin": f"fixture:{fixture}", "sha256": _sha256(dest)})
    for rel, (truth, text) in SYNTHETIC_TEXT.items():
        dest = write_file(dataset, rel, text)
        manifest.append({"relative_path": rel, "truth_group": truth, "origin": "synthetic_text", "sha256": _sha256(dest)})
    real_docx = (FIXTURES / "contract_zh.docx").read_bytes()
    broken = write_file(dataset, "坏件/broken.docx", real_docx[: len(real_docx) // 2])
    manifest.append({"relative_path": "坏件/broken.docx", "truth_group": "broken", "origin": "truncated_fixture", "sha256": _sha256(broken)})
    blob = write_file(dataset, "未知/blob.xyz", bytes([0x80, 0x81, 0xFF, 0xFE, 0x00, 0x90, 0x8D] * 40))
    manifest.append({"relative_path": "未知/blob.xyz", "truth_group": "unknown", "origin": "synthetic_binary", "sha256": _sha256(blob)})
    app = write_file(dataset, "Demo.app/Contents/info.txt", "bundle inner")
    manifest.append({"relative_path": "Demo.app", "truth_group": "package", "origin": "synthetic_bundle", "sha256": _sha256(app)})
    target = dataset / "合同" / "设备采购合同.docx"
    os.symlink(target, dataset / "链接.txt")
    manifest.append({"relative_path": "链接.txt", "truth_group": "symlink", "origin": "symlink_to_contract", "sha256": None})
    manifest.sort(key=lambda m: m["relative_path"])
    return manifest


EXTRA_FILES: list[tuple[str, str, str]] = [
    ("坏件/broken.docx", "broken", "truncated_fixture"),
    ("未知/blob.xyz", "unknown", "synthetic_binary"),
    ("Demo.app", "package", "synthetic_bundle"),
    ("链接.txt", "symlink", "symlink_to_contract"),
]


def _manifest_from_disk(dataset: Path) -> list[dict]:
    """Recompute the manifest for an existing dataset without touching its files."""
    manifest: list[dict] = []
    for rel, fixture, truth in FIXTURE_FILES:
        manifest.append({"relative_path": rel, "truth_group": truth, "origin": f"fixture:{fixture}", "sha256": _sha256(dataset / rel)})
    for rel, (truth, _text) in SYNTHETIC_TEXT.items():
        manifest.append({"relative_path": rel, "truth_group": truth, "origin": "synthetic_text", "sha256": _sha256(dataset / rel)})
    for rel, truth, origin in EXTRA_FILES:
        p = dataset / rel
        if truth == "symlink":
            sha = None
        elif p.is_dir():
            sha = _sha256(p / "Contents" / "info.txt")
        else:
            sha = _sha256(p)
        manifest.append({"relative_path": rel, "truth_group": truth, "origin": origin, "sha256": sha})
    manifest.sort(key=lambda m: m["relative_path"])
    return manifest


def _truth_from_category_name(name: str) -> str | None:
    for group, keywords in CATEGORY_HINTS:
        if any(k in (name or "") for k in keywords):
            return group
    return None


def _category_map(taxonomy: dict) -> dict[str, dict]:
    return {c["category_id"]: c for c in taxonomy.get("categories", [])}


def _classification_metrics(
    rows: list[dict],
    *,
    truth_by_path: dict[str, str],
    denominator: list[str],
    cat_by_id: dict[str, dict],
) -> dict:
    by_path = {r["relative_path"]: r for r in rows}
    denom = [p for p in denominator if p in by_path]

    def mapped(decision: dict) -> str | None:
        cid = decision.get("category_id")
        if not cid or cid not in cat_by_id:
            return None
        return _truth_from_category_name(cat_by_id[cid].get("name", ""))

    suggested = 0
    proposed_correct = 0
    confirmed_correct = 0
    needs_review = 0
    skipped = 0
    per_file = []
    for p in sorted(set(denominator)):
        r = by_path.get(p)
        if r is None:
            continue
        g = mapped(r)
        ok = g is not None and g == truth_by_path.get(p)
        state = r["review_state"]
        if r.get("category_id"):
            suggested += 1
        if state == "PROPOSED" and ok:
            proposed_correct += 1
        if state == "USER_CONFIRMED" and ok:
            confirmed_correct += 1
        if state == "NEEDS_REVIEW":
            needs_review += 1
        if state == "SKIPPED":
            skipped += 1
        per_file.append(
            {
                "relative_path": p,
                "truth": truth_by_path.get(p),
                "category_id": r.get("category_id"),
                "category_name": cat_by_id.get(r.get("category_id"), {}).get("name") if r.get("category_id") else None,
                "mapped_group": g,
                "correct": bool(ok),
                "review_state": state,
                "source": r.get("source"),
                "review_reasons": r.get("review_reasons"),
                "evidence_refs": r.get("evidence_refs"),
            }
        )
    n = len(denom)
    return {
        "denominator": n,
        "suggested_coverage": round(suggested / n, 4) if n else None,
        "proposed_count": sum(1 for p in denom if by_path[p]["review_state"] == "PROPOSED"),
        "proposed_correct": proposed_correct,
        "auto_accuracy_before_review": round(proposed_correct / n, 4) if n else None,
        "needs_review_count": needs_review,
        "skipped_count": skipped,
        "confirmed_correct_after_review": confirmed_correct,
        "accuracy_after_review_all_denominator": round(confirmed_correct / n, 4) if n else None,
        "per_file": per_file,
    }


def _clusters_to_predicted(clusters: dict, *, min_size: int = 2) -> dict[str, str]:
    pred: dict[str, str] = {}
    for c in clusters.get("clusters", []):
        if c.get("size", 0) < min_size:
            continue
        for fid in c["member_file_ids"]:
            pred[fid] = c["cluster_id"]
    return pred


def _embedding_ablation(
    store: Store,
    cfg,
    task_id: str,
    truth: dict[str, str],
) -> dict:
    """Compare structured-feature clustering against local-hash and (gated) remote embeddings."""
    context = build_collection_context(store, cfg, task_id)
    items: list[ClusterInput] = []
    for f in context["files"]:
        if context["features"].get(f["id"]) is None and context["profiles"].get(f["id"]) is None:
            continue
        items.append(ClusterInput(file_id=f["id"], relative_path=f["relative_path"], features=context["features"].get(f["id"], {})))
    items.sort(key=lambda x: (x.relative_path, x.file_id))

    def score(clusters: dict) -> dict:
        pred = _clusters_to_predicted(clusters)
        truth_sub = {fid: truth[fid] for fid in pred if fid in truth}
        pred_sub = {fid: pred[fid] for fid in pred if fid in truth}
        return {
            "coverage": clusters.get("coverage"),
            "clusters": [
                {"cluster_id": c["cluster_id"], "size": c["size"], "members": c["member_file_ids"][:12]}
                for c in clusters.get("clusters", [])
            ],
            "isolated_count": len(clusters.get("isolated", [])),
            "pairwise": pairwise_clustering_metrics(pred_sub, truth_sub),
            "purity": purity_metrics(pred_sub, truth_sub),
        }

    structured = score(context["clusters"])

    texts = [profile_embedding_text((store.get_profile(it.file_id) or {}).get("profile"), None) for it in items]
    redacted_texts = embedding_text_redacted(texts, redact_text)
    local = LocalHashingEmbedder(dim=cfg.embedding.local_hash_dim)
    local_vecs = {it.file_id: vec for it, vec in zip(items, local.embed(redacted_texts))}
    local_clusters = cluster_vectors(
        items,
        local_vecs,
        threshold=cfg.classification.clustering_threshold,
        max_items=cfg.classification.max_clustering_items,
        method=f"{local.name}-cosine-average-v1",
    )
    local_eval = score(local_clusters)

    provider, reason = build_embedding_provider(
        cfg,
        remote_consent=store.has_consent(task_id, [cfg.embedding.consent_scope]),
    )
    remote_eval: dict
    if provider is None:
        remote_eval = {"status": "NOT_RUN", "reason": reason}
    else:  # pragma: no cover - only when the operator explicitly enables embeddings
        vecs_list = provider.embed(redacted_texts)
        remote_clusters = cluster_vectors(
            items,
            {it.file_id: vec for it, vec in zip(items, vecs_list)},
            threshold=cfg.classification.clustering_threshold,
            max_items=cfg.classification.max_clustering_items,
            method=f"{provider.name}-cosine-average-v1",
        )
        remote_eval = {"status": "RUN", "reason": reason, **score(remote_clusters), "calls": getattr(provider, "calls", None)}

    def f1_of(ev: dict) -> float:
        return float((ev.get("pairwise") or {}).get("pairwise_f1") or 0.0)

    decision = {
        "embedding_enabled_default": bool(cfg.embedding.enabled),
        "remote_reason": reason,
        "structured_pairwise_f1": f1_of(structured),
        "local_hash_pairwise_f1": f1_of(local_eval),
        "structured_purity_classified": (structured.get("purity") or {}).get("purity_accuracy_classified"),
        "local_hash_purity_classified": (local_eval.get("purity") or {}).get("purity_accuracy_classified"),
    }
    # Embedding is only justified by a clear pairwise-F1 gain over structured features.
    decision["decision"] = (
        "KEEP_EMBEDDING_DISABLED"
        if f1_of(local_eval) <= f1_of(structured) + 0.05
        else "REVIEW_EMBEDDING_GAIN"
    )
    return {
        "method_note": "truth = dev-set semantic group; evaluated on items placed in multi-item clusters; coverage reported separately",
        "structured": structured,
        "local_hash_embedding": local_eval,
        "remote_embedding": remote_eval,
        "decision": decision,
    }


def _llm_calls_since(store: Store, task_id: str, since: str) -> dict:
    """LLM calls logged by this invocation only (task DB may contain earlier attempts)."""
    rows = store.conn.execute(
        "SELECT kind, error, latency_s, prompt_tokens, completion_tokens, total_tokens, attempts, repaired "
        "FROM llm_calls WHERE task_id = ? AND created_at >= ? ORDER BY created_at",
        (task_id, since),
    ).fetchall()
    by_kind: dict[str, dict] = {}
    for r in rows:
        d = dict(r)
        agg = by_kind.setdefault(
            d["kind"],
            {"calls": 0, "ok": 0, "failed": 0, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "latency_s": []},
        )
        agg["calls"] += 1
        if d["error"]:
            agg["failed"] += 1
        else:
            agg["ok"] += 1
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            agg[k] += int(d.get(k) or 0)
        if d.get("latency_s"):
            agg["latency_s"].append(round(float(d["latency_s"]), 1))
    for agg in by_kind.values():
        lat = sorted(agg.pop("latency_s"))
        agg["latency_s_total"] = round(sum(lat), 1)
        agg["latency_s_max"] = lat[-1] if lat else None
    return {"since_utc": since, "by_kind": by_kind, "errors": [r["error"] for r in rows if r["error"]]}


def _tree_lines(taxonomy: dict) -> list[str]:
    cats = taxonomy.get("categories", [])
    children: dict[str | None, list[dict]] = {}
    ids = {c["category_id"] for c in cats}
    for c in cats:
        pid = c.get("parent_id")
        if pid not in ids:
            pid = None
        children.setdefault(pid, []).append(c)
    lines: list[str] = []

    def walk(pid: str | None, depth: int) -> None:
        for c in sorted(children.get(pid, []), key=lambda x: x["name"]):
            lines.append("  " * depth + f"- {c['name']} (`{c['category_id']}`)")
            walk(c["category_id"], depth + 1)

    walk(None, 0)
    return lines


def _check(checks: dict, name: str, ok: bool, detail: dict | None = None) -> None:
    entry = {"status": "PASS" if ok else "FAIL"}
    if detail:
        entry.update(detail)
    checks[name] = entry


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-id", default="p2_20261222")
    ap.add_argument("--provider", choices=["live", "fake"], default="live", help="fake = offline structural dry-run only")
    ap.add_argument("--resume", action="store_true", help="reuse an existing REVIEW_READY task from tmp/data")
    args = ap.parse_args()
    fake_provider = None
    if args.provider == "fake":
        from tests.p2.util import FakeP2Provider

        fake_provider = FakeP2Provider()

    out_dir = ROOT / "artifacts" / "acceptance" / args.run_id
    tmp_dir = out_dir / "tmp"
    out_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    data_dir = tmp_dir / "data"
    dataset = tmp_dir / "dataset"

    resume_task_id = None
    if args.resume and (data_dir / "organizer.sqlite").exists():
        probe = Store(data_dir / "organizer.sqlite")
        row = probe.conn.execute(
            "SELECT id FROM tasks WHERE state = 'REVIEW_READY' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        probe.close()
        if row is not None:
            resume_task_id = row["id"]

    if resume_task_id is None:
        if data_dir.exists():
            shutil.rmtree(data_dir)
        manifest = _build_dataset(dataset)
    else:
        manifest = _manifest_from_disk(dataset)
    truth_by_path = {m["relative_path"]: m["truth_group"] for m in manifest}

    cfg = load_config()
    cfg.data_dir = data_dir
    if args.provider == "live":
        # Taxonomy calls on 15 profiles took 110-130 s in testing; keep generous headroom.
        cfg.llm.timeout_s = max(float(cfg.llm.timeout_s), 240.0)
    store = Store(cfg.db_path)
    run_started_at = utc_now()

    def log(msg: str) -> None:
        print(f"[p2_verify] {msg}", file=sys.stderr, flush=True)

    report: dict = {
        "run_id": args.run_id,
        "stage": "P2",
        "model": cfg.llm.model,
        "base_url": cfg.llm.base_url,
        "config": {
            "classification": cfg.classification.__dict__,
            "embedding": {**cfg.embedding.__dict__},
            "naming": cfg.naming.__dict__,
            "llm_timeout_s": cfg.llm.timeout_s,
        },
        "resumed_existing_analysis": bool(resume_task_id),
        "git_commit": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip() or None,
        "dataset": {"files": manifest, "count": len(manifest)},
        "checks": {},
    }
    checks = report["checks"]

    before = snapshot_tree(dataset)
    siblings_before = sorted(p.name for p in tmp_dir.iterdir())

    # ---------------- 1. real analysis ----------------
    if resume_task_id is not None:
        task_id = resume_task_id
        log(f"resuming existing REVIEW_READY task {task_id}")
        task = store.get_task(task_id)
        an = AnalyzeResult(task_id=task["id"], state=task["state"], counts=store.task_counts(task_id))
    else:
        log("creating task and running real analysis (MiniMax profiling + PaddleOCR-VL)...")
        task = create_task(
            store,
            cfg,
            dataset,
            goal="按文档类型整理医疗设备采购项目资料（合同、检测报告、会议纪要、资质证照、采购公告等）",
            consent_remote=False,
        )
        task_id = task["id"]
        an = analyze_task(store, cfg, task_id, provider=fake_provider, consent_remote=True)
    by_status = dict(an.counts.get("by_status", {}))
    _check(
        checks,
        "analysis_ready",
        an.state == "REVIEW_READY" and by_status.get("PROFILED", 0) >= 13 and by_status.get("ERROR", 0) >= 1
        and by_status.get("SKIPPED", 0) >= 1 and by_status.get("EXCLUDED", 0) >= 1,
        {"state": an.state, "by_status": by_status, "counts": an.counts},
    )
    log(f"analysis state={an.state} by_status={by_status}")

    # ---------------- 2. taxonomy generation & confirmation ----------------
    log("generating taxonomy with real model...")
    gen = None
    taxonomy_attempts = 0
    for taxonomy_attempts in range(1, 3):
        try:
            gen = generate_taxonomy(store, cfg, task_id, provider=fake_provider)
            break
        except ClassificationError as exc:
            log(f"taxonomy attempt {taxonomy_attempts} failed: {exc.code}")
            if args.provider != "live" or taxonomy_attempts >= 2:
                raise
    report["taxonomy_generation_attempts"] = taxonomy_attempts
    taxonomy_row = gen["taxonomy"]
    taxonomy = taxonomy_row["taxonomy"]
    file_ids = {f["id"] for f in store.list_files(task_id)}
    schema_errors = validate_taxonomy_schema(taxonomy)
    business_errors = validate_taxonomy_business(
        taxonomy,
        file_ids=file_ids,
        max_depth=cfg.classification.max_taxonomy_depth,
        max_categories=cfg.classification.max_taxonomy_categories,
    )
    log(f"taxonomy version={taxonomy_row['version']} categories={len(taxonomy.get('categories', []))}")

    cur_rev = store.get_task(task_id)["revision"]
    conf = confirm_taxonomy(store, cfg, task_id, expected_revision=cur_rev, version=taxonomy_row["version"])
    cur_rev2 = store.get_task(task_id)["revision"]
    conf_again = confirm_taxonomy(store, cfg, task_id, expected_revision=cur_rev2, version=taxonomy_row["version"])
    rev_after_again = store.get_task(task_id)["revision"]
    taxonomy_status = store.get_taxonomy(taxonomy_row["id"])["status"]
    _check(
        checks,
        "taxonomy_contract",
        not schema_errors
        and not business_errors
        and len(taxonomy.get("categories", [])) >= 2
        and taxonomy_row["status"] == "DRAFT"
        and set(taxonomy.get("unresolved_file_ids", [])) <= file_ids,
        {
            "version": taxonomy_row["version"],
            "categories": len(taxonomy.get("categories", [])),
            "primary_dimension": taxonomy.get("primary_dimension"),
            "schema_errors": schema_errors,
            "business_errors": business_errors,
            "corrections": gen.get("corrections"),
            "model": taxonomy_row.get("model"),
            "prompt_version": taxonomy_row.get("prompt_version"),
            "phase": store.get_task(task_id).get("phase"),
            "unresolved_file_ids": taxonomy.get("unresolved_file_ids"),
            "validation_warnings": (taxonomy_row.get("validation") or {}).get("warnings"),
        },
    )
    _check(
        checks,
        "taxonomy_confirm_idempotent",
        taxonomy_status == "CONFIRMED" and conf_again.get("already_confirmed") is True and rev_after_again == cur_rev2,
        {"taxonomy_status": taxonomy_status, "revision_after_confirm": cur_rev, "already_confirmed_second": conf_again.get("already_confirmed")},
    )

    # ---------------- 3. label normalization + clustering coverage ----------------
    context = build_collection_context(store, cfg, task_id)
    files = store.list_files(task_id)
    labels_out = {f["relative_path"]: context["labels"][f["id"]].to_dict() for f in files if f["id"] in context["labels"]}
    label_changes = 0
    for f in files:
        prof_row = context["profiles"].get(f["id"])
        if not prof_row:
            continue
        raw = prof_row["profile"]
        norm = context["labels"][f["id"]]
        raw_dt = (raw.get("document_type") or "").strip()
        if raw_dt and norm.document_type and raw_dt != norm.document_type:
            label_changes += 1
        raw_topics = [str(t).strip() for t in (raw.get("topics") or [])]
        if raw_topics and sorted(raw_topics) != sorted(norm.topics):
            label_changes += 1
    cov = context["clusters"]["coverage"]
    _check(
        checks,
        "labels_and_clusters_cover_all",
        cov.get("total") == len(context["profiled_file_ids"])
        and cov.get("in_clusters", 0) + cov.get("isolated", 0) + cov.get("unclustered", 0) == cov.get("total")
        and cov.get("total", 0) >= 13,
        {
            "clustering_method": context["clusters"]["method"],
            "coverage": cov,
            "cluster_count": len(context["clusters"]["clusters"]),
            "label_normalization_changes": label_changes,
            "profiled_files": len(context["profiled_file_ids"]),
            "unavailable_files": len(context["unavailable_file_ids"]),
        },
    )
    report["labels"] = labels_out
    report["clusters"] = {
        "method": context["clusters"]["method"],
        "params": context["clusters"]["params"],
        "coverage": cov,
        "clusters": [
            {
                "cluster_id": c["cluster_id"],
                "size": c["size"],
                "members": [next(f["relative_path"] for f in files if f["id"] == fid) for fid in c["member_file_ids"]],
                "label_hints": c.get("label_hints"),
            }
            for c in context["clusters"]["clusters"]
        ],
        "isolated": [x["relative_path"] for x in context["clusters"]["isolated"]],
        "unclustered": [x["relative_path"] for x in context["clusters"]["unclustered"]],
    }

    # ---------------- 4. classification: rule-only vs model-assisted ----------------
    log("classifying (rule-only run)...")
    rule_run = classify_task(store, cfg, task_id, use_model=False, provider=fake_provider)
    rule_rows = decisions_with_files(store, task_id)
    cat_by_id = _category_map(taxonomy)

    def _basis_of(f: dict) -> str | None:
        row = store.get_profile(f["id"])
        return row["profile"].get("basis") if row else None

    # Q-04 style main metric denominator: content-parseable files only. Metadata-only
    # profiles (basis=METADATA) are reported separately in error_analysis.
    denominator = [
        f["relative_path"]
        for f in files
        if truth_by_path.get(f["relative_path"]) in MAIN_GROUPS
        and f["status"] == "PROFILED"
        and _basis_of(f) != "METADATA"
    ]
    metadata_only_main = [
        f["relative_path"]
        for f in files
        if truth_by_path.get(f["relative_path"]) in MAIN_GROUPS and f["status"] == "PROFILED" and _basis_of(f) == "METADATA"
    ]
    rule_metrics = _classification_metrics(
        rule_rows, truth_by_path=truth_by_path, denominator=denominator, cat_by_id=cat_by_id
    )

    log("classifying (model-assisted run)...")
    model_run = classify_task(store, cfg, task_id, use_model=True, force=True, provider=fake_provider)
    model_rows = decisions_with_files(store, task_id)
    model_metrics = _classification_metrics(
        model_rows, truth_by_path=truth_by_path, denominator=denominator, cat_by_id=cat_by_id
    )
    report["classification_ablation"] = {
        "denominator_note": "content-parseable files only (status PROFILED and profile basis != METADATA) whose truth group is one of the five main groups",
        "denominator": sorted(set(denominator)),
        "metadata_only_main_group_files_reported_separately": sorted(metadata_only_main),
        "rule_only": {**rule_metrics, "run": rule_run.get("counts"), "run_stats": rule_run.get("run"), "llm": rule_run.get("llm")},
        "model_assisted": {**model_metrics, "run": model_run.get("counts"), "run_stats": model_run.get("run"), "llm": model_run.get("llm")},
    }

    rows_by_path = {r["relative_path"]: r for r in model_rows}
    cat_ids = set(cat_by_id)
    decision_contract_ok = (
        len(model_rows) == len(files)
        and all(r["category_id"] is None or r["category_id"] in cat_ids for r in model_rows)
        and rows_by_path.get("坏件/broken.docx", {}).get("review_state") == "NEEDS_REVIEW"
        and "PARSE_FAILED" in (rows_by_path.get("坏件/broken.docx", {}).get("review_reasons") or [])
        and rows_by_path.get("Demo.app", {}).get("review_state") == "SKIPPED"
        and rows_by_path.get("链接.txt", {}).get("review_state") == "SKIPPED"
    )
    _check(
        checks,
        "decision_contract_all_files",
        decision_contract_ok,
        {
            "decisions": len(model_rows),
            "scanned_files": len(files),
            "by_review_state": model_run["counts"].get("by_review_state"),
            "by_source": model_run["counts"].get("by_source"),
            "run": model_run.get("run"),
        },
    )
    log(f"model classification counts={model_run['counts']}")

    # ---------------- 5. review: batch confirm + explicit resolution ----------------
    queue_before = review_queue(store, task_id)
    proposed_ids = [r["file_id"] for r in model_rows if r["review_state"] == "PROPOSED"]
    rev = store.get_task(task_id)["revision"]
    batch_res = batch_confirm(store, cfg, task_id, proposed_ids, expected_revision=rev) if proposed_ids else None
    resolution_log: list[dict] = []
    fallback_cat = None
    for c in taxonomy.get("categories", []):
        if any(k in (c.get("name") or "") for k in ("其他", "其它", "未分类", "待定")):
            fallback_cat = c["category_id"]
            break
    if fallback_cat is None and taxonomy.get("categories"):
        fallback_cat = taxonomy["categories"][0]["category_id"]

    def _valid_sha(sha: str | None) -> bool:
        return bool(sha) and bool(re.fullmatch(r"[0-9a-f]{64}", sha))

    files_by_id = {f["id"]: f for f in store.list_files(task_id)}
    exceptions = [r for r in decisions_with_files(store, task_id) if r["review_state"] == "NEEDS_REVIEW"]
    explicit_category_done = False
    content_exceptions_needing_choice = 0
    for r in exceptions:
        f = files_by_id[r["file_id"]]
        rev = store.get_task(task_id)["revision"]
        prof_row = store.get_profile(f["id"])
        basis = (prof_row or {}).get("profile", {}).get("basis") if prof_row else None
        target_cat = None
        if r.get("category_id") in cat_ids:
            target_cat = r["category_id"]
        elif isinstance(r.get("candidates"), list) and r["candidates"]:
            top = r["candidates"][0]
            cid = top.get("category_id") if isinstance(top, dict) else None
            if cid in cat_ids:
                target_cat = cid
        if target_cat is None:
            target_cat = fallback_cat
        content_exception = f["status"] != "ERROR" and basis != "METADATA" and _valid_sha(f.get("sha256"))
        if content_exception and target_cat:
            content_exceptions_needing_choice += 1
        if content_exception and target_cat:
            # Explicit human-style resolution: accept the suggested/candidate category for
            # content-bearing exceptions instead of guessing or silently dropping them.
            review_file(
                store, cfg, task_id, r["file_id"], expected_revision=rev, action="set_category", category_id=target_cat
            )
            explicit_category_done = True
            resolution_log.append(
                {
                    "relative_path": r["relative_path"],
                    "resolution": "set_category",
                    "category_id": target_cat,
                    "previous_category_id": r.get("category_id"),
                    "review_reasons": r.get("review_reasons"),
                }
            )
        else:
            # Failed / metadata-only objects (basis=METADATA) have no reliable content evidence: skip explicitly.
            review_file(store, cfg, task_id, r["file_id"], expected_revision=rev, action="skip")
            resolution_log.append(
                {
                    "relative_path": r["relative_path"],
                    "resolution": "skip",
                    "basis": basis,
                    "file_status": f["status"],
                    "review_reasons": r.get("review_reasons"),
                }
            )

    rows_after_review = decisions_with_files(store, task_id)
    state_by_id = {r["file_id"]: r["review_state"] for r in rows_after_review}
    after_metrics = _classification_metrics(
        rows_after_review, truth_by_path=truth_by_path, denominator=denominator, cat_by_id=cat_by_id
    )
    final_states: dict[str, int] = {}
    for r in rows_after_review:
        final_states[r["review_state"]] = final_states.get(r["review_state"], 0) + 1
    reviews_log = store.list_reviews(task_id)
    _check(
        checks,
        "review_batch_and_exceptions",
        (batch_res is None or batch_res["confirmed"] == len(proposed_ids))
        and all(s in ("USER_CONFIRMED", "SKIPPED") for s in final_states)
        and (explicit_category_done or content_exceptions_needing_choice == 0)
        and len(resolution_log) == len(exceptions),
        {
            "proposed_before": len(proposed_ids),
            "batch_result": batch_res,
            "exceptions_before": len(exceptions),
            "content_exceptions_needing_explicit_choice": content_exceptions_needing_choice,
            "explicit_set_category_used": explicit_category_done,
            "resolution_log": resolution_log,
            "final_states": final_states,
            "reviews_logged": len(reviews_log),
            "review_queue_before": {
                "count": len(queue_before) if isinstance(queue_before, list) else queue_before,
            },
        },
    )
    report["review"] = {
        "queue_before": queue_before if isinstance(queue_before, dict) else {"items": len(queue_before)},
        "batch_confirm": batch_res,
        "explicit_resolutions": resolution_log,
        "final_by_review_state": final_states,
        "audit_reviews": [
            {k: r.get(k) for k in ("id", "action", "subject_id", "actor", "revision", "timestamp")}
            for r in reviews_log
        ],
        "accuracy_after_review": {
            k: after_metrics[k]
            for k in ("denominator", "confirmed_correct_after_review", "accuracy_after_review_all_denominator")
        },
    }
    report["classification_ablation"]["model_assisted_after_review"] = after_metrics

    # ---------------- 6. naming + plan draft ----------------
    log("building naming and plan draft preview...")
    policy = ensure_naming_policy(store, cfg, task_id)
    out = build_plan_draft(store, cfg, task_id)
    plan = out["plan"]
    preview = out["preview"]
    schema_plan_errors = validate_plan_schema(plan)
    digest_recomputed = canonical_plan_digest(plan)

    copy_entries = [e for e in plan["entries"] if e["operation"] == "COPY"]
    illegal = set('/\\:*?"<>|')
    naming_issues: list[dict] = []
    target_keys: dict[str, str] = {}
    profiles_by_id = {f["id"]: store.get_profile(f["id"]) for f in files}
    name_cmp: list[dict] = []
    for e in plan["entries"]:
        fid = e["file_id"]
        f = files_by_id[fid]
        nm = preview["names"].get(fid) or {}
        if e["operation"] != "COPY":
            name_cmp.append(
                {
                    "source_rel": e["source_rel"],
                    "original_name": f["original_name"],
                    "operation": "SKIP",
                    "skip_reason": e.get("skip_reason"),
                    "review_state": state_by_id.get(fid),
                }
            )
            continue
        folder, _, fname = e["target_rel"].rpartition("/")
        stem_src, ext_src = split_name(f["original_name"])
        stem_dst, ext_dst = split_name(fname)
        problems: list[str] = []
        if ext_src.casefold() != ext_dst.casefold():
            problems.append("extension_changed")
        if any(ch in illegal or ord(ch) < 32 for ch in fname):
            problems.append("illegal_character")
        if not fname or fname.strip(" .") == "" or fname in (".", ".."):
            problems.append("empty_or_reserved_name")
        if len(fname) > cfg.naming.max_component_length:
            problems.append("component_too_long")
        if len(e["target_rel"]) > cfg.naming.max_path_length:
            problems.append("path_too_long")
        if any(part in ("", ".", "..") for part in e["target_rel"].split("/")):
            problems.append("bad_path_component")
        key = e["target_rel"].casefold()
        if key in target_keys:
            problems.append("duplicate_target_path")
        target_keys[key] = fid
        prof_row = profiles_by_id.get(fid)
        if prof_row and "date" in (nm.get("fields_used") or []):
            d = prof_row["profile"].get("dates") or {}
            allowed_dates = {format_date(d.get("signed_date")), format_date(d.get("issue_date"))} - {None}
            if not any(dt and dt in fname for dt in allowed_dates):
                problems.append("date_not_from_profile")
        for p in problems:
            naming_issues.append({"source_rel": e["source_rel"], "target_rel": e["target_rel"], "problem": p})
        name_cmp.append(
            {
                "source_rel": e["source_rel"],
                "original_name": f["original_name"],
                "category_id": e.get("category_id"),
                "review_state": state_by_id.get(fid),
                "category_path": folder,
                "operation": "COPY",
                "template": nm.get("template"),
                "fields_used": nm.get("fields_used"),
                "fallback": nm.get("fallback"),
                "override": nm.get("override"),
                "collision": nm.get("collision"),
                "renamed": nm.get("renamed"),
                "target_rel": e["target_rel"],
                "extension_preserved": ext_src.casefold() == ext_dst.casefold(),
            }
        )

    pv = plan_preview(store, plan["plan_id"])
    after = snapshot_tree(dataset)
    siblings_after = sorted(p.name for p in tmp_dir.iterdir())

    # CLI analysis-only smoke: plan-show must succeed and never write
    cli_conf = tmp_dir / "cli_config.toml"
    cli_conf.write_text(
        f'[app]\ndata_dir = "{data_dir}"\ncredentials_path = "{cfg.credentials_path}"\n', encoding="utf-8"
    )
    cli = subprocess.run(
        [sys.executable, "-m", "backend.cli.main", "--config", str(cli_conf), "plan-show", "--plan-id", plan["plan_id"], "--json"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    cli_json_ok = False
    cli_payload: dict = {}
    try:
        cli_payload = json.loads(cli.stdout)
        cli_json_ok = cli.returncode == 0 and cli_payload.get("digest") == plan["digest"]
    except Exception:  # noqa: BLE001
        cli_json_ok = False

    expected_outcome = "PARTIAL" if preview.get("has_failed_sources") else "ALL_COPY"
    _check(
        checks,
        "naming_and_plan_draft",
        not schema_plan_errors
        and digest_recomputed == plan["digest"]
        and plan["validation_status"] == "DRAFT"
        and preview["pending_review"] == 0
        and preview["name_conflicts"] == 0
        and not naming_issues
        and len(plan["entries"]) == len(files)
        and len(copy_entries) == preview["copy_count"]
        and preview["copy_count"] >= 10
        and preview["outcome"] == expected_outcome
        and pv["stale"] is False
        and pv["is_latest_plan"] is True,
        {
            "plan_id": plan["plan_id"],
            "digest": plan["digest"],
            "validation_status": plan["validation_status"],
            "outcome": preview["outcome"],
            "expected_outcome": expected_outcome,
            "files_total": preview["files_total"],
            "copy_count": preview["copy_count"],
            "skip_count": preview["skip_count"],
            "skip_by_reason": preview["skip_by_reason"],
            "bytes_to_copy": preview["bytes_to_copy"],
            "pending_review": preview["pending_review"],
            "name_conflicts": preview["name_conflicts"],
            "schema_errors": schema_plan_errors,
            "naming_issues": naming_issues,
            "naming_version": policy["version"],
            "stale": pv["stale"],
        },
    )
    _check(
        checks,
        "preview_read_only_no_side_effects",
        before == after
        and siblings_before == siblings_after
        and not os.path.lexists(plan["target_root"])
        and preview["target_exists"] is False
        and cli_json_ok,
        {
            "source_unchanged": before == after,
            "siblings_unchanged": siblings_before == siblings_after,
            "target_root": plan["target_root"],
            "target_exists": os.path.lexists(plan["target_root"]),
            "cli_plan_show_rc": cli.returncode,
            "cli_digest_match": cli_json_ok,
        },
    )

    # ---------------- 7. embedding ablation & decision ----------------
    log("evaluating clustering ablations (structured vs local hashing vs remote gate)...")
    truth_ids = {
        f["id"]: truth_by_path[f["relative_path"]]
        for f in files
        if truth_by_path.get(f["relative_path"]) in MAIN_GROUPS and f["status"] == "PROFILED"
    }
    ablation = _embedding_ablation(store, cfg, task_id, truth_ids)
    _check(
        checks,
        "embedding_gate_default_disabled",
        cfg.embedding.enabled is False and ablation["remote_embedding"].get("reason") == "EMBEDDING_DISABLED",
        {
            "enabled": cfg.embedding.enabled,
            "remote_status": ablation["remote_embedding"],
            "decision": ablation["decision"],
        },
    )

    report["taxonomy"] = {k: v for k, v in taxonomy_row.items() if k != "taxonomy"}
    report["taxonomy"]["taxonomy"] = taxonomy
    report["taxonomy_tree"] = _tree_lines(taxonomy)
    report["naming"] = {
        "policy": {k: policy.get(k) for k in ("version", "templates", "separator", "fallback_rules", "limits")},
        "comparison": name_cmp,
        "issues": naming_issues,
    }
    report["plan_preview"] = {k: v for k, v in preview.items() if k != "entries"}
    report["plan_entries"] = [
        {
            **{k: e.get(k) for k in ("file_id", "source_rel", "operation", "target_rel", "size", "expected_sha256", "skip_reason", "category_id", "review_state")},
        }
        for e in plan["entries"]
    ]
    report["decisions"] = [
        {
            k: r.get(k)
            for k in (
                "file_id", "relative_path", "original_name", "file_status", "kind", "category_id",
                "review_state", "needs_review", "review_reasons", "candidates", "evidence_refs",
                "rationale", "source", "server_fields", "model", "prompt_version",
            )
        }
        for r in rows_after_review
    ]
    report["embedding_ablation"] = ablation
    report["error_analysis"] = {
        "file_status": {f["relative_path"]: {"status": f["status"], "error": f["error"], "skip_reason": f.get("skip_reason")} for f in files if f["status"] != "PROFILED"},
        "metadata_only_or_unknown_profiles": [
            {
                "relative_path": f["relative_path"],
                "basis": (profiles_by_id[f["id"]]["profile"].get("basis") if profiles_by_id.get(f["id"]) else None),
                "extraction_method": (store.get_extraction(f["id"]) or {}).get("extraction_method"),
                "extraction_status": (store.get_extraction(f["id"]) or {}).get("extraction_status"),
            }
            for f in files
            if profiles_by_id.get(f["id"]) and (profiles_by_id[f["id"]]["profile"].get("basis") == "METADATA")
        ],
        "needs_review_before_resolution": [
            {"relative_path": r["relative_path"], "review_reasons": r["review_reasons"], "category_id": r["category_id"]}
            for r in model_rows
            if r["review_state"] == "NEEDS_REVIEW"
        ],
        "model_failures": [
            {"relative_path": r["relative_path"], "reasons": [x for x in (r["review_reasons"] or []) if x.startswith("MODEL_FAILED")]}
            for r in model_rows
            if any(x.startswith("MODEL_FAILED") for x in (r["review_reasons"] or []))
        ],
        "dropped_evidence_refs": [
            {"relative_path": r["relative_path"], "server_fields": r.get("server_fields")}
            for r in model_rows
            if (r.get("server_fields") or {}).get("dropped_evidence_refs")
        ],
        "rule_vs_model_disagreement": [
            {
                "relative_path": rr["relative_path"],
                "rule_category": rr["category_id"],
                "rule_state": rr["review_state"],
                "model_category": rows_by_path[rr["relative_path"]]["category_id"],
                "model_state": rows_by_path[rr["relative_path"]]["review_state"],
            }
            for rr in rule_rows
            if rr["relative_path"] in rows_by_path
            and (rr["category_id"] != rows_by_path[rr["relative_path"]]["category_id"] or rr["review_state"] != rows_by_path[rr["relative_path"]]["review_state"])
        ],
        "llm_summary": {"this_invocation": _llm_calls_since(store, task_id, run_started_at)},
        "taxonomy_generation_attempts_this_invocation": report.get("taxonomy_generation_attempts"),
    }
    report["status"] = "PASS" if all(c["status"] == "PASS" for c in checks.values()) else "FAIL"
    report["summary"] = {k: v["status"] for k, v in checks.items()}

    # ---------------- 8. artifacts ----------------
    (out_dir / "dataset_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "taxonomy.json").write_text(json.dumps({**report["taxonomy"], "tree": report["taxonomy_tree"]}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "decisions.json").write_text(json.dumps(report["decisions"], ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "naming_comparison.json").write_text(json.dumps(name_cmp, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "plan_preview.json").write_text(json.dumps({"preview": report["plan_preview"], "entries": report["plan_entries"]}, ensure_ascii=False, indent=2), encoding="utf-8")
    (out_dir / "p2_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    md: list[str] = []
    md.append(f"# P2 验收报告（{args.run_id}，合成开发集 + 真实模型）")
    md.append("")
    md.append(f"- 结论：**{report['status']}**")
    md.append(f"- 模型：{cfg.llm.model} @ {cfg.llm.base_url}")
    md.append(f"- 数据集：{len(manifest)} 个合成对象（开发集，非盲测；真值仅用于开发集对照，不用于调参）")
    md.append(f"- git commit：{report['git_commit']}")
    md.append(f"- 聚类阈值：{cfg.classification.clustering_threshold}；规则基线阈值：score≥{cfg.classification.rule_min_score}、margin≥{cfg.classification.rule_margin}")
    md.append(f"- Embedding 默认启用：{cfg.embedding.enabled}（远程状态：{ablation['remote_embedding'].get('status')} / {ablation['remote_embedding'].get('reason')}）")
    md.append("")
    md.append("## 检查项")
    md.append("")
    md.append("| 检查 | 结果 | 摘要 |")
    md.append("|---|---|---|")
    for k, v in checks.items():
        detail = {kk: vv for kk, vv in v.items() if kk != "status"}
        md.append(f"| {k} | {v['status']} | `{json.dumps(detail, ensure_ascii=False)[:300]}` |")
    md.append("")
    md.append("## 分类树")
    md.append("")
    md.append(f"- primary_dimension：{taxonomy.get('primary_dimension')}")
    md.append(f"- rationale：{taxonomy.get('rationale')}")
    md.append("")
    md.extend(_tree_lines(taxonomy))
    md.append("")
    md.append("## 逐文件映射（模型分类 + 审核后）")
    md.append("")
    md.append("| 源路径 | 真值组 | 类别 | 审核状态 | 来源 | 审核原因 | 证据引用 |")
    md.append("|---|---|---|---|---|---|---|")
    for r in report["decisions"]:
        md.append(
            f"| {r['relative_path']} | {truth_by_path.get(r['relative_path'], '-')} | "
            f"{(cat_by_id.get(r['category_id']) or {}).get('name') or '-'} | {r['review_state']} | {r['source']} | "
            f"{','.join(r['review_reasons'] or []) or '-'} | {','.join(r['evidence_refs'] or []) or '-'} |"
        )
    md.append("")
    md.append("## 命名对照")
    md.append("")
    md.append("| 源路径 | 原名 | 目标相对路径 | 模板 | 使用字段 | 回退 | 冲突改名 |")
    md.append("|---|---|---|---|---|---|---|")
    for c in name_cmp:
        if c["operation"] == "COPY":
            md.append(
                f"| {c['source_rel']} | {c['original_name']} | {c['target_rel']} | {c['template']} | "
                f"{','.join(c['fields_used'] or [])} | {c['fallback']} | {'是（' + c['target_rel'].split('/')[-1] + '）' if c.get('renamed') else '否'} |"
            )
    md.append("")
    md.append("## 指标（分类对照：仅规则基线 vs 规则+模型）")
    md.append("")
    md.append(
        f"分母：{len(set(denominator))} 个内容可解析主组文件（status=PROFILED、profile.basis≠METADATA、真值属于 5 个主组）；"
        f"元数据类主组文件 {len(metadata_only_main)} 个（{', '.join(metadata_only_main) or '-'}）单列，不计入该分母"
    )
    md.append("")
    md.append("| 方案 | 建议覆盖率 | 审核前自动归类准确率（PROPOSED 正确/分母） | 审核前 PROPOSED 数 | 待审（分母内） | 建议正确（含待审建议） |")
    md.append("|---|---|---|---|---|---|")
    for name, m in (("rule_only", rule_metrics), ("model_assisted", model_metrics)):
        md.append(
            f"| {name} | {m['suggested_coverage']} | {m['auto_accuracy_before_review']} | {m['proposed_count']} | "
            f"{m['needs_review_count']} | {m['proposed_correct']} / {m['denominator']} |"
        )
    ar = report["review"]["accuracy_after_review"]
    md.append("")
    md.append(
        f"审核后（普通项批量确认 + 异常显式 set_category/skip）：确认正确 {ar['confirmed_correct_after_review']}/{ar['denominator']} "
        f"= {ar['accuracy_after_review_all_denominator']}"
    )
    md.append("")
    md.append("说明：类别→真值组的映射按类别名称关键词自动完成（映射表见 `p2_report.json` 各方案 `per_file`），可能低估或高估语义准确率。")
    md.append("")
    md.append("## 指标（聚类对照：结构化特征 vs 本地哈希 Embedding vs 远程 Embedding）")
    md.append("")
    md.append("| 方案 | pairwise precision | pairwise recall | pairwise F1 | purity（已归类项） | 覆盖 |")
    md.append("|---|---|---|---|---|---|")
    for name, ev in (("structured", ablation["structured"]), ("local_hash", ablation["local_hash_embedding"])):
        pw = ev["pairwise"]
        pu = ev["purity"]
        md.append(
            f"| {name} | {pw.get('pairwise_precision')} | {pw.get('pairwise_recall')} | {pw.get('pairwise_f1')} | "
            f"{pu.get('purity_accuracy_classified')} | {json.dumps(ev.get('coverage'), ensure_ascii=False)} |"
        )
    md.append("")
    rem = ablation["remote_embedding"]
    md.append(f"远程 Embedding：{rem.get('status')} / {rem.get('reason')}（未配置模型且默认 enabled=false，需明确同意后才会运行）")
    md.append("")
    md.append(f"Embedding 决策：**{ablation['decision']['decision']}** — {json.dumps(ablation['decision'], ensure_ascii=False)}")
    md.append("")
    md.append("## 错误与异常分析")
    md.append("")
    md.append(f"- 非 PROFILED 文件：`{json.dumps(report['error_analysis']['file_status'], ensure_ascii=False)}`")
    md.append(f"- 审核前 NEEDS_REVIEW：`{json.dumps(report['error_analysis']['needs_review_before_resolution'], ensure_ascii=False)}`")
    md.append(f"- 模型失败：`{json.dumps(report['error_analysis']['model_failures'], ensure_ascii=False)}`")
    md.append(f"- 证据引用被丢弃：`{json.dumps(report['error_analysis']['dropped_evidence_refs'], ensure_ascii=False)}`")
    md.append(f"- 规则与模型分歧：`{json.dumps(report['error_analysis']['rule_vs_model_disagreement'], ensure_ascii=False)[:1500]}`")
    md.append(f"- 元数据类主组文件（不计入主指标分母）：`{json.dumps(metadata_only_main, ensure_ascii=False)}`")
    md.append(f"- 本次脚本调用 LLM 统计：`{json.dumps(report['error_analysis']['llm_summary'], ensure_ascii=False)[:1400]}`")
    md.append("")
    md.append("## 已知限制")
    md.append("")
    md.append("- 本报告是合成开发集上的对照，不是盲测或真实文件验收（Q-01—10 盲测属 P5）。")
    md.append("- 分类准确率的“类别→真值组”映射基于类别名称关键词，映射表随报告输出，可能低估或高估真实语义准确率。")
    md.append("- 仅执行了分析、审核与计划草稿预览，未创建目标目录、未复制/修改/删除任何源文件（P3 安全执行内核尚未实现）。")
    md.append("")
    (out_dir / "p2_report.md").write_text("\n".join(md), encoding="utf-8")

    print(json.dumps({"status": report["status"], "summary": report["summary"], "out_dir": str(out_dir)}, ensure_ascii=False, indent=2))
    store.close()
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
