# P0 Environment Report (p0_20261222)

- Generated: 2026-12-22T04:19:28.426976+00:00
- Python: 3.12.13 (/Users/huangjinjin/WorkBuddy/spaces/2026_12_22_11-45-07/smart-file-organizer-v1/.venv/bin/python)
- Platform: Darwin 25.5.0 x86_64
- uv.lock SHA-256: fed8ed8daad3d14c1da4a5118694932013a4124dd75b59654f836bc8f286adba

## Check Summary

- **magika**: PASS
- **markitdown**: PASS
- **ocr_cloud_pdf**: PASS
- **safe_fs**: PASS

## Packages

| Package | Version | License |
|---|---|---|
| magika | 1.0.3 | Apache-2.0 |
| onnxruntime | 1.23.2 | MIT License |
| markitdown | 0.1.10 | MIT |
| openai | 3.74.1 | Apache-2.0 |
| pydantic | 2.14.4 | MIT |
| jsonschema | 4.26.0 | MIT |
| pillow | 13.0.0 | MIT-CMU |
| reportlab | 4.4.10 | BSD license (see license.txt for details), Copyright (c) 2000-2025, ReportLab Inc. |
| python-docx | 1.2.0 | MIT |
| openpyxl | 3.1.5 | MIT |
| python-pptx | 1.0.2 | MIT |
| xlrd | 2.0.2 | BSD |
| requests | 2.34.2 | Apache-2.0 |
| cryptography | 48.0.0 | Apache-2.0 OR BSD-3-Clause |
| pytest | 9.0.3 | MIT |

## Notes

- markitdown.legacy_doc_ppt: MarkItDown has no converter -> METADATA_ONLY route
- markitdown.legacy_xls: works via markitdown[xls] (xlrd)
- markitdown.scanned_pdf: text_len=0 -> OCR fallback required
- markitdown.zip_warning: MarkItDown would list inner entries (len=191); product must never pass archives to MarkItDown
- markitdown.zip_lists_inner: True
- cloud OCR `scanned_zh.pdf`: 0.28s pages=1 model=PaddleOCR-VL-1.8 -> '医疗设备采购合同\n\n合同编号：HT-2026-001\n\n彩色多普勒超声诊断仪 型号 XH-9000'
- cloud OCR `mixed_zh.pdf`: 0.29s pages=2 model=PaddleOCR-VL-1.8 -> '## 混合扫描文件：产品检测报告\n\n本页为可提取文本页，检测编号JC-2026-088，产品型号XH-9000。\n医疗设备采购合同\n\n合同编号：HT-2026-001\n\n彩色多普勒超声诊断仪 型号 XH-9000'
- cloud OCR `scan_zh.png`: 0.25s pages=1 model=PaddleOCR-VL-1.8 -> '医疗设备采购合同\n\n合同编号：HT-2026-001\n\n彩色多普勒超声诊断仪 型号 XH-9000'

## Pending parameters (not yet validated performance)

- PDF sufficient-text threshold: 100 valid chars / 5% garbled ratio (initial, needs dev-set calibration)
- OCR page budget: first 3 pages + last page (initial)
- Model input budget: 2500 tokens target (initial)
- Clustering: cosine + average linkage threshold TBD on development set
