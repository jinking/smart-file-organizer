"""Shared P2 test helpers: seeded tasks, profiles, scripted taxonomy/classify provider."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Callable

from backend.domain.models import DocumentProfile, ExtractionResult, FileRecord, new_id, utc_now
from backend.llm.provider import StructuredResponse
from backend.storage import Store
from tests.p1.util import default_profile, make_cfg

P2_PROMPT_TEXT = "fake prompt"


def make_profile(file_id: str, **overrides: Any) -> dict[str, Any]:
    evidence = [
        {
            "field": "document_type",
            "source": "TEXT_SEGMENT",
            "source_ref": "seg-1",
            "quote": "示例引用",
            "locator": "paragraph:1",
        },
        {
            "field": "title",
            "source": "TEXT_SEGMENT",
            "source_ref": "seg-1",
            "quote": "示例引用",
            "locator": "paragraph:1",
        },
    ]
    base: dict[str, Any] = {
        "file_id": file_id,
        "title": "示例文档",
        "summary": "用于单元测试的合成摘要。",
        "document_type": "普通文档",
        "domain": "综合",
        "business_purpose": "归档",
        "topics": ["测试"],
        "entities": {"organizations": [], "persons": [], "projects": [], "products": [], "models": []},
        "dates": {"issue_date": None, "signed_date": None, "expiry_date": None},
        "identifiers": {"document_number": None, "contract_number": None},
        "version": None,
        "keywords": ["测试"],
        "basis": "CONTENT",
        "evidence": evidence,
        "needs_review": False,
        "review_reasons": [],
    }
    for k, v in overrides.items():
        base[k] = v
    base["file_id"] = file_id
    return base


class SeededTask:
    def __init__(self, store: Store, cfg: Any, task_id: str, src: Path) -> None:
        self.store = store
        self.cfg = cfg
        self.task_id = task_id
        self.src = src
        self.ids: dict[str, str] = {}

    def fid(self, rel: str) -> str:
        return self.ids[rel]

    def add(
        self,
        rel: str,
        profile: dict[str, Any] | None | str = "auto",
        *,
        content: str | bytes = "synthetic content",
        kind: str = "file",
        status: str = "PROFILED",
        detected_type: str | None = "txt",
        skip_reason: str | None = None,
        error: str | None = None,
        name: str | None = None,
        profile_overrides: dict[str, Any] | None = None,
    ) -> str:
        """Add a file row (+ optional profile) under the seeded source root (real tiny file)."""
        fid = new_id()
        path = self.src / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        data = content if isinstance(content, bytes) else content.encode("utf-8")
        if kind == "file" and status != "SKIPPED" and status != "EXCLUDED":
            path.write_bytes(data)
        sha = hashlib.sha256(data).hexdigest() if kind == "file" else None
        rec = FileRecord(
            id=fid,
            task_id=self.task_id,
            original_name=name or Path(rel).name,
            relative_path=rel,
            kind=kind,
            detected_type=detected_type,
            size=len(data) if kind == "file" else 0,
            mtime_ns=1700000000000000000,
            sha256=sha,
            status=status,
            skip_reason=skip_reason,
            error=error,
        )
        self.store.insert_files([rec])
        if profile == "auto":
            if status == "PROFILED":
                profile = make_profile(fid, **(profile_overrides or {}))
            else:
                profile = None
        if profile is not None:
            if isinstance(profile, dict):
                profile = dict(profile)
                profile["file_id"] = fid
            self.store.save_profile(
                DocumentProfile(file_id=fid, data=profile, model="fake-model", prompt_version="P01_profile@test")
            )
            self.store.save_extraction(
                ExtractionResult(
                    file_id=fid,
                    detected_type=detected_type,
                    extraction_method="text",
                    extraction_status="SUCCESS",
                    input_digest=sha or "0" * 64,
                )
            )
        self.ids[rel] = fid
        return fid


def seed_task(
    tmp_path: Path,
    *,
    goal: str = "",
    consent: bool = True,
    state: str = "REVIEW_READY",
    phase: str = "ANALYZE",
) -> SeededTask:
    cfg = make_cfg(tmp_path)
    store = Store(cfg.db_path)
    src = tmp_path / "src"
    src.mkdir(parents=True, exist_ok=True)
    task = store.create_task(source_root=str(src), goal=goal, config_digest="test")
    if consent:
        store.grant_consent(task["id"], "remote_ocr,remote_llm", "consent-v1")
    store.set_task_state(task["id"], state)
    store.set_task_phase(task["id"], phase)
    return SeededTask(store, cfg, task["id"], src)


DEFAULT_TAXONOMY_SPEC: list[dict[str, Any]] = [
    {
        "category_id": "cat-contract",
        "name": "合同",
        "definition": "采购合同、协议等合同类文件",
        "include_rules": ["合同", "协议", "采购合同"],
        "exclude_rules": ["会议纪要"],
    },
    {
        "category_id": "cat-report",
        "name": "检测报告",
        "definition": "产品检测报告、检验报告",
        "include_rules": ["检测报告", "检验报告", "型号"],
        "exclude_rules": [],
    },
    {
        "category_id": "cat-meeting",
        "name": "会议纪要",
        "definition": "会议纪要、会议记录",
        "include_rules": ["会议纪要", "会议记录"],
        "exclude_rules": ["合同"],
    },
    {
        "category_id": "cat-qualification",
        "name": "企业资质",
        "definition": "营业执照、资质证书、许可证",
        "include_rules": ["资质", "营业执照", "许可证"],
        "exclude_rules": [],
    },
    {
        "category_id": "cat-other",
        "name": "其他资料",
        "definition": "无法归入以上类别的其他文档",
        "include_rules": ["其他"],
        "exclude_rules": [],
        "catch_all": True,
    },
]


def _profile_text(p: dict[str, Any]) -> str:
    parts = [
        str(p.get(bound) or "")
        for bound in ("document_type", "title", "summary", "domain", "business_purpose")
    ]
    parts.extend(str(t) for t in (p.get("topics") or []))
    parts.extend(str(t) for t in (p.get("keywords") or []))
    return " ".join(parts)


def _category_matches(name: str, text: str) -> bool:
    if "合同" in name or "协议" in name:
        return "合同" in text or "协议" in text
    if "检测" in name or "报告" in name:
        return "检测报告" in text or "检验报告" in text or "检测" in text
    if "会议" in name or "纪要" in name:
        return "会议纪要" in text or "会议记录" in text
    if "资质" in name:
        return any(k in text for k in ("资质", "营业执照", "许可证", "执照"))
    return False


class FakeP2Provider:
    """Scripted provider for document_profile, taxonomy (P02) and classify_file (P03)."""

    def __init__(
        self,
        taxonomy_spec: list[dict[str, Any]] | None = None,
        *,
        model: str = "fake-p2",
        classify_needs_review: bool = False,
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.taxonomy_spec = taxonomy_spec if taxonomy_spec is not None else [dict(s) for s in DEFAULT_TAXONOMY_SPEC]
        self.model = model
        self.available = True
        self.classify_needs_review = classify_needs_review
        self.classify_mode = "normal"
        self.taxonomy_mode = "normal"
        self.taxonomy_changes: dict[str, Any] = {}
        self.force_category: str | None = None
        self.business_repair_rounds = 0
        self.profile_responder: Callable[[dict[str, Any]], dict[str, Any]] | None = None
        self._file_attempts: dict[str, int] = {}

    # ----------------------------------------------------------- responses
    def _taxonomy(self, payload: dict[str, Any]) -> dict[str, Any]:
        profiles: dict[str, dict[str, Any]] = {}
        for fid, p in (payload.get("representative_profiles") or {}).items():
            profiles.setdefault(fid, p)
        for p in payload.get("isolated_profiles") or []:
            profiles.setdefault(p["file_id"], p)
        matched_by_other: set[str] = set()
        cats = []
        for spec in self.taxonomy_spec:
            if spec.get("catch_all"):
                continue
            reps = [fid for fid, p in profiles.items() if _category_matches(spec["name"], _profile_text(p))]
            matched_by_other.update(reps)
            cats.append(self._cat(spec, reps))
        for spec in self.taxonomy_spec:
            if spec.get("catch_all"):
                reps = [fid for fid in profiles if fid not in matched_by_other]
                cats.append(self._cat(spec, reps))
        dimension = "文档类型" if "类型" in (payload.get("user_goal") or "") else "项目主题"
        data: dict[str, Any] = {
            "taxonomy_id": payload["taxonomy_id"],
            "version": payload["version"],
            "primary_dimension": dimension,
            "rationale": "基于画像摘要的合成分类体系（fake provider）。",
            "categories": cats,
            "unresolved_file_ids": list(payload.get("unavailable_file_ids") or []),
        }
        if self.taxonomy_mode == "bad_cycle":
            if len(cats) > 1:
                cats[0]["parent_id"] = cats[1]["category_id"]
                cats[1]["parent_id"] = cats[0]["category_id"]
            else:
                cats[0]["parent_id"] = cats[0]["category_id"]
        elif self.taxonomy_mode == "bad_dup_names" and len(cats) > 1:
            cats[1]["name"] = cats[0]["name"].upper()
        elif self.taxonomy_mode == "bad_rep":
            cats[0]["representative_file_ids"] = ["not-a-real-file-id"]
        elif self.taxonomy_mode == "bad_twice":
            self.taxonomy_mode = "normal"
            cats[0]["parent_id"] = "missing-parent"
        data.update(self.taxonomy_changes)
        return data

    @staticmethod
    def _cat(spec: dict[str, Any], reps: list[str]) -> dict[str, Any]:
        return {
            "category_id": spec["category_id"],
            "name": spec["name"],
            "parent_id": spec.get("parent_id"),
            "definition": spec["definition"],
            "include_rules": list(spec.get("include_rules") or []),
            "exclude_rules": list(spec.get("exclude_rules") or []),
            "representative_file_ids": reps[:5],
        }

    def _classify(self, payload: dict[str, Any]) -> dict[str, Any]:
        profile = payload["profile"]
        taxonomy = payload["taxonomy"]
        text = _profile_text(profile)
        fid = payload["file_id"]
        attempt = self._file_attempts.get(fid, 0) + 1
        self._file_attempts[fid] = attempt
        ev_refs: list[str] = []
        for ev in profile.get("evidence") or []:
            if ev.get("field") and ev["field"] not in ev_refs:
                ev_refs.append(ev["field"])
            if ev.get("source_ref") and ev["source_ref"] not in ev_refs:
                ev_refs.append(ev["source_ref"])
        ev_refs = ev_refs[:2]

        chosen: str | None = None
        if self.force_category:
            chosen = self.force_category
        else:
            for cat in taxonomy:
                if _category_matches(cat["name"], text):
                    chosen = cat["category_id"]
                    break
            if chosen is None:
                for cat in taxonomy:
                    if "其他" in cat["name"]:
                        chosen = cat["category_id"]
                        break

        mode = self.classify_mode
        needs = self.classify_needs_review
        reasons: list[str] = ["FAKE_UNCERTAIN"] if needs else []
        refs = list(ev_refs)
        if mode == "null_category":
            chosen = None
            refs = list(ev_refs)
            needs = True
            reasons = ["AMBIGUOUS"]
        elif mode == "hallucinate_category":
            chosen = "ghost-category"
        elif mode == "hallucinate_once":
            if attempt == 1:
                chosen = "ghost-category"
        elif mode == "bad_evidence":
            refs = ["seg-999"]
        elif mode == "partial_bad_evidence":
            refs = (ev_refs[:1] + ["seg-999"]) if ev_refs else ["seg-999"]
        elif mode == "exclude_conflict":
            # force the 会议纪要 category even though its exclude_rules match the profile text
            for cat in taxonomy:
                if "会议" in cat["name"]:
                    chosen = cat["category_id"]
                    break
        cands = [{"category_id": chosen, "reason": "fake candidate"}] if chosen else []
        return {
            "file_id": fid,
            "taxonomy_id": payload["taxonomy_id"],
            "taxonomy_version": payload["taxonomy_version"],
            "category_id": chosen,
            "candidates": cands,
            "rationale": f"fake classification ({mode})",
            "evidence_refs": refs,
            "needs_review": needs,
            "review_reasons": reasons,
        }

    def generate_structured(
        self,
        *,
        task: str,
        system_prompt: str,
        payload: dict[str, Any],
        response_schema: dict[str, Any],
        timeout_s: float = 60.0,
    ) -> StructuredResponse:
        self.calls.append(
            {"task": task, "system_prompt": system_prompt, "payload": payload, "schema": response_schema}
        )
        if task == "document_profile":
            data = self.profile_responder(payload) if self.profile_responder else default_profile(payload)
        elif task == "taxonomy":
            data = self._taxonomy(payload)
        elif task == "classify_file":
            data = self._classify(payload)
        else:  # pragma: no cover
            raise AssertionError(f"unexpected task: {task}")
        return StructuredResponse(
            task=task,
            data=data,
            raw_text=json.dumps(data, ensure_ascii=False),
            model=self.model,
            latency_s=0.01,
            usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
            attempts=1,
            repaired=False,
        )

    def count(self, task: str) -> int:
        return sum(1 for c in self.calls if c["task"] == task)


def setup_confirmed_taxonomy(
    task: SeededTask,
    *,
    provider: FakeP2Provider | None = None,
    goal: str | None = None,
) -> dict[str, Any]:
    from backend.classification.taxonomy import confirm_taxonomy, generate_taxonomy

    prov = provider or FakeP2Provider()
    if goal is not None:
        task.store.conn.execute("UPDATE tasks SET goal = ? WHERE id = ?", (goal, task.task_id))
        task.store.conn.commit()
    gen = generate_taxonomy(task.store, task.cfg, task.task_id, provider=prov)
    rec = gen["taxonomy"]
    cur = task.store.get_task(task.task_id)
    conf = confirm_taxonomy(task.store, task.cfg, task.task_id, expected_revision=int(cur["revision"]), version=rec["version"])
    return {"provider": prov, "taxonomy": conf["taxonomy"], "revision": conf["revision"]}
