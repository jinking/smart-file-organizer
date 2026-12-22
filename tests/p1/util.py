"""Shared P1 test helpers: fake provider/OCR, config factory, fixture builders."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

from backend.config import load_config
from backend.extractors.router import extract_file
from backend.llm.provider import StructuredResponse
from backend.scanner.scanner import scan_source

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "benchmarks" / "synthetic" / "p0"


def make_cfg(tmp_path: Path, *, llm: dict[str, Any] | None = None, extraction: dict[str, Any] | None = None) -> Any:
    cfg = load_config()
    cfg.data_dir = tmp_path / "appdata"
    cfg.credentials_path = tmp_path / "no-credentials.env"
    cfg.llm.model = "fake-model"
    cfg.llm.base_url = "http://127.0.0.1:9/v1"
    cfg.llm.api_key_env = "SFO_TEST_NO_KEY"
    for k, v in (llm or {}).items():
        setattr(cfg.llm, k, v)
    for k, v in (extraction or {}).items():
        setattr(cfg.extraction, k, v)
    return cfg


def _first_line_quote(text: str) -> str:
    for line in text.splitlines():
        s = line.strip()
        if s:
            return s[:20]
    return text.strip()[:20]


def default_profile(payload: dict[str, Any]) -> dict[str, Any]:
    """A schema-valid DocumentProfile with evidence taken from the actual payload."""
    meta = payload["metadata"]
    segs = payload.get("segments") or []
    fid = payload["file_id"]
    evidence: list[dict[str, Any]] = []
    contract_number = None
    if segs:
        first = segs[0]
        evidence.append(
            {
                "field": "title",
                "source": "TEXT_SEGMENT",
                "source_ref": first["segment_id"],
                "quote": _first_line_quote(first["text"]),
                "locator": first["locator"],
            }
        )
        for seg in segs:
            if "HT-2026-001" in seg["text"]:
                contract_number = "HT-2026-001"
                evidence.append(
                    {
                        "field": "identifiers.contract_number",
                        "source": "TEXT_SEGMENT",
                        "source_ref": seg["segment_id"],
                        "quote": "HT-2026-001",
                        "locator": seg["locator"],
                    }
                )
                break
        title = meta["original_name"]
        doc_type = "测试文档"
        basis = "CONTENT"
        needs_review = False
        review_reasons: list[str] = []
    else:
        evidence.append(
            {
                "field": "title",
                "source": "METADATA",
                "source_ref": "original_name",
                "quote": meta["original_name"],
                "locator": "original_name",
            }
        )
        title = meta["original_name"]
        doc_type = "未知对象"
        basis = "METADATA"
        needs_review = True
        review_reasons = ["METADATA_ONLY_NO_TEXT"]
    return {
        "file_id": fid,
        "title": title,
        "summary": "测试摘要",
        "document_type": doc_type,
        "domain": "测试领域",
        "business_purpose": "测试用途",
        "topics": ["测试"],
        "entities": {"organizations": [], "persons": [], "projects": [], "products": [], "models": []},
        "dates": {"issue_date": None, "signed_date": None, "expiry_date": None},
        "identifiers": {"document_number": None, "contract_number": contract_number},
        "version": None,
        "keywords": ["测试"],
        "basis": basis,
        "evidence": evidence,
        "needs_review": needs_review,
        "review_reasons": review_reasons,
    }


class FakeProvider:
    """Scriptable LLMProvider. Records every call's payload/system prompt/schema."""

    def __init__(
        self,
        responder: Callable[[dict[str, Any], dict[str, Any], int], Any] | None = None,
        *,
        available: bool = True,
        model: str = "fake-model",
    ) -> None:
        self.calls: list[dict[str, Any]] = []
        self.responder = responder or (lambda payload, schema, n: default_profile(payload))
        self.available = available
        self.model = model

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
            {
                "task": task,
                "system_prompt": system_prompt,
                "payload": payload,
                "schema": response_schema,
                "timeout_s": timeout_s,
            }
        )
        result = self.responder(payload, response_schema, len(self.calls))
        if isinstance(result, BaseException):
            raise result
        return StructuredResponse(
            task=task,
            data=result,
            raw_text=json.dumps(result, ensure_ascii=False),
            model=self.model,
            latency_s=0.01,
            usage={"prompt_tokens": 60, "completion_tokens": 40, "total_tokens": 100},
            attempts=1,
            repaired=False,
        )


class FakeOCR:
    def __init__(self, pages: list[str] | None = None, *, error: Exception | None = None, available: bool = True):
        self.pages = pages if pages is not None else ["识别文本 医疗设备采购合同 合同编号 HT-2026-001"]
        self.error = error
        self.available = available
        self.calls: list[str] = []

    def recognize_fileobj(self, fileobj: Any, filename: str) -> Any:
        self.calls.append(filename)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            pages=list(self.pages), model="fake-ocr", elapsed_s=0.01,
            raw_page_count=len(self.pages), job_id="fake-job",
        )


def copy_fixture(dest_dir: Path, fixture_name: str, dest_rel: str | None = None) -> Path:
    dest = dest_dir / (dest_rel or fixture_name)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(FIXTURES / fixture_name, dest)
    return dest


def write_file(dest_dir: Path, rel: str, content: str | bytes) -> Path:
    dest = dest_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        dest.write_bytes(content)
    else:
        dest.write_text(content, encoding="utf-8")
    return dest


def extract_fixture(
    tmp_path: Path,
    fixture: str | None = None,
    *,
    as_name: str | None = None,
    content: str | bytes | None = None,
    cfg: Any | None = None,
    ocr: Any | None = None,
    consent: bool = False,
):
    cfg = cfg or make_cfg(tmp_path)
    src = tmp_path / "src"
    src.mkdir(parents=True, exist_ok=True)
    if content is not None:
        write_file(src, as_name or "file.bin", content)
    else:
        copy_fixture(src, fixture, as_name)  # type: ignore[arg-type]
    records = scan_source(src, "t").records
    rec = next(r.to_dict() for r in records if r.original_name == (as_name or fixture))
    return extract_file(rec, cfg=cfg, source_root=str(src), ocr_client=ocr, consent_remote=consent)


def snapshot_tree(root: Path) -> dict[str, Any]:
    """Full snapshot of a tree: dirs, files with sha256/size/mtime."""
    out: dict[str, Any] = {"dirs": [], "files": {}}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        rel_dir = os.path.relpath(dirpath, root)
        if rel_dir != ".":
            out["dirs"].append(rel_dir)
        for name in sorted(filenames):
            p = Path(dirpath) / name
            rel = str(p.relative_to(root))
            if p.is_symlink():
                out["files"][rel] = {"symlink": os.readlink(p)}
            else:
                data = p.read_bytes()
                out["files"][rel] = {
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "size": len(data),
                    "mtime_ns": p.lstat().st_mtime_ns,
                }
    out["dirs"].sort()
    return out
