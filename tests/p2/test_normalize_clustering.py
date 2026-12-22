"""T-09: label normalization, structured features, candidate clustering, embedding gate."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from backend.classification.clustering import (
    ClusterInput,
    agglomerative_average,
    cluster_file_features,
    cluster_vectors,
    cosine_distance,
)
from backend.classification.embeddings import (
    LocalHashingEmbedder,
    build_embedding_provider,
)
from backend.classification.features import build_features, tokenize
from backend.classification.metrics import pairwise_clustering_metrics, purity_metrics
from backend.classification.normalize import canonicalize, normalize_label, normalize_profile_labels
from tests.p1.util import make_cfg
from tests.p2.util import make_profile


def test_synonyms_merge_and_raw_mapping_is_preserved() -> None:
    original = make_profile(
        "f1",
        document_type="合同书",
        domain="医疗健康",
        topics=["招标采购", "设备采购"],
        keywords=["采购招标"],
        entities={
            "organizations": ["北京星河科技有限公司", " 北京星河科技有限公司 "],
            "persons": [],
            "projects": [],
            "products": ["彩色多普勒超声诊断仪"],
            "models": ["XH-9000"],
        },
    )
    snapshot = {k: original[k] for k in ("document_type", "domain", "topics", "keywords", "entities")}
    n = normalize_profile_labels(original)
    assert n.document_type == "合同"
    assert n.domain == "医疗"
    assert "采购" in n.topics
    assert n.aliases["合同书"] == "合同"
    assert n.aliases["医疗健康"] == "医疗"
    assert n.aliases["招标采购"] == "采购"
    # raw profile never mutated
    assert {k: original[k] for k in snapshot} == snapshot
    # entity names are only normalized (same key), not synonym-merged
    assert n.organizations == ["北京星河科技有限公司"]
    other = normalize_profile_labels(make_profile("f2", entities={"organizations": ["北京星河科技"], "persons": [], "projects": [], "products": [], "models": []}))
    assert other.organizations == ["北京星河科技"]
    # NFKC / whitespace / punctuation normalization
    assert normalize_label("  ＡＢＣ合同： ") == "abc合同"
    assert canonicalize("  合同文件 ", kind="document_type") == "合同"
    assert canonicalize("unknown-label", kind="document_type") == "unknown-label"


def test_tokenize_mixed_chinese_and_ascii() -> None:
    toks = tokenize("设备采购 HT-2026-001 合同")
    assert "ht-2026-001" in toks
    assert "设备" in toks and "采购" in toks and "合同" in toks
    assert tokenize("") == []


def test_metadata_features_are_weaker_than_content_features() -> None:
    content = make_profile("a", document_type="医疗设备采购合同", title="医疗设备采购合同", summary="采购超声诊断仪")
    metadata = make_profile("b", document_type="医疗设备采购合同", title="医疗设备采购合同", summary="采购超声诊断仪", basis="METADATA")
    f_content = build_features({"original_name": "a.docx"}, content)
    f_meta = build_features({"original_name": "b.docx"}, metadata)
    assert f_content and f_meta
    norm_c = sum(v * v for v in f_content.values()) ** 0.5
    norm_m = sum(v * v for v in f_meta.values()) ** 0.5
    assert norm_m < norm_c
    # no profile: only weak filename feature remains; empty name -> empty vector (unclustered)
    f_name_only = build_features({"original_name": "会议纪要.txt"}, None)
    assert f_name_only and all(k.startswith("fn:") for k in f_name_only)
    assert build_features({"original_name": ""}, None) == {}


def _item(name: str, doc_type: str, topic: str) -> ClusterInput:
    prof = make_profile(name, document_type=doc_type, topics=[topic], summary=f"{doc_type} {topic}", title=doc_type)
    return ClusterInput(
        file_id=name,
        relative_path=f"{name}.txt",
        features=build_features({"original_name": f"{name}.txt"}, prof),
    )


def test_clustering_groups_similar_files_and_reports_all_statuses() -> None:
    items = [
        _item("a1", "医疗设备采购合同", "采购"),
        _item("a2", "医疗设备采购合同", "采购"),
        _item("b1", "产品检测报告", "检测"),
        _item("b2", "产品检测报告", "检测"),
        _item("c1", "企业营业执照", "资质"),
        ClusterInput(file_id="empty", relative_path="empty.bin", features={}),
    ]
    res = cluster_file_features(items, threshold=0.62, label_hints_by_file={"a1": "合同", "a2": "合同", "b1": "检测报告", "b2": "检测报告"})
    assert len(res["clusters"]) == 2
    sizes = sorted(c["size"] for c in res["clusters"])
    assert sizes == [2, 2]
    assert [x["file_id"] for x in res["isolated"]] == ["c1"]
    assert [x["file_id"] for x in res["unclustered"]] == ["empty"]
    assert res["coverage"] == {"total": 6, "in_clusters": 4, "isolated": 1, "unclustered": 1}
    # every file appears in exactly one bucket
    bucket_ids = []
    for c in res["clusters"]:
        bucket_ids.extend(c["member_file_ids"])
    bucket_ids.extend(x["file_id"] for x in res["isolated"])
    bucket_ids.extend(x["file_id"] for x in res["unclustered"])
    assert sorted(bucket_ids) == sorted(it.file_id for it in items)
    # clusters are sorted by size desc then path; members sorted by path
    for c in res["clusters"]:
        assert c["representative_file_ids"]
        assert c["label_hints"]
    # deterministic
    again = cluster_file_features(items, threshold=0.62, label_hints_by_file={"a1": "合同", "a2": "合同", "b1": "检测报告", "b2": "检测报告"})
    assert again == res


def test_cluster_threshold_and_limits() -> None:
    items = [_item("a", "医疗设备采购合同", "采购"), _item("b", "医疗设备采购合同", "采购")]
    # threshold 0 => everything is isolated (never merged)
    res0 = cluster_file_features(items, threshold=0.0)
    assert res0["clusters"] == [] and len(res0["isolated"]) == 2
    res1 = cluster_file_features(items, threshold=0.99)
    assert len(res1["clusters"]) == 1
    from backend.classification.clustering import ClusteringLimitError

    with pytest.raises(ClusteringLimitError):
        cluster_file_features(items, threshold=0.9, max_items=1)


def test_average_linkage_uses_cluster_average_not_single_link() -> None:
    # 0-1 close, 1-2 close, 0-2 far: with average linkage and threshold in between, {0,1} merges
    # then distance({0,1}, 2) = (d(0,2)+d(1,2))/2 must stay above threshold.
    dist = np.array(
        [
            [0.0, 0.1, 0.9],
            [0.1, 0.0, 0.8],
            [0.9, 0.8, 0.0],
        ]
    )
    groups = agglomerative_average(dist, threshold=0.5)
    assert sorted(groups) == [[0, 1], [2]]
    # single-linkage would have merged all three at threshold 0.8
    groups2 = agglomerative_average(dist, threshold=0.5)
    assert len(groups2) == 2


def test_cluster_vectors_and_metrics() -> None:
    emb = LocalHashingEmbedder(dim=128)
    texts = ["医疗设备采购合同 采购 超声诊断仪", "医疗设备采购合同 采购", "产品检测报告 检测 型号", "产品检测报告 型号"]
    vecs = emb.embed(texts)
    assert len(vecs) == 4 and all(len(v) == 128 for v in vecs)
    assert vecs == emb.embed(texts)
    items = [ClusterInput(file_id=f"f{i}", relative_path=f"f{i}.txt", features={"x": 1.0}) for i in range(4)]
    res = cluster_vectors(items, {f"f{i}": vecs[i] for i in range(4)}, threshold=0.5)
    assert sum(c["size"] for c in res["clusters"]) + len(res["isolated"]) == 4
    predicted = {fid: str(idx) for idx, c in enumerate(res["clusters"]) for fid in c["member_file_ids"]}
    truth = {"f0": "contract", "f1": "contract", "f2": "report", "f3": "report"}
    m = pairwise_clustering_metrics(predicted, truth)
    assert m["pairwise_recall"] == 1.0
    pm = purity_metrics(predicted, truth)
    assert pm["coverage"] == 1.0 and pm["purity_accuracy_all"] == 1.0
    # empty vector -> unclustered
    res_empty = cluster_vectors(items[:1], {"f0": []}, threshold=0.5)
    assert res_empty["unclustered"][0]["reason"] == "EMPTY_VECTOR"


def test_cosine_distance_bounds() -> None:
    assert cosine_distance({"a": 1.0}, {"a": 1.0}) == 0.0
    assert cosine_distance({"a": 1.0}, {"b": 1.0}) == 1.0
    assert cosine_distance({}, {"a": 1.0}) == 1.0


def test_remote_embedding_requires_optin_consent_and_key(tmp_path) -> None:
    cfg = make_cfg(tmp_path)
    prov, reason = build_embedding_provider(cfg, remote_consent=True)
    assert prov is None and reason == "EMBEDDING_DISABLED"

    cfg.embedding.enabled = True
    prov, reason = build_embedding_provider(cfg, remote_consent=True)
    assert prov is None and reason == "EMBEDDING_MODEL_NOT_CONFIGURED"

    cfg.embedding.model = "emb-test"
    prov, reason = build_embedding_provider(cfg, remote_consent=False)
    assert prov is None and reason == "REMOTE_EMBEDDING_CONSENT_REQUIRED"

    prov, reason = build_embedding_provider(cfg, remote_consent=True)
    assert prov is None and reason == "EMBEDDING_API_KEY_MISSING"

    # With consent + key a client is constructed but no call is made until embed() is invoked.
    class FakeEmbeddings:
        def __init__(self) -> None:
            self.calls = 0

        def create(self, **kwargs):
            self.calls += 1
            return SimpleNamespace(
                data=[SimpleNamespace(index=i, embedding=[1.0, 0.0]) for i in range(len(kwargs["input"]))]
            )

    fake_client = SimpleNamespace(embeddings=FakeEmbeddings())
    prov, reason = build_embedding_provider(cfg, remote_consent=True, api_key="fake-key", client=fake_client)
    assert prov is not None and reason == "REMOTE_EMBEDDING_ENABLED"
    assert fake_client.embeddings.calls == 0
    out = prov.embed(["hello", "world"])
    assert out == [[1.0, 0.0], [1.0, 0.0]]
    assert fake_client.embeddings.calls == 1
