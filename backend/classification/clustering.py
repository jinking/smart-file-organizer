"""Candidate clustering (T-09). Clusters are hints only, never final categories.

Baseline: cosine distance + average-linkage agglomerative clustering over the
structured weighted features (no fixed cluster count). Empty vectors stay
unclustered; singletons stay isolated. Deterministic tie-breaking.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

METHOD_VERSION = "structured-cosine-average-v1"


class ClusteringLimitError(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.code = "CLUSTERING_TOO_LARGE"


def cosine_distance(a: Mapping[str, float], b: Mapping[str, float]) -> float:
    if not a or not b:
        return 1.0
    if len(a) > len(b):
        a, b = b, a
    dot = 0.0
    for k, w in a.items():
        bw = b.get(k)
        if bw:
            dot += w * bw
    na = math.sqrt(sum(w * w for w in a.values()))
    nb = math.sqrt(sum(w * w for w in b.values()))
    if na == 0.0 or nb == 0.0:
        return 1.0
    sim = dot / (na * nb)
    return max(0.0, min(2.0, 1.0 - sim))


def agglomerative_average(dist: np.ndarray, threshold: float) -> list[list[int]]:
    """Average-linkage agglomerative clustering on a precomputed distance matrix."""
    n = int(dist.shape[0])
    if n == 0:
        return []
    if n == 1:
        return [[0]]
    d = np.array(dist, dtype=float, copy=True)
    np.fill_diagonal(d, np.inf)
    sizes: dict[int, int] = {i: 1 for i in range(n)}
    members: dict[int, list[int]] = {i: [i] for i in range(n)}
    active = list(range(n))

    while len(active) > 1:
        sub = d[np.ix_(active, active)]
        flat = int(np.argmin(sub))
        i_pos, j_pos = divmod(flat, len(active))
        best = float(sub[i_pos, j_pos])
        if best > threshold:
            break
        a = active[i_pos]
        b = active[j_pos]
        if a == b:  # pragma: no cover - diagonal is inf
            break
        if b < a:
            a, b = b, a
        sa, sb = sizes[a], sizes[b]
        total = sa + sb
        for k in active:
            if k in (a, b):
                continue
            new_d = (sa * d[a, k] + sb * d[b, k]) / total
            d[a, k] = new_d
            d[k, a] = new_d
        d[a, a] = np.inf
        sizes[a] = total
        members[a] = sorted(members[a] + members[b])
        del sizes[b]
        del members[b]
        active.remove(b)

    return [members[i] for i in sorted(active)]


def _dist_matrix_from_features(features: list[dict[str, float]]) -> np.ndarray:
    vocab: dict[str, int] = {}
    for f in features:
        for k in f:
            if k not in vocab:
                vocab[k] = len(vocab)
    n = len(features)
    m = len(vocab)
    mat = np.zeros((n, m), dtype=float)
    for i, f in enumerate(features):
        for k, w in f.items():
            mat[i, vocab[k]] = w
    norms = np.linalg.norm(mat, axis=1)
    norms[norms == 0] = 1.0
    mat = mat / norms[:, None]
    sim = mat @ mat.T
    dist = 1.0 - sim
    np.fill_diagonal(dist, 0.0)
    return np.clip(dist, 0.0, 2.0)


def _dist_matrix_from_vectors(vectors: Sequence[Sequence[float]]) -> np.ndarray:
    mat = np.asarray(vectors, dtype=float)
    norms = np.linalg.norm(mat, axis=1)
    norms[norms == 0] = 1.0
    mat = mat / norms[:, None]
    dist = 1.0 - (mat @ mat.T)
    np.fill_diagonal(dist, 0.0)
    return np.clip(dist, 0.0, 2.0)


@dataclass
class ClusterInput:
    file_id: str
    relative_path: str
    features: dict[str, float]


def _order_key(items: list[ClusterInput]) -> tuple[str, str]:
    first = min(items, key=lambda x: (x.relative_path, x.file_id))
    return (first.relative_path, first.file_id)


def cluster_file_features(
    items: list[ClusterInput],
    *,
    threshold: float = 0.62,
    max_items: int = 1500,
    max_representatives: int = 3,
    label_hints_by_file: Mapping[str, Any] | None = None,
    method: str = METHOD_VERSION,
) -> dict[str, Any]:
    """Cluster non-empty feature dicts; report singletons and empty vectors explicitly."""
    total = len(items)
    empty = [it for it in items if not it.features]
    non_empty = [it for it in items if it.features]
    result: dict[str, Any] = {
        "method": method,
        "params": {
            "threshold": threshold,
            "distance": "cosine",
            "linkage": "average",
            "max_items": max_items,
        },
        "clusters": [],
        "isolated": [],
        "unclustered": [
            {"file_id": it.file_id, "relative_path": it.relative_path, "reason": "EMPTY_FEATURES"}
            for it in sorted(empty, key=lambda x: (x.relative_path, x.file_id))
        ],
        "coverage": {},
    }
    if len(non_empty) > max_items:
        raise ClusteringLimitError(
            f"{len(non_empty)} clustered items exceed configured max_clustering_items={max_items}"
        )
    if non_empty:
        dist = _dist_matrix_from_features([it.features for it in non_empty])
        groups = agglomerative_average(dist, threshold)
        groups_items = [[non_empty[i] for i in g] for g in groups]
        multi = [g for g in groups_items if len(g) > 1]
        singles = [g for g in groups_items if len(g) == 1]
        multi.sort(key=_order_key)
        for idx, group in enumerate(multi, start=1):
            dists = [dist[i, j] for a, i in enumerate([non_empty.index(m) for m in group]) for j in [non_empty.index(m) for m in group[a + 1 :]]]
            cohesion = round(sum(dists) / len(dists), 4) if dists else 0.0
            reps = sorted(
                group,
                key=lambda x: (-math.sqrt(sum(w * w for w in x.features.values())), x.relative_path, x.file_id),
            )[:max_representatives]
            hints: dict[str, int] = {}
            if label_hints_by_file:
                for m in group:
                    hint = label_hints_by_file.get(m.file_id)
                    if hint:
                        hints[hint] = hints.get(hint, 0) + 1
            result["clusters"].append(
                {
                    "cluster_id": f"c{idx:02d}",
                    "size": len(group),
                    "member_file_ids": [m.file_id for m in sorted(group, key=lambda x: (x.relative_path, x.file_id))],
                    "representative_file_ids": [m.file_id for m in reps],
                    "mean_distance": cohesion,
                    "label_hints": dict(sorted(hints.items(), key=lambda kv: (-kv[1], kv[0]))[:5]),
                }
            )
        for group in sorted(singles, key=_order_key):
            it = group[0]
            result["isolated"].append(
                {
                    "file_id": it.file_id,
                    "relative_path": it.relative_path,
                    "reason": "NO_NEIGHBOR_WITHIN_THRESHOLD",
                }
            )
    result["clusters"].sort(key=lambda c: -c["size"])
    result["coverage"] = {
        "total": total,
        "in_clusters": sum(c["size"] for c in result["clusters"]),
        "isolated": len(result["isolated"]),
        "unclustered": len(result["unclustered"]),
    }
    return result


def cluster_vectors(
    items: list[ClusterInput],
    vectors: Mapping[str, Sequence[float]],
    *,
    threshold: float = 0.62,
    max_items: int = 1500,
    max_representatives: int = 3,
    method: str = "embedding-cosine-average-v1",
) -> dict[str, Any]:
    """Same reporting contract as cluster_file_features but distances come from vectors."""
    total = len(items)
    usable = [it for it in items if it.file_id in vectors and any(abs(v) > 0 for v in vectors[it.file_id])]
    empty = [it for it in items if it not in usable]
    result: dict[str, Any] = {
        "method": method,
        "params": {"threshold": threshold, "distance": "cosine", "linkage": "average", "max_items": max_items},
        "clusters": [],
        "isolated": [],
        "unclustered": [
            {"file_id": it.file_id, "relative_path": it.relative_path, "reason": "EMPTY_VECTOR"}
            for it in sorted(empty, key=lambda x: (x.relative_path, x.file_id))
        ],
        "coverage": {},
    }
    if len(usable) > max_items:
        raise ClusteringLimitError(f"{len(usable)} items exceed configured max_clustering_items={max_items}")
    if usable:
        vecs = [vectors[it.file_id] for it in usable]
        dist = _dist_matrix_from_vectors(vecs)
        groups = agglomerative_average(dist, threshold)
        groups_items = [[usable[i] for i in g] for g in groups]
        multi = sorted([g for g in groups_items if len(g) > 1], key=_order_key)
        singles = [g[0] for g in groups_items if len(g) == 1]
        for idx, group in enumerate(multi, start=1):
            reps = sorted(group, key=lambda x: (x.relative_path, x.file_id))[:max_representatives]
            result["clusters"].append(
                {
                    "cluster_id": f"e{idx:02d}",
                    "size": len(group),
                    "member_file_ids": [m.file_id for m in sorted(group, key=lambda x: (x.relative_path, x.file_id))],
                    "representative_file_ids": [m.file_id for m in reps],
                    "mean_distance": None,
                    "label_hints": {},
                }
            )
        for it in sorted(singles, key=lambda x: (x.relative_path, x.file_id)):
            result["isolated"].append(
                {"file_id": it.file_id, "relative_path": it.relative_path, "reason": "NO_NEIGHBOR_WITHIN_THRESHOLD"}
            )
    result["clusters"].sort(key=lambda c: -c["size"])
    result["coverage"] = {
        "total": total,
        "in_clusters": sum(c["size"] for c in result["clusters"]),
        "isolated": len(result["isolated"]),
        "unclustered": len(result["unclustered"]),
    }
    return result
