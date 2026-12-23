"""P5: build the locked real dev/blind dataset from the authorized directory.

Read-only on the source. Copies a deterministic, privacy-filtered, anonymized
selection of real files into an isolated tmp directory and writes a locked
label manifest (hashed) before any model call is made.

Usage:
    .venv/bin/python scripts/p5_prepare.py --source ~/Downloads --run-id p5_20261222
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.p5_common import P5_GOAL, list_candidates, lock_digest  # noqa: E402

ALLOWED_PREFIXES = (
    "小学数学计算专项打卡资料",
    "⭐️2026刷题本",
    "九上精选图PNG",
    "八下精选图PNG",
    "xiaohongshu-skills-main",
    "astock-pool",
    "GEO-",
    "采集",
    "OpenClaw",
    "借助AI",
    "xbsReverseSkill-main",
    "knowledge-kb-main",
    "初中数学学习单",
)

QUOTAS: dict[str, int] = {
    "招投标文件": 12,
    "合同协议": 2,
    "教学与考试资料": 72,
    "研究报告": 7,
    "学习笔记与教程": 30,
    "代码与技术文档": 42,
    "图片素材": 21,
    "压缩包": 12,
    "电子书": 2,
    "其他": 0,
}

# Soft caps per source bucket inside a label so no single folder dominates.
BUCKET_CAPS: dict[tuple[str, str], int] = {
    ("教学与考试资料", "(top)"): 41,
    ("教学与考试资料", "小学数学计算专项打卡资料"): 15,
    ("教学与考试资料", "初中数学学习单"): 5,
    ("教学与考试资料", "⭐️2026刷题本"): 18,
    ("研究报告", "(top)"): 7,
    ("学习笔记与教程", "(top)"): 17,
    ("学习笔记与教程", "采集"): 8,
    ("代码与技术文档", "(top)"): 2,
    ("代码与技术文档", "xiaohongshu-skills-main"): 14,
    ("代码与技术文档", "astock-pool"): 11,
    ("代码与技术文档", "GEO-"): 7,
    ("代码与技术文档", "xbsReverseSkill-main"): 4,
    ("代码与技术文档", "knowledge-kb-main"): 3,
    ("代码与技术文档", "采集"): 1,
    ("图片素材", "(top)"): 8,
    ("图片素材", "九上精选图PNG"): 4,
    ("图片素材", "八下精选图PNG"): 4,
    ("图片素材", "OpenClaw"): 2,
    ("图片素材", "借助AI"): 2,
    ("压缩包", "(top)"): 12,
    ("其他", "(top)"): 3,
    ("其他", "⭐️2026刷题本"): 8,
}

# Reviewed annotation overrides keyed by content SHA-256 (pre-registered before
# any model call; see docs/12_P5_BLIND.md "标注复核"). Only used to fix
# deterministic-rule mislabels on clearly technical/user-manual documents.
OVERRIDES: dict[str, tuple[str, str]] = {
    "281c2ae82b75d82b": ("学习笔记与教程", "video-production course handout"),
    "915c83af62875a28": ("学习笔记与教程", "translated founder handbook"),
    "ca5968560015c94a": ("研究报告", "Nature Portfolio research article"),
    "19c76071c2daa853": ("教学与考试资料", "civil-service exam answer book"),
    "33dfbae606892a2d": ("教学与考试资料", "civil-service logic question book"),
    "646249c070b9dcac": ("教学与考试资料", "civil-service logic question book"),
    "bd608a54430f80b9": ("教学与考试资料", "civil-service logic question book"),
    "0cc48af9f1b3a823": ("教学与考试资料", "civil-service logic question book"),
    "84be455565a08707": ("代码与技术文档", "project README"),
    "ebaebb683bf8119e": ("代码与技术文档", "project data contract doc"),
    "cd9030905f60b387": ("代码与技术文档", "project technical doc"),
    "97825515c746755c": ("代码与技术文档", "project data source matrix"),
    "69723bcdc1e8d521": ("代码与技术文档", "project roadmap"),
    "02b318e6fa40d280": ("代码与技术文档", "repository agent instructions"),
    "95cf0d95a4fc0bb6": ("代码与技术文档", "project product design doc"),
    "6ae4f5635c45d3dd": ("代码与技术文档", "project README"),
    "84b5905901eb3e10": ("代码与技术文档", "skill manifest"),
    "155313e285968048": ("代码与技术文档", "skill manifest"),
    "fea093433bc50de7": ("代码与技术文档", "project README"),
    "e01604d830c13d92": ("代码与技术文档", "skill manifest"),
    "1a1eadb7f2d4c7cc": ("代码与技术文档", "agent instruction doc"),
    "5714a9945ef465c7": ("代码与技术文档", "skill manifest"),
    "22b9d28cd61e47bf": ("代码与技术文档", "skill manifest"),
    "4740b22b0bbc7d73": ("代码与技术文档", "skill manifest"),
    "686ea0a0f5a82bc2": ("代码与技术文档", "skill manifest"),
    "f034419b37885ba6": ("代码与技术文档", "skill manifest"),
    "5126e7e23bb92aed": ("教学与考试资料", "civil-service exam question book"),
    "66a2aab5dbb6d8e1": ("学习笔记与教程", "tool tutorial article"),
    "299c1fd93194ed3f": ("代码与技术文档", "technical architecture design doc"),
    "03a8dc13e77aed7a": ("学习笔记与教程", "tool usage tutorial"),
    "034f1c8a771c172b": ("学习笔记与教程", "prompt collection article"),
    "77c204af029d7170": ("学习笔记与教程", "tutorial article"),
    "88aeba178b1a780f": ("学习笔记与教程", "interdisciplinary course reader"),
}

SEED = 20261222


def bucket_of(rel: str) -> str:
    if "/" not in rel:
        return "(top)"
    top = rel.split("/")[0]
    for pref in ALLOWED_PREFIXES:
        if top.startswith(pref):
            return pref
    return top


def select(rows: list[dict]) -> list[dict]:
    rng = random.Random(SEED)
    universe = [r for r in rows if "/" not in r["rel"] or r["rel"].startswith(ALLOWED_PREFIXES)]
    by_label: dict[str, list[dict]] = collections.defaultdict(list)
    for r in universe:
        by_label[r["label"]].append(r)
    selected: list[dict] = []
    for label, quota in QUOTAS.items():
        pool = sorted(by_label.get(label, []), key=lambda r: (r["rel"], r["sha256"]))
        rng.shuffle(pool)
        # round-robin over source buckets, respecting caps and skipping duplicate sha
        buckets: dict[str, list[dict]] = collections.defaultdict(list)
        for r in pool:
            buckets[bucket_of(r["rel"])].append(r)
        order = sorted(buckets)
        rng.shuffle(order)
        picked: list[dict] = []
        seen_sha: set[str] = set()
        idx = {b: 0 for b in order}
        counts = collections.Counter()
        while len(picked) < quota:
            progressed = False
            for b in order:
                if len(picked) >= quota:
                    break
                cap = BUCKET_CAPS.get((label, b), quota)
                while idx[b] < len(buckets[b]) and counts[b] < cap:
                    cand = buckets[b][idx[b]]
                    idx[b] += 1
                    if cand["sha256"] in seen_sha:
                        continue
                    picked.append(cand)
                    seen_sha.add(cand["sha256"])
                    counts[b] += 1
                    progressed = True
                    break
            if not progressed:
                if len(picked) < quota:
                    raise SystemExit(f"cannot satisfy quota for {label}: picked {len(picked)}/{quota}")
                break
        selected.extend(picked)
    return selected


def assign_splits(selected: list[dict], target_each: int) -> None:
    """Group-aware greedy split: same family stays in one split."""
    by_family: dict[str, list[dict]] = collections.defaultdict(list)
    for r in selected:
        by_family[r["family"]].append(r)
    families = sorted(by_family.values(), key=lambda xs: (-len(xs), xs[0]["rel"]))
    total_label = collections.Counter(r["label"] for r in selected)
    target_label = {lab: n / 2.0 for lab, n in total_label.items()}
    split_count = {"dev": 0, "blind": 0}
    split_label: dict[str, collections.Counter] = {"dev": collections.Counter(), "blind": collections.Counter()}
    for members in families:
        best = None
        for split in ("dev", "blind"):
            n = len(members)
            over_total = (split_count[split] + n - target_each) / target_each
            over_labels = sum(
                max(0.0, split_label[split][r["label"]] + 1 - target_label[r["label"]]) for r in members
            ) / max(1, len(members))
            score = over_total + 0.35 * over_labels
            if split_count[split] + n > target_each + 6:
                score += 10
            if best is None or score < best[0]:
                best = (score, split)
        chosen = best[1]
        for r in members:
            r["split"] = chosen
            split_count[chosen] += 1
            split_label[chosen][r["label"]] += 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", default=str(Path.home() / "Downloads"))
    ap.add_argument("--run-id", default="p5_20261222")
    ap.add_argument("--out-root", default=str(ROOT / "artifacts" / "acceptance"))
    args = ap.parse_args()

    source = Path(args.source).expanduser().resolve()
    out_dir = Path(args.out_root) / args.run_id
    tmp = out_dir / "tmp"
    tmp.mkdir(parents=True, exist_ok=True)

    rows, excl = list_candidates(source)
    inv = [
        {**{k: v for k, v in r.__dict__.items() if k != "path"}, "path": str(r.path)}
        for r in rows
    ]
    (tmp / "inventory.json").write_text(json.dumps(inv, ensure_ascii=False, indent=1), encoding="utf-8")

    for r in inv:
        key = r["sha256"][:16]
        if key in OVERRIDES:
            label, note = OVERRIDES[key]
            r["label"] = label
            r["label_evidence"] = "reviewed-override:" + note
    applied = sum(1 for r in inv if r["sha256"][:16] in OVERRIDES)
    selected = select(inv)
    if len(selected) != sum(QUOTAS.values()):
        raise SystemExit(f"selected {len(selected)} != {sum(QUOTAS.values())}")
    assign_splits(selected, len(selected) // 2)

    dataset_root = tmp / "dataset"
    if dataset_root.exists():
        shutil.rmtree(dataset_root)
    for split in ("dev", "blind"):
        (dataset_root / split).mkdir(parents=True, exist_ok=True)

    prefix = {"dev": "d", "blind": "b"}
    counters = {"dev": 0, "blind": 0}
    records: list[dict] = []
    mapping: list[dict] = []
    ordered = sorted(selected, key=lambda r: (r["split"], r["rel"]))
    for r in ordered:
        split = r["split"]
        counters[split] += 1
        anon = f"{prefix[split]}{counters[split]:04d}{r['ext']}"
        dest = dataset_root / split / anon
        shutil.copy2(r["path"], dest)
        sha = hashlib.sha256(dest.read_bytes()).hexdigest()
        if sha != r["sha256"]:
            raise SystemExit(f"copy hash mismatch for {anon}")
        rec = {
            "file_id": anon,
            "split": split,
            "ext": r["ext"],
            "size": r["size"],
            "sha256": sha,
            "label": r["label"],
            "label_evidence": r["label_evidence"],
            "family": r["family"],
        }
        records.append(rec)
        mapping.append({"file_id": anon, "split": split, "source_relative_path": r["rel"], "sha256": sha})

    records.sort(key=lambda x: x["file_id"])
    split_counts = collections.Counter(x["split"] for x in records)
    label_counts = collections.Counter(x["label"] for x in records)
    split_label = {
        sp: dict(sorted(collections.Counter(x["label"] for x in records if x["split"] == sp).items()))
        for sp in ("dev", "blind")
    }
    ext_counts = dict(sorted(collections.Counter(x["ext"] for x in records).items()))
    digest = lock_digest(records)
    manifest = {
        "run_id": args.run_id,
        "goal": P5_GOAL,
        "source_policy": {
            "authorized_directory": "$HOME/Downloads (read-only; path intentionally not embedded in reports)",
            "excluded_by_name_rules": excl,
            "anonymization": "copied to isolated tmp dataset with sequential ids (d####/b####) and original extension",
            "sensitive_exclusions": (
                "credentials/keys/tokens, financial statements/receipts/invoices, identity/license scans, "
                "legal/medical records, chat/backups, e-books/fiction, personal screenshots"
            ),
            "selection": "stratified by pre-registered label, cap per source bucket, deduplicated by sha256",
            "seed": SEED,
        },
        "label_rules_version": "p5-label-v3",
        "reviewed_overrides_applied": applied,
        "annotation_method": (
            "deterministic filename+content-preview rules (pre-registered) plus a reviewed override table keyed by "
            "sha256 for technical docs/user manuals; fixed before any model call, never edited after seeing model output"
        ),
        "counts": {
            "total": len(records),
            "by_split": dict(split_counts),
            "by_label": dict(sorted(label_counts.items())),
            "by_split_label": split_label,
            "by_ext": ext_counts,
        },
        "files": records,
        "labels_digest": digest,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "p5_dataset_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    (out_dir / "p5_labels_locked.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    (tmp / "private_mapping.json").write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")

    print(json.dumps({
        "selected": len(records),
        "by_split": dict(split_counts),
        "by_label": dict(sorted(label_counts.items())),
        "by_split_label": split_label,
        "by_ext": ext_counts,
        "labels_digest": digest,
        "dataset_root": str(dataset_root),
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
