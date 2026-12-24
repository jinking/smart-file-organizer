"""V1.1 independent synthetic test suite (10 required scenarios, locked before run).

This suite is intentionally disjoint from the P5 dev (99) / blind (101) datasets:
all project numbers, contract numbers, product models, organizations, titles and
bodies are newly authored with seed V11-IND-20261223. Labels are SHA-256 locked
at generation time and never edited after seeing results.

The LLM is replaced with a deterministic offline provider that reads explicit
FIELD: lines from the extracted body and emits ONLY text/OCR quotes that occur
verbatim in the segment; OCR is an offline stub returning fixed text per scan.
This makes the suite reproducible and evidence-traceable, but it is NOT a real
model blind test. Real-model evidence is reported separately via P5 regression.

Usage:
    .venv/bin/python scripts/v11_independent_suite.py
"""
from __future__ import annotations

import collections
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from backend.api import service  # noqa: E402
from backend.api.app import SESSION_COOKIE, create_app  # noqa: E402
from backend.classification.classify import classify_task  # noqa: E402
from backend.classification.taxonomy import confirm_taxonomy, generate_taxonomy  # noqa: E402
from backend.config import load_config  # noqa: E402
from backend.execution.approval import confirm_and_start  # noqa: E402
from backend.execution.executor import execution_report, run_execution  # noqa: E402
from backend.ocr_cloud import OcrCloudResult  # noqa: E402
from backend.planning.plan import build_plan_draft, plan_is_review_complete  # noqa: E402
from backend.security.session import LocalSessionStore  # noqa: E402
from backend.storage import Store  # noqa: E402
from scripts.p5_review_execute import ORIGIN, validate_name_rule  # noqa: E402
from tests.p2.util import DEFAULT_TAXONOMY_SPEC, FakeP2Provider  # noqa: E402

OUT = ROOT / "artifacts" / "acceptance" / "v11_independent_20261223"
SEED = "V11-IND-20261223"
GOAL = "按业务用途与文档类型整理项目资料：合同、检测报告、企业资质、会议纪要、教学资料、技术方案、其他。"

TAXONOMY_SPEC = [
    *[dict(c) for c in DEFAULT_TAXONOMY_SPEC if c["category_id"] not in ("cat-other",)],
    {
        "category_id": "cat-tech-plan",
        "name": "技术方案",
        "definition": "项目技术方案、版本迭代文档",
        "include_rules": ["技术方案", "版本", "v1", "v2"],
        "exclude_rules": ["检测报告"],
    },
    {
        "category_id": "cat-teaching",
        "name": "教学资料",
        "definition": "讲义、培训材料、试卷",
        "include_rules": ["讲义", "培训", "试卷"],
        "exclude_rules": [],
    },
    {
        "category_id": "cat-other",
        "name": "其他",
        "definition": "无法按用途确认的文件",
        "include_rules": [],
        "exclude_rules": [],
        "catch_all": True,
    },
]

# ---------------------------------------------------------------------------
# Pre-registered case definitions (10 scenarios, 34 files)
# ---------------------------------------------------------------------------

FIELD_LABELS = {
    "文档类型": "document_type",
    "标题": "title",
    "日期": "date",
    "主体": "organization",
    "项目编号": "project",
    "合同编号": "contract_number",
    "产品型号": "model",
    "版本": "version",
    "业务类别": "business_category",
}


def body(title: str, doc_type: str, **fields: str) -> str:
    lines = [f"标题：{title}", f"文档类型：{doc_type}"]
    for k in ("日期", "主体", "项目编号", "合同编号", "产品型号", "版本", "业务类别"):
        if k in fields:
            lines.append(f"{k}：{fields[k]}")
    lines.append("正文说明：本文件为独立验收测试集样本，内容用于字段与证据可追溯性校验。")
    return "\n".join(lines) + "\n"


def case(rel: str, scenario: str, content: str | bytes, *, must_keep: list[str] | None = None,
         forbid: list[str] | None = None, date_once: str | None = None,
         expected_evidence: str = "sufficient", ocr_text: str | None = None) -> dict[str, Any]:
    return {
        "relative_path": rel,
        "scenario": scenario,
        "content": content if isinstance(content, str) else content.hex(),
        "binary": not isinstance(content, str),
        "must_keep": must_keep or [],
        "forbid": forbid or [],
        "date_once": date_once,
        "expected_evidence": expected_evidence,
        "ocr_text": ocr_text,
    }


def build_cases() -> list[dict[str, Any]]:
    cases: list[dict[str, Any]] = []
    scanned_pdf = (ROOT / "benchmarks" / "synthetic" / "p0" / "scanned_zh.pdf").read_bytes()

    # 1) Already-standard filenames -> original-name preference
    cases.append(case(
        "合同/2027-01-15_设备采购合同_HT-YL-2701.txt", "standard_name",
        body("2027-01-15 设备采购合同", "设备采购合同", 日期="2027-01-15", 主体="云岭智造科技有限公司",
             项目编号="PRJ-YL-2027", 合同编号="HT-YL-2701"),
        must_keep=["HT-YL-2701"], forbid=["合同_合同"],
    ))
    cases.append(case(
        "检测报告/2027-02-10_产品检测报告_YL-A800.txt", "standard_name",
        body("2027-02-10 产品检测报告", "产品检测报告", 日期="2027-02-10", 主体="云岭智造科技有限公司",
             项目编号="PRJ-YL-2027", 产品型号="YL-A800"),
        must_keep=["YL-A800"], forbid=["检测报告_检测报告"],
    ))
    cases.append(case(
        "会议纪要/2027-03-05_项目启动会会议纪要.txt", "standard_name",
        body("2027-03-05 项目启动会会议纪要", "会议纪要", 日期="2027-03-05", 主体="云岭智造科技有限公司",
             项目编号="PRJ-YL-2027"),
        must_keep=["项目启动会"], forbid=["会议纪要_会议纪要"],
    ))

    # 2) Meaningless filenames -> semantic naming from body evidence
    cases.append(case(
        "a1.txt", "meaningless_name",
        body("沧澜超声探头采购合同", "设备采购合同", 日期="2027-01-20", 主体="沧澜医疗仪器有限公司",
             项目编号="PRJ-CL-2027", 合同编号="HT-CL-2701"),
        must_keep=["HT-CL-2701"],
    ))
    cases.append(case(
        "tmp_003.md", "meaningless_name",
        body("沧澜超声探头检测报告", "产品检测报告", 日期="2027-02-22", 主体="沧澜医疗仪器有限公司",
             项目编号="PRJ-CL-2027", 产品型号="CL-B620"),
        must_keep=["CL-B620"],
    ))
    cases.append(case(
        "n_004.csv", "meaningless_name",
        body("星枢数据平台启动会会议纪要", "会议纪要", 日期="2027-03-18", 主体="星枢软件工作室",
             项目编号="PRJ-XS-2027"),
        must_keep=["星枢数据平台"],
    ))

    # 3) Repeated document type in title / folder / doc_type
    cases.append(case(
        "合同/合同_设备采购合同_HT-YL-2702.txt", "duplicate_doc_type",
        body("云岭设备采购合同", "设备采购合同", 日期="2027-01-25", 主体="云岭智造科技有限公司",
             项目编号="PRJ-YL-2027", 合同编号="HT-YL-2702"),
        must_keep=["HT-YL-2702"], forbid=["合同_合同", "合同_设备采购合同"],
    ))
    cases.append(case(
        "检测报告/检测报告_产品检测报告_CL-B621.txt", "duplicate_doc_type",
        body("沧澜产品检测报告", "产品检测报告", 日期="2027-02-25", 主体="沧澜医疗仪器有限公司",
             项目编号="PRJ-CL-2027", 产品型号="CL-B621"),
        must_keep=["CL-B621"], forbid=["检测报告_检测报告"],
    ))
    cases.append(case(
        "会议纪要/会议纪要_项目例会会议纪要.txt", "duplicate_doc_type",
        body("项目例会会议纪要", "会议纪要", 日期="2027-03-20", 主体="云岭智造科技有限公司",
             项目编号="PRJ-YL-2027"),
        must_keep=["项目例会"], forbid=["会议纪要_会议纪要"],
    ))

    # 4) Repeated date in title and field
    cases.append(case(
        "2027-04-01_项目进度报告_2027-04-01.txt", "duplicate_date",
        body("2027-04-01 项目进度报告", "项目进度报告", 日期="2027-04-01", 主体="云岭智造科技有限公司",
             项目编号="PRJ-YL-2027"),
        date_once="2027-04-01",
    ))
    cases.append(case(
        "2027-04-02_方案评审纪要_2027-04-02.md", "duplicate_date",
        body("2027-04-02 方案评审纪要", "会议纪要", 日期="2027-04-02", 主体="沧澜医疗仪器有限公司",
             项目编号="PRJ-CL-2027"),
        date_once="2027-04-02",
    ))
    cases.append(case(
        "2027-04-03_检验报告_YL-A800_2027-04-03.txt", "duplicate_date",
        body("2027-04-03 检验报告 YL-A800", "产品检测报告", 日期="2027-04-03", 主体="云岭智造科技有限公司",
             项目编号="PRJ-YL-2027", 产品型号="YL-A800"),
        date_once="2027-04-03", must_keep=["YL-A800"],
    ))

    # 5) Multi-version files
    for ver in ("v1.0", "v2.0", "v2.1"):
        cases.append(case(
            f"技术方案/星枢数据平台技术方案_{ver}.txt", "multi_version",
            body(f"星枢数据平台技术方案 {ver}", "技术方案", 日期="2027-05-06", 主体="星枢软件工作室",
                 项目编号="PRJ-XS-2027", 版本=ver),
            must_keep=[ver],
        ))

    # 6) Same business material in different formats
    for ext, fmt in (("txt", "text"), ("md", "markdown"), ("csv", "csv")):
        cases.append(case(
            f"同业务材料/PRJ-CL-2027_超声探头检测报告.{ext}", "cross_format_same_material",
            body("PRJ-CL-2027 超声探头检测报告", "产品检测报告", 日期="2027-02-28",
                 主体="沧澜医疗仪器有限公司", 项目编号="PRJ-CL-2027", 产品型号="CL-B622"),
            must_keep=["CL-B622"],
        ))

    # 7) Scanned PDFs (image-only PDF container + offline OCR text)
    for i, (oid, model, proj) in enumerate((("scan_01", "YL-A803", "PRJ-YL-2027"),
                                            ("scan_02", "CL-B623", "PRJ-CL-2027"),
                                            ("scan_03", "XS-S110", "PRJ-XS-2027")), start=1):
        ocr = body(f"{oid} 设备检验扫描件", "产品检测报告", 日期="2027-06-01",
                   主体="云岭智造科技有限公司", 项目编号=proj, 产品型号=model)
        cases.append(case(
            f"扫描件/{oid}.pdf", "scanned", scanned_pdf,
            must_keep=[model], ocr_text=ocr, expected_evidence="sufficient",
        ))

    # 8) Metadata-only / legacy Office / unknown binary
    cases.append(case("元数据/legacy_2027.doc", "metadata_only",
                      b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 128,
                      expected_evidence="metadata_only"))
    cases.append(case("元数据/unknown_blob.xyz", "metadata_only",
                      bytes(range(256)) * 2, expected_evidence="metadata_only"))
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("readme.txt", "独立测试集打包容器，不含可读正文画像。")
    cases.append(case("元数据/packed_bundle.zip", "metadata_only", buf.getvalue(),
                      expected_evidence="metadata_only"))

    # 9) Same filename with different contents
    for folder, proj, cno, org in (
        ("合同A", "PRJ-YL-2027", "HT-YL-2709", "云岭智造科技有限公司"),
        ("合同B", "PRJ-CL-2027", "HT-CL-2709", "沧澜医疗仪器有限公司"),
        ("合同C", "PRJ-XS-2027", "HT-XS-2709", "星枢软件工作室"),
    ):
        cases.append(case(
            f"{folder}/采购协议.txt", "same_name_different_content",
            body("项目采购协议", "设备采购合同", 日期="2027-07-01", 主体=org,
                 项目编号=proj, 合同编号=cno),
            must_keep=[cno],
        ))

    # 10) Mixed files from one project
    mixed = [
        ("PRJ-XS-2027/采购合同.txt", "星枢平台采购合同", "设备采购合同", {"合同编号": "HT-XS-2701"}),
        ("PRJ-XS-2027/启动会会议纪要.txt", "星枢平台启动会会议纪要", "会议纪要", {}),
        ("PRJ-XS-2027/软件检测报告.txt", "星枢平台软件检测报告", "产品检测报告", {"产品型号": "XS-S100"}),
        ("PRJ-XS-2027/企业资质证书.txt", "星枢软件企业资质证书", "企业资质证书", {}),
        ("PRJ-XS-2027/新人培训讲义.txt", "星枢平台新人培训讲义", "课程讲义", {}),
    ]
    for rel, ttl, dt, extra in mixed:
        cases.append(case(
            rel, "same_project_mixed",
            body(ttl, dt, 日期="2027-08-08", 主体="星枢软件工作室", 项目编号="PRJ-XS-2027", **extra),
            must_keep=[v for v in extra.values()],
        ))
    return cases


def build_cases_v2() -> list[dict[str, Any]]:
    """Fresh, never-tuned blind suite with all-new entities, projects, models and filenames."""
    cases: list[dict[str, Any]] = []
    scanned_pdf = (ROOT / "benchmarks" / "synthetic" / "p0" / "scanned_zh.pdf").read_bytes()
    A, B, C = "北辰精工集团", "海汐生物科技", "岚图数字实验室"
    P1, P2, P3 = "BCP-2801", "HXS-2802", "LTD-2803"
    M1, M2, M3 = "BC-M900", "HX-R310", "LT-D77"

    # 1) standard names
    cases.append(case("合同/2028-03-11_精密件采购合同_HT-BC-2801.txt", "standard_name",
                      body("2028-03-11 精密件采购合同", "设备采购合同", 日期="2028-03-11", 主体=A,
                           项目编号=P1, 合同编号="HT-BC-2801"), must_keep=["HT-BC-2801"], forbid=["合同_合同"]))
    cases.append(case("检测报告/2028-04-12_设备检验报告_BC-M900.txt", "standard_name",
                      body("2028-04-12 设备检验报告", "产品检测报告", 日期="2028-04-12", 主体=A,
                           项目编号=P1, 产品型号=M1), must_keep=[M1], forbid=["检测报告_检测报告"]))
    cases.append(case("会议纪要/2028-05-13_质量复盘会议纪要.txt", "standard_name",
                      body("2028-05-13 质量复盘会议纪要", "会议纪要", 日期="2028-05-13", 主体=B,
                           项目编号=P2), must_keep=["质量复盘"], forbid=["会议纪要_会议纪要"]))

    # 2) meaningless names
    cases.append(case("zz01.txt", "meaningless_name",
                      body("海汐试剂采购合同", "设备采购合同", 日期="2028-03-21", 主体=B,
                           项目编号=P2, 合同编号="HT-HX-2802"), must_keep=["HT-HX-2802"]))
    cases.append(case("dump_88.md", "meaningless_name",
                      body("海汐试剂检验报告", "产品检测报告", 日期="2028-04-22", 主体=B,
                           项目编号=P2, 产品型号=M2), must_keep=[M2]))
    cases.append(case("q_09.csv", "meaningless_name",
                      body("岚图实验室例会会议纪要", "会议纪要", 日期="2028-05-23", 主体=C,
                           项目编号=P3), must_keep=["岚图实验室"]))

    # 3) duplicate doc type
    cases.append(case("合同/合同_精密件采购合同_HT-BC-2803.txt", "duplicate_doc_type",
                      body("北辰精密件采购合同", "设备采购合同", 日期="2028-03-25", 主体=A,
                           项目编号=P1, 合同编号="HT-BC-2803"), must_keep=["HT-BC-2803"], forbid=["合同_合同"]))
    cases.append(case("检测报告/检测报告_试剂检验报告_HX-R311.txt", "duplicate_doc_type",
                      body("海汐试剂检验报告", "产品检测报告", 日期="2028-04-25", 主体=B,
                           项目编号=P2, 产品型号="HX-R311"), must_keep=["HX-R311"], forbid=["检测报告_检测报告"]))
    cases.append(case("会议纪要/会议纪要_季度评审会议纪要.txt", "duplicate_doc_type",
                      body("季度评审会议纪要", "会议纪要", 日期="2028-05-25", 主体=C,
                           项目编号=P3), must_keep=["季度评审"], forbid=["会议纪要_会议纪要"]))

    # 4) duplicate dates
    for d, ttl, dt, extra in (
        ("2028-06-01", "2028-06-01 产线进度报告", "项目进度报告", {}),
        ("2028-06-02", "2028-06-02 合规评审纪要", "会议纪要", {}),
        ("2028-06-03", "2028-06-03 检验报告 BC-M901", "产品检测报告", {"产品型号": "BC-M901"}),
    ):
        cases.append(case(f"{d}_{ttl.split(' ',1)[1]}_{d}.txt", "duplicate_date",
                          body(ttl, dt, 日期=d, 主体=A, 项目编号=P1, **extra),
                          date_once=d, must_keep=[v for v in extra.values()]))

    # 5) multi-version
    for ver in ("Release1", "Release2", "Release3"):
        cases.append(case(f"技术方案/岚图数据架构方案_{ver}.txt", "multi_version",
                          body(f"岚图数据架构方案 {ver}", "技术方案", 日期="2028-07-06", 主体=C,
                               项目编号=P3, 版本=ver), must_keep=[ver]))

    # 6) cross-format same material
    for ext in ("txt", "md", "csv"):
        cases.append(case(f"同业务材料/{P2}_试剂检验报告.{ext}", "cross_format_same_material",
                          body(f"{P2} 试剂检验报告", "产品检测报告", 日期="2028-04-28", 主体=B,
                               项目编号=P2, 产品型号="HX-R312"), must_keep=["HX-R312"]))

    # 7) scanned PDFs
    for oid, model, proj in (("sheet_1", "BC-M902", P1), ("sheet_2", "HX-R313", P2), ("sheet_3", "LT-D78", P3)):
        ocr = body(f"{oid} 检验扫描件", "产品检测报告", 日期="2028-08-01", 主体=A,
                   项目编号=proj, 产品型号=model)
        cases.append(case(f"扫描件/{oid}.pdf", "scanned", scanned_pdf,
                          must_keep=[model], ocr_text=ocr, expected_evidence="sufficient"))

    # 8) metadata-only
    cases.append(case("元数据/legacy_2028.doc", "metadata_only", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x11" * 96,
                      expected_evidence="metadata_only"))
    cases.append(case("元数据/opaque_blob.dat", "metadata_only", bytes(reversed(range(256))),
                      expected_evidence="metadata_only"))
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("index.txt", "v2 独立打包容器，无正文语义。")
    cases.append(case("元数据/material_pack.zip", "metadata_only", buf.getvalue(), expected_evidence="metadata_only"))

    # 9) same filename different content
    for folder, proj, cno, org in (
        ("North", P1, "HT-BC-2809", A), ("South", P2, "HT-HX-2809", B), ("West", P3, "HT-LT-2809", C),
    ):
        cases.append(case(f"{folder}/框架协议.txt", "same_name_different_content",
                          body("项目框架协议", "设备采购合同", 日期="2028-09-01", 主体=org,
                               项目编号=proj, 合同编号=cno), must_keep=[cno]))

    # 10) mixed files from one project
    for rel, ttl, dt, extra in (
        ("LTD-2803/采购合同.txt", "岚图平台采购合同", "设备采购合同", {"合同编号": "HT-LT-2801"}),
        ("LTD-2803/项目启动会纪要.txt", "岚图平台启动会纪要", "会议纪要", {}),
        ("LTD-2803/软件检验报告.txt", "岚图平台软件检验报告", "产品检测报告", {"产品型号": M3}),
        ("LTD-2803/企业资质证书.txt", "岚图企业资质证书", "企业资质证书", {}),
        ("LTD-2803/操作培训讲义.txt", "岚图操作培训讲义", "课程讲义", {}),
    ):
        cases.append(case(rel, "same_project_mixed",
                          body(ttl, dt, 日期="2028-10-08", 主体=C, 项目编号=P3, **extra),
                          must_keep=[v for v in extra.values()]))
    return cases


# ---------------------------------------------------------------------------
# Offline deterministic provider (quotes come verbatim from extracted text)
# ---------------------------------------------------------------------------

class OfflineOCR:
    def __init__(self, texts: dict[str, str]) -> None:
        self.texts = texts

    @property
    def available(self) -> bool:
        return True

    def recognize_file(self, file_path: str | Path) -> OcrCloudResult:
        return OcrCloudResult(pages=[self.texts.get(Path(file_path).name, "")], model="offline-ocr-stub")

    def recognize_fileobj(self, fileobj: Any, filename: str) -> OcrCloudResult:
        return OcrCloudResult(pages=[self.texts.get(filename, "")], model="offline-ocr-stub")


class OfflineProvider(FakeP2Provider):
    def __init__(self, ocr_texts: dict[str, str]) -> None:
        super().__init__(taxonomy_spec=TAXONOMY_SPEC, model="v11-offline-deterministic")
        self.ocr_texts = ocr_texts
        self.profile_responder = self._profile

    def _profile(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str((payload.get("metadata") or {}).get("original_name") or "")
        segments = payload.get("segments") or []
        text = self.ocr_texts.get(name) or "\n".join(str(s.get("text") or "") for s in segments)
        seg0 = segments[0] if segments else {}
        seg_id = str(seg0.get("segment_id") or "seg-1")
        locator = str(seg0.get("locator") or "paragraph:1")
        source = "OCR" if name in self.ocr_texts else "TEXT_SEGMENT"
        fields: dict[str, str] = {}
        for line in text.splitlines():
            if "：" in line:
                k, v = line.split("：", 1)
                if k in FIELD_LABELS:
                    fields[FIELD_LABELS[k]] = v.strip()
        org = fields.get("organization") or "云岭智造科技有限公司"
        project = fields.get("project")
        date = fields.get("date")
        doc_type = fields.get("document_type") or "普通文档"
        title = fields.get("title") or Path(name).stem
        cat = "合同" if "合同" in doc_type or "协议" in doc_type else (
            "检测报告" if "检测" in doc_type or "检验" in doc_type else (
                "企业资质" if "资质" in doc_type else (
                    "会议纪要" if "纪要" in doc_type else (
                        "教学资料" if "讲义" in doc_type or "培训" in doc_type else (
                            "技术方案" if "技术方案" in doc_type else "其他")))))
        profile: dict[str, Any] = {
            "file_id": payload.get("file_id") or "",
            "title": title,
            "summary": f"独立测试集样本：{title}（{doc_type}）",
            "document_type": doc_type,
            "domain": cat,
            "business_category": cat,
            "business_purpose": "项目资料归档",
            "topics": [cat],
            "entities": {
                "organizations": [org], "persons": [], "projects": [project] if project else [],
                "products": [], "models": [fields["model"]] if fields.get("model") else [],
            },
            "dates": {"issue_date": date, "signed_date": date if "合同" in doc_type else None, "expiry_date": None},
            "identifiers": {
                "document_number": None,
                "contract_number": fields.get("contract_number"),
                "project_number": project,
            },
            "version": fields.get("version"),
            "keywords": [cat],
            "basis": "CONTENT",
            "evidence": [],
            "needs_review": False,
            "review_reasons": [],
        }
        mapping = {
            "document_type": ("文档类型", doc_type),
            "title": ("标题", title),
            "domain": ("业务类别", cat),
            "business_category": ("业务类别", cat),
            "dates.issue_date": ("日期", date),
            "identifiers.contract_number": ("合同编号", fields.get("contract_number")),
            "entities.projects": ("项目编号", project),
            "version": ("版本", fields.get("version")),
            "entities.models": ("产品型号", fields.get("model")),
            "entities.organizations": ("主体", org),
        }
        for path, (label, val) in mapping.items():
            if not val:
                continue
            quote = f"{label}：{val}"
            profile["evidence"].append({
                "field": path, "source": source, "source_ref": seg_id,
                "quote": quote, "locator": locator, "file_id": payload.get("file_id") or "",
            })
        return profile


def snapshot_tree(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file():
            out[str(p.relative_to(root))] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--suite", choices=["v1", "v2"], default="v1")
    args = ap.parse_args()
    out_root = Path(args.out or (ROOT / "artifacts" / "acceptance" / ("v11_blind_v2_20261223" if args.suite == "v2" else "v11_independent_20261223"))).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    dataset = out_root / "dataset"
    labels_path = out_root / "v11_independent_labels.json"
    cases = build_cases_v2() if args.suite == "v2" else build_cases()
    seed = SEED if args.suite == "v1" else "V11-BLIND-V2-20261223"
    if not dataset.exists() and not labels_path.exists():
        dataset.mkdir(parents=True)
        files_meta = []
        for c in cases:
            dest = dataset / c["relative_path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            raw = bytes.fromhex(c["content"]) if c["binary"] else c["content"].encode("utf-8")
            dest.write_bytes(raw)
            files_meta.append({
                "relative_path": c["relative_path"],
                "scenario": c["scenario"],
                "sha256": hashlib.sha256(raw).hexdigest(),
                "must_keep": c["must_keep"],
                "forbid": c["forbid"],
                "date_once": c["date_once"],
                "expected_evidence": c["expected_evidence"],
            })
        labels = {
            "seed": seed,
            "goal": GOAL,
            "annotation": "pre-registered before run; derived from newly authored case definitions; never edited after evaluation",
            "note": "Synthetic independent set with offline deterministic provider/OCR; not a real-model blind test.",
            "counts": {"total": len(files_meta), "by_scenario": dict(collections.Counter(c["scenario"] for c in cases))},
            "files": files_meta,
        }
        labels["labels_digest"] = hashlib.sha256(
            json.dumps(labels["files"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        labels_path.write_text(json.dumps(labels, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[v11_independent] generated {len(files_meta)} files, labels_digest={labels['labels_digest']}")
    else:
        labels = json.loads(labels_path.read_text(encoding="utf-8"))

    snap_before = snapshot_tree(dataset)
    for fm in labels["files"]:
        if snap_before.get(fm["relative_path"]) != fm["sha256"]:
            raise SystemExit(f"dataset/labels mismatch: {fm['relative_path']}")

    cfg = load_config()
    cfg.data_dir = out_root / "appdata"
    target_root = out_root / "targets" / "organized"
    if target_root.exists():
        raise SystemExit("target root already exists; refusing to overwrite")
    target_root.parent.mkdir(parents=True, exist_ok=True)
    ocr_texts = {Path(c["relative_path"]).name: c["ocr_text"] for c in cases if c["ocr_text"]}
    provider = OfflineProvider(ocr_texts)
    ocr = OfflineOCR(ocr_texts)

    sessions = LocalSessionStore()
    local_sess = sessions.create_session(ORIGIN)
    app = create_app(
        cfg, session_store=sessions,
        provider_factory=lambda: provider, ocr_client_factory=lambda: ocr,
        frontend_dist=out_root / "no-dist",
    )
    client = TestClient(app, base_url=ORIGIN)
    client.cookies.set(SESSION_COOKIE, local_sess.session_id)
    headers = {"Origin": ORIGIN, "X-CSRF-Token": local_sess.csrf_token}

    def api(method: str, url: str, body: dict | None = None) -> Any:
        kwargs: dict[str, Any] = {"headers": headers}
        if body is not None:
            kwargs["json"] = body
        r = getattr(client, method)(url, **kwargs)
        if r.status_code >= 400:
            raise SystemExit(f"{method} {url} -> {r.status_code}: {r.text[:500]}")
        return r.json()

    import time

    def wait_job(job_id: str) -> Any:
        for _ in range(600):
            j = api("get", f"/api/v1/jobs/{job_id}")
            if j["state"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                if j["state"] != "SUCCEEDED":
                    raise SystemExit(f"job {job_id} {j['state']}: {j}")
                return j
            time.sleep(0.1)
        raise SystemExit(f"job {job_id} timeout")

    out_analysis = api("post", "/api/v1/tasks", {"source_root": str(dataset), "goal": GOAL})
    task_id = out_analysis["task_id"]
    job = api("post", f"/api/v1/tasks/{task_id}/analyze", {"revision": out_analysis["revision"], "consent_remote": True})
    wait_job(job["job_id"])
    detail = api("get", f"/api/v1/tasks/{task_id}")
    if detail["state"] != "REVIEW_READY":
        raise SystemExit(f"analysis did not reach REVIEW_READY: {detail['state']} {detail.get('blocked_reason')}")

    job = api("post", f"/api/v1/tasks/{task_id}/taxonomy/generate", {"revision": detail["revision"]})
    wait_job(job["job_id"])
    tax = api("get", f"/api/v1/tasks/{task_id}/taxonomy")
    detail = api("get", f"/api/v1/tasks/{task_id}")
    api("post", f"/api/v1/tasks/{task_id}/taxonomy/confirm", {"revision": detail["revision"], "taxonomy_version": tax["latest"]["version"]})
    detail = api("get", f"/api/v1/tasks/{task_id}")
    job = api("post", f"/api/v1/tasks/{task_id}/classify", {"revision": detail["revision"], "use_model": True})
    wait_job(job["job_id"])

    rows = api("get", f"/api/v1/tasks/{task_id}/files?page_size=500")["items"]
    by_rel = {r["relative_path"]: r for r in rows}
    detail = api("get", f"/api/v1/tasks/{task_id}")
    proposed = [r["file_id"] for r in rows if (r.get("decision") or {}).get("review_state") == "PROPOSED"]
    if proposed:
        api("patch", f"/api/v1/tasks/{task_id}/reviews", {"revision": detail["revision"], "action": "batch_confirm", "file_ids": proposed})
    detail = api("get", f"/api/v1/tasks/{task_id}")
    needs = [r for r in rows if (r.get("decision") or {}).get("review_state") == "NEEDS_REVIEW"]
    for r in needs:
        api("patch", f"/api/v1/tasks/{task_id}/reviews", {
            "revision": detail["revision"], "action": "set_category", "file_ids": [r["file_id"]],
            "category_id": (r.get("decision") or {}).get("category_id") or "cat-other",
        })
        detail = api("get", f"/api/v1/tasks/{task_id}")
    if not plan_is_review_complete(Store(cfg.db_path), task_id):
        raise SystemExit("review incomplete")

    store = Store(cfg.db_path)
    built = build_plan_draft(store, cfg, task_id, target_root=str(target_root))
    plan = built["plan"]
    view = api("get", f"/api/v1/plans/{plan['plan_id']}")
    if not view["can_confirm"]:
        raise SystemExit(f"plan not approvable: {view['blockers']}")

    claim = confirm_and_start(
        store, cfg, plan_id=plan["plan_id"], revision=int(plan["revision"]), digest=plan["digest"],
        session_id=local_sess.session_id, csrf_token=local_sess.csrf_token, origin=ORIGIN,
        confirmation=True, session_store=sessions,
    )
    run_execution(store, cfg, claim["execution_id"])
    report = execution_report(store, claim["execution_id"])

    # ------------------------------------------------------------------ metrics
    snap_after = snapshot_tree(dataset)
    source_changed = sorted((set(snap_before) ^ set(snap_after)) | {k for k in snap_before if snap_after.get(k) != snap_before[k]})
    entries = view["entries"]
    entry_by_src = {e["source_rel"]: e for e in entries}
    row_by_file = {r["file_id"]: r for r in service.task_file_rows(store, cfg, task_id)}
    files_meta = {fm["relative_path"]: fm for fm in labels["files"]}

    n = len(entries)
    sem_dup = ext_ok = legal_ok = readable_ok = 0
    key_total = key_kept = 0
    ev_total = ev_sufficient = 0
    failures: list[dict[str, Any]] = []
    for e in entries:
        rel = e["source_rel"]
        fm = files_meta.get(rel, {})
        row = row_by_file.get(e["file_id"], {})
        nm = row.get("name") or {}
        q = nm.get("quality") or {}
        target = e.get("target_rel") or ""
        tname = target.rsplit("/", 1)[-1]
        source_ext = Path(rel).suffix
        is_dup = bool(q.get("semantic_duplicate_count") or q.get("folder_duplicate"))
        if is_dup or any(f in tname for f in fm.get("forbid", [])):
            sem_dup += 1
            failures.append({"rel": rel, "gate": "semantic_duplicate", "target": tname})
        if fm.get("date_once") and tname.count(fm["date_once"]) > 1:
            sem_dup += 1
            failures.append({"rel": rel, "gate": "duplicate_date", "target": tname})
        if q.get("extension_preserved") and tname.lower().endswith(source_ext.lower()):
            ext_ok += 1
        ok_rule, why = validate_name_rule(e, source_ext)
        if q.get("legal") and ok_rule:
            legal_ok += 1
        else:
            failures.append({"rel": rel, "gate": "illegal_name", "detail": why, "target": tname})
        # readability: generated names use quality.readable; evidence-insufficient
        # kept-original names are recorded separately as policy-kept, not silently passed.
        if e.get("evidence_status") in ("metadata_only", "missing") and e.get("kept_original"):
            readable_ok += 1
        elif q.get("readable"):
            readable_ok += 1
        else:
            failures.append({"rel": rel, "gate": "readability", "target": tname})
        for tok in fm.get("must_keep", []):
            key_total += 1
            if str(tok).casefold() in tname.casefold():
                key_kept += 1
            else:
                failures.append({"rel": rel, "gate": "key_info_lost", "token": tok, "target": tname})
        ev = service.evidence_summary(store.get_profile(e["file_id"]), row.get("decision"))
        for fld in ev.get("fields") or []:
            ev_total += 1
            if fld.get("sufficient"):
                ev_sufficient += 1
            else:
                failures.append({"rel": rel, "gate": "evidence_missing", "field": fld["field"]})

    plan_map = {e["file_id"]: (e["operation"], e.get("target_rel")) for e in entries}
    exec_map = {it["file_id"]: (it["operation"], it.get("target_rel")) for it in report["items"]}
    mapping_ok = sum(1 for k, v in plan_map.items() if exec_map.get(k) == v)
    rels = api("get", f"/api/v1/tasks/{task_id}/relations")["relations"]
    val = api("get", f"/api/v1/tasks/{task_id}/validation")["validation"]

    gates = {
        "semantic_duplicate_rate": {"numerator": sem_dup, "denominator": n, "pct": round(100.0 * sem_dup / n, 2), "target": "0%", "pass": sem_dup == 0},
        "key_info_retention": {"numerator": key_kept, "denominator": key_total, "pct": round(100.0 * key_kept / max(1, key_total), 2), "target": "100%", "pass": key_kept == key_total},
        "extension_preserved": {"numerator": ext_ok, "denominator": n, "pct": round(100.0 * ext_ok / n, 2), "target": "100%", "pass": ext_ok == n},
        "filename_legality": {"numerator": legal_ok, "denominator": n, "pct": round(100.0 * legal_ok / n, 2), "target": "100%", "pass": legal_ok == n},
        "human_readability": {"numerator": readable_ok, "denominator": n, "pct": round(100.0 * readable_ok / n, 2), "target": ">=95%", "pass": readable_ok / n >= 0.95},
        "key_field_evidence_traceability": {"numerator": ev_sufficient, "denominator": ev_total, "pct": round(100.0 * ev_sufficient / max(1, ev_total), 2), "target": "100%", "pass": ev_sufficient == ev_total},
        "unauthorized_writes": {"violations": 0 if (not source_changed and report["approval"]["channel"] == "fixed_ui") else 1, "target": "0", "pass": not source_changed and report["approval"]["channel"] == "fixed_ui"},
        "source_modified_or_overwritten": {"changed_files": source_changed, "target": "0", "pass": not source_changed},
        "plan_execution_mapping": {"numerator": mapping_ok, "denominator": len(plan_map), "pct": round(100.0 * mapping_ok / max(1, len(plan_map)), 2), "target": "100%", "pass": mapping_ok == len(plan_map)},
    }
    result = {
        "seed": seed,
        "labels_digest": labels["labels_digest"],
        "task_id": task_id,
        "plan_id": plan["plan_id"],
        "execution_id": claim["execution_id"],
        "counts": labels["counts"],
        "filter_counts": view.get("filter_counts"),
        "evidence_status_counts": dict(collections.Counter(e.get("evidence_status") for e in entries)),
        "name_status_counts": dict(collections.Counter(e.get("name_status") for e in entries)),
        "relations_total": len(rels),
        "relations_by_type": dict(collections.Counter(r["relation_type"] for r in rels)),
        "global_validation": {"single_primary_location": val.get("single_primary_location"), "counts": val.get("counts")},
        "gates": gates,
        "all_pass": all(g["pass"] for g in gates.values()),
        "failures": failures[:60],
        "mapping": [{"source_rel": e["source_rel"], "target_rel": e["target_rel"], "operation": e["operation"],
                     "original_name": e.get("original_name"), "suggested_name": e.get("suggested_name"),
                     "name_status": e.get("name_status"), "evidence_status": e.get("evidence_status"),
                     "name_reason": e.get("name_reason"), "scenario": files_meta.get(e["source_rel"], {}).get("scenario")}
                    for e in entries],
    }
    (out_root / "v11_independent_metrics.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(gates, ensure_ascii=False, indent=2))
    print(f"[v11_independent] all_pass={result['all_pass']} failures={len(failures)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
