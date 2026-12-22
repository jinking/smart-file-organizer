"""Generate synthetic Chinese fixtures for P0 dependency verification.

All files are synthetic and contain no personal data.
Usage: .venv/bin/python scripts/make_synthetic_fixtures.py [out_dir]
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from docx import Document
from openpyxl import Workbook
from pptx import Presentation
from pptx.util import Inches, Pt
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

SONGTI = "/System/Library/Fonts/Supplemental/Songti.ttc"


def make_pdf(path: Path, pages: list[list[str]]) -> None:
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    c = canvas.Canvas(str(path))
    for lines in pages:
        c.setFont("STSong-Light", 18)
        c.drawString(72, 770, lines[0])
        c.setFont("STSong-Light", 12)
        y = 735
        for line in lines[1:]:
            c.drawString(72, y, line)
            y -= 24
        c.showPage()
    c.save()


def make_image(path: Path, lines: list[str], size=(1200, 360)) -> None:
    font_path = SONGTI if Path(SONGTI).exists() else "/System/Library/Fonts/STHeiti Light.ttc"
    font = ImageFont.truetype(font_path, 44, index=0 if font_path == SONGTI else 0)
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    y = 40
    for line in lines:
        draw.text((50, y), line, font=font, fill="black")
        y += 90
    img.save(path)


def build(out: Path) -> dict[str, str]:
    out.mkdir(parents=True, exist_ok=True)
    info: dict[str, str] = {}

    normal_lines = [
        "设备采购合同",
        "合同编号：HT-2026-001",
        "甲方：北京星河科技有限公司",
        "乙方：上海明远医疗设备有限公司",
        "采购标的：彩色多普勒超声诊断仪，型号 XH-9000，数量 2 台。",
        "合同总金额：人民币 1,280,000 元。",
    ]
    make_pdf(out / "normal_zh.pdf", [normal_lines])
    info["normal_zh.pdf"] = "text PDF, STSong-Light CID font"

    scan_lines = ["医疗设备采购合同", "合同编号：HT-2026-001", "彩色多普勒超声诊断仪 型号 XH-9000"]
    make_image(out / "scan_zh.png", scan_lines)
    Image.open(out / "scan_zh.png").convert("RGB").save(out / "scanned_zh.pdf", "PDF", resolution=150.0)
    info["scanned_zh.pdf"] = "image-only scanned PDF generated from scan_zh.png"
    info["scan_zh.png"] = "Chinese text image"

    # Mixed PDF: page 1 text, page 2 scanned image.
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    c = canvas.Canvas(str(out / "mixed_zh.pdf"))
    c.setFont("STSong-Light", 18)
    c.drawString(72, 770, "混合扫描文件：产品检测报告")
    c.setFont("STSong-Light", 12)
    c.drawString(72, 735, "本页为可提取文本页，检测编号 JC-2026-088，产品型号 XH-9000。")
    c.showPage()
    c.drawImage(str(out / "scan_zh.png"), 72, 500, width=450, height=135)
    c.showPage()
    c.save()
    info["mixed_zh.pdf"] = "page1 text + page2 image"

    # DOCX
    doc = Document()
    doc.add_heading("医疗设备采购合同", level=1)
    doc.add_paragraph("合同编号：HT-2026-001")
    doc.add_paragraph("甲方：北京星河科技有限公司；乙方：上海明远医疗设备有限公司。")
    doc.add_paragraph("采购彩色多普勒超声诊断仪 2 台，型号 XH-9000，合同金额 1,280,000 元。")
    doc.save(out / "contract_zh.docx")
    info["contract_zh.docx"] = "python-docx synthetic"

    # XLSX
    wb = Workbook()
    ws = wb.active
    ws.title = "报价明细"
    ws.append(["序号", "设备名称", "型号", "数量", "单价", "小计"])
    ws.append([1, "彩色多普勒超声诊断仪", "XH-9000", 2, 640000, 1280000])
    ws.append([2, "便携式监护仪", "PM-200", 5, 8000, 40000])
    wb.save(out / "budget_zh.xlsx")
    info["budget_zh.xlsx"] = "openpyxl synthetic"

    # PPTX
    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[1])
    slide.shapes.title.text = "项目验收汇报"
    body = slide.placeholders[1].text_frame
    body.text = "北京星河科技有限公司"
    p = body.add_paragraph()
    p.text = "医疗设备采购项目，设备型号 XH-9000"
    p.font.size = Pt(20)
    prs.save(out / "report_zh.pptx")
    info["report_zh.pptx"] = "python-pptx synthetic"

    # Plain text / structured / code
    (out / "notes_zh.txt").write_text(
        "会议纪要\n时间：2026-12-01\n主题：医疗设备采购项目启动会\n参会：北京星河科技有限公司、上海明远医疗设备有限公司\n",
        encoding="utf-8",
    )
    info["notes_zh.txt"] = "UTF-8 Chinese text"
    (out / "data_zh.json").write_text(
        json.dumps({"项目": "医疗设备采购", "编号": "HT-2026-001", "金额": 1280000}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    info["data_zh.json"] = "UTF-8 JSON"
    (out / "table_zh.csv").write_text("名称,型号,数量\n超声诊断仪,XH-9000,2\n", encoding="utf-8")
    info["table_zh.csv"] = "UTF-8 CSV"
    (out / "code_sample.py").write_text(
        '"""采购金额计算示例（合成数据）"""\n\ndef total(price: int, qty: int) -> int:\n    return price * qty\n',
        encoding="utf-8",
    )
    info["code_sample.py"] = "Python source"

    # Archive: must only be inspected as metadata, never extracted/listed.
    with zipfile.ZipFile(out / "archive.zip", "w") as zf:
        zf.writestr("inner/secret_note.txt", "压缩包内部文件，不应被遍历")

    # Fake executable header (never executed).
    (out / "sample.exe").write_bytes(b"MZ" + b"\x00" * 126 + b"SYNTHETIC-NOT-EXECUTABLE")

    # Legacy Office via LibreOffice when available.
    soffice = shutil.which("soffice")
    if soffice:
        for src, fmt in [("contract_zh.docx", "doc"), ("budget_zh.xlsx", "xls"), ("report_zh.pptx", "ppt")]:
            dst = out / f"legacy_zh.{fmt}"
            if dst.exists():
                dst.unlink()
            proc = subprocess.run(
                [soffice, "--headless", "--convert-to", fmt, "--outdir", str(out), str(out / src)],
                capture_output=True,
                text=True,
                timeout=120,
            )
            produced = out / f"{Path(src).stem}.{fmt}"
            if produced.exists():
                produced.replace(dst)
                info[dst.name] = f"converted from {src} by LibreOffice"
            else:
                info[dst.name] = f"NOT_GENERATED rc={proc.returncode} {proc.stderr[:120]}"
    return info


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("benchmarks/synthetic/p0")
    out = out.resolve()
    info = build(out)
    (out / "fixtures_manifest.json").write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    for k, v in info.items():
        print(f"{k}: {v}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
