"""Deterministic offline LLM provider for P4 API and browser E2E tests.

Only synthetic fixtures are used. The provider is injected into the app factory
by test harnesses; the production `organizer serve` command always builds the
configured real provider and never imports this module.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.p1.util import FIXTURES, default_profile
from tests.p2.util import FakeP2Provider

# Synthetic dataset for API/E2E tests (same shape as the P3 acceptance dataset).
DEFAULT_DATASET: dict[str, Any] = {
    "合同/设备采购合同.docx": ("fixture", "contract_zh.docx"),
    "合同/维保服务合同.txt": (
        "text",
        "维保服务合同\n合同编号：HT-2026-002\n甲方：北京星河科技有限公司\n乙方：上海明远医疗设备有限公司\n"
        "服务内容：彩色多普勒超声诊断仪年度维护保养，服务期限 2026-12-01 至 2027-11-30。\n",
    ),
    "检测报告/超声诊断仪检测报告.txt": (
        "text",
        "产品检测报告\n检测编号：JC-2026-088\n产品型号：XH-9000\n检测结论：合格。\n",
    ),
    "会议纪要/项目启动会纪要.txt": (
        "text",
        "会议纪要\n时间：2026-12-01\n主题：医疗设备采购项目启动会\n参会：北京星河科技有限公司\n",
    ),
    "资质/营业执照.txt": ("text", "营业执照\n统一社会信用代码：91110108MA01ABCD1X\n名称：北京星河科技有限公司\n"),
    "未知/blob.xyz": ("binary", b"\x80\x81\xff\xfe\x00\x90" * 20),
    "Demo.app/Contents/info.txt": ("text", "bundle inner"),
}


def write_dataset(base: Path, spec: dict[str, Any] | None = None, *, name: str = "dataset") -> Path:
    src = base / name
    src.mkdir(parents=True, exist_ok=True)
    for rel, (kind, payload) in (spec or DEFAULT_DATASET).items():
        dest = src / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if kind == "fixture":
            dest.write_bytes((FIXTURES / payload).read_bytes())
        elif isinstance(payload, bytes):
            dest.write_bytes(payload)
        else:
            dest.write_text(payload, encoding="utf-8")
    return src


class WorkbenchProvider(FakeP2Provider):
    """Scripted provider for document_profile, taxonomy and classify_file."""

    def __init__(self) -> None:
        super().__init__()
        self.profile_responder = self._profile

    @staticmethod
    def _profile(payload: dict[str, Any]) -> dict[str, Any]:
        p = default_profile(payload)
        name = payload["metadata"]["original_name"]
        stem = Path(name).stem
        if "维保" in name:
            doc_type = "维保服务合同"
        elif "合同" in name:
            doc_type = "医疗设备采购合同"
        elif "检测报告" in name:
            doc_type = "产品检测报告"
        elif "会议纪要" in name:
            doc_type = "会议纪要"
        elif "营业执照" in name:
            doc_type = "营业执照"
        else:
            doc_type = "说明文档"
        p["document_type"] = doc_type
        if p.get("basis") == "CONTENT":
            p["title"] = stem
        return p


def provider_factory() -> WorkbenchProvider:
    return WorkbenchProvider()
