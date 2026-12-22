"""Evaluation metrics for the P2 dev set (never the blind set)."""
from __future__ import annotations

from collections import Counter
from typing import Mapping


def pairwise_clustering_metrics(predicted: Mapping[str, str], truth: Mapping[str, str]) -> dict[str, float | int | None]:
    """Pairwise precision/recall/F1 between predicted clusters/categories and truth groups."""
    keys = [k for k in predicted if k in truth and truth[k]]
    total = len(keys)

    def pairs(groups: Mapping[str, str]) -> set[tuple[str, str]]:
        by: dict[str, list[str]] = {}
        for k in keys:
            by.setdefault(groups[k], []).append(k)
        out: set[tuple[str, str]] = set()
        for members in by.values():
            members = sorted(members)
            for i in range(len(members)):
                for j in range(i + 1, len(members)):
                    out.add((members[i], members[j]))
        return out

    pred_pairs = pairs(predicted)
    truth_pairs = pairs(truth)
    tp = len(pred_pairs & truth_pairs)
    fp = len(pred_pairs - truth_pairs)
    fn = len(truth_pairs - pred_pairs)
    precision = tp / (tp + fp) if (tp + fp) else None
    recall = tp / (tp + fn) if (tp + fn) else None
    f1 = (2 * precision * recall / (precision + recall)) if precision is not None and recall is not None and (precision + recall) else None
    return {
        "items": total,
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "pairwise_precision": round(precision, 4) if precision is not None else None,
        "pairwise_recall": round(recall, 4) if recall is not None else None,
        "pairwise_f1": round(f1, 4) if f1 is not None else None,
    }


def purity_metrics(predicted: Mapping[str, str | None], truth: Mapping[str, str]) -> dict[str, float | int | None]:
    """Map each predicted category to the majority truth group, then score accuracy."""
    keys = [k for k in predicted if k in truth and truth[k]]
    classified = [k for k in keys if predicted[k]]
    by_cat: dict[str, Counter[str]] = {}
    for k in classified:
        by_cat.setdefault(str(predicted[k]), Counter())[truth[k]] += 1
    mapping = {cat: cnt.most_common(1)[0][0] for cat, cnt in by_cat.items()}
    correct = sum(1 for k in classified if mapping[predicted[k]] == truth[k])
    return {
        "items": len(keys),
        "classified": len(classified),
        "coverage": round(len(classified) / len(keys), 4) if keys else None,
        "correct_after_majority_mapping": correct,
        "purity_accuracy_all": round(correct / len(keys), 4) if keys else None,
        "purity_accuracy_classified": round(correct / len(classified), 4) if classified else None,
        "category_to_truth_majority": mapping,
    }
