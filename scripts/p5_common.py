"""P5 real-dataset preparation and ground-truth helpers.

The source directory is the user-authorized directory (read-only). Files are
copied into an isolated tmp dataset with anonymized names so that neither the
model nor the committed artifacts see personal filenames. Sensitive categories
(credentials, financial statements, identity/qualification scans, legal/medical
records, chat logs/backups) are excluded by name rules and never copied.

Ground-truth labels are inferred from *content previews* with deterministic,
pre-registered rules. The resulting label file is hashed ("locked") before any
model call is made; evaluation never edits it.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import zipfile
from urllib.parse import unquote
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Pre-registered organization goal and label vocabularies
# ---------------------------------------------------------------------------

P5_GOAL = (
    "按资料用途和文档类型整理下载的资料：招投标文件、合同协议、教学与考试资料、"
    "研究报告、学习笔记与教程、代码与技术文档、图片素材、压缩包、电子书、其他。"
)

LABELS = [
    "招投标文件",
    "合同协议",
    "教学与考试资料",
    "研究报告",
    "学习笔记与教程",
    "代码与技术文档",
    "图片素材",
    "压缩包",
    "电子书",
    "其他",
]

# Pre-registered equivalence rules: a predicted category name matches a label
# when it contains any of these tokens (first token match wins, ordered).
CATEGORY_EQUIV: list[tuple[str, tuple[str, ...]]] = [
    ("招投标文件", ("招投标", "招标", "投标", "采购文件", "采购公告", "磋商", "询价", "标书")),
    ("合同协议", ("合同", "协议")),
    ("教学与考试资料", ("考试", "试卷", "试题", "习题", "教学", "讲义", "课业", "练习", "中考", "高考", "复习", "作业", "辅导", "答案", "学案", "教研")),
    ("研究报告", ("研究", "报告", "白皮书", "论文", "综述", "调研", "行业分析", "深度分析")),
    ("学习笔记与教程", ("笔记", "教程", "指南", "手册", "课程", "学习资料", "知识", "方法")),
    ("代码与技术文档", ("代码", "源码", "技术文档", "程序", "脚本", "开发", "配置", "数据文件", "结构化数据", "网页")),
    ("图片素材", ("图片", "图像", "素材", "视觉", "设计", "照片", "插画", "截图", "封面")),
    ("压缩包", ("压缩包", "归档", "压缩文件", "打包")),
    ("电子书", ("电子书", "图书", "书籍", "文学", "小说", "读物")),
    ("其他", ("其他", "其它", "杂项", "未分类", "未知")),
]

# document_type equivalence: predicted profile.document_type -> canonical type.
TYPE_EQUIV: list[tuple[str, tuple[str, ...]]] = [
    ("招投标文件", ("招标文件", "投标文件", "招标公告", "投标邀请", "采购文件", "采购公告", "磋商文件", "询价文件", "中标公告", "成交公告", "招标", "投标", "标书")),
    ("合同协议", ("合同", "协议")),
    ("教学与考试资料", ("试卷", "试题", "考试", "习题", "真题", "讲义", "学案", "教案", "教学", "练习", "答案", "课业", "课程标准", "教材", "知识地图")),
    ("研究报告", ("研究报告", "行业研究", "白皮书", "论文", "研究进展", "调研报告", "综述", "研报", "深度研究", "分析报告")),
    ("学习笔记与教程", ("笔记", "教程", "指南", "手册", "课程", "学习资料", "知识手册", "方法论", "操作说明")),
    ("代码与技术文档", ("代码", "源码", "脚本", "程序", "技术文档", "配置文件", "JSON", "HTML", "JavaScript", "Python", "网页", "数据文件")),
    ("图片素材", ("图片", "图像", "照片", "截图", "插画", "海报", "封面", "视觉", "PNG", "JPG", "图像素材")),
    ("压缩包", ("压缩包", "压缩文件", "归档", "ZIP", "压缩归档")),
    ("电子书", ("电子书", "图书", "书籍", "小说", "文学", "读物", "EPUB")),
    ("其他", ("其他", "未知", "无法确认", "不可用", "二进制", "元数据")),
]

# Exclusions applied before anything is copied. Name-based only; content is not read.
EXCLUDE_NAME_RE = re.compile(
    r"("
    # credentials / secrets
    r"secret|api[-_ ]?key|token|password|passwd|credential|\.env|pc-tk|^tk[._-]|"
    r"密码|密钥|身份证|银行卡|银行|支付宝|交易明细|账单|月结单|结单|对账单|票据|收费|发票|收据|报销|工资|社保|公积金|"
    # legal / medical / personal records
    r"起诉|判决|裁定|律师|授权委托|委托书|声明|病历|诊断|处方|招募|就诊|患者|住院|"
    r"脊髓|痉挛|脑脊接口|宣武医院|邬莉莉|李晓光|"
    # identity / qualification scans / private backups
    r"个人|黄金金|隐私|聊天|微信|微博|通讯录|备份|memory|三证|"
    r"营业执照|资质|许可证|签章|扫描件|证照|"
    # books / fiction / format noise
    r"z-library|小说|诛仙|仙吏|千面英雄|弱传播|被讨厌|禅与摩托车|纳瓦尔|世界的逻辑|看人的艺术|深度思考|思考, 快与慢|原则 \(|失控 \(|凡人修仙|"
    r"日本地址生成器|日本身份生成器|^00060225_|^dzfp_|^KYFP|8229792|^W0\d{10,}|康复\.json|"
    r"^(下载|新对话|飞书|Untitled|e282|e52d|VD05|O1CN|img-proxy|v2-|image\.|FireShot|Generated_image|gemini\.google\.com_share)"
    r")",
    re.I,
)

EXCLUDE_PREFIX_RE = re.compile(r"^(~?\$|IMG_|Photo|photo|Screenshot|截屏|屏幕快照|WeChat|微信)", re.I)

ALLOWED_EXT = {
    ".pdf", ".docx", ".doc", ".pptx", ".xlsx", ".txt", ".md", ".json", ".csv",
    ".js", ".py", ".html", ".zip", ".epub", ".png", ".jpg", ".jpeg", ".webp",
    ".heic", ".ris", ".yaml", ".toml",
}

CODE_EXT = {".py", ".js", ".json", ".html", ".yaml", ".toml", ".css", ".ts", ".tsx"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".gif", ".bmp"}
TEXT_EXT = {".txt", ".md", ".csv", ".ris"}
OFFICE_EXT = {".docx", ".doc", ".xlsx", ".pptx"}

# ---------------------------------------------------------------------------
# Content-preview helpers (local, no model calls)
# ---------------------------------------------------------------------------


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _decode(raw: bytes) -> str:
    return raw.decode("utf-8", errors="ignore")


def preview_text(path: Path, ext: str, *, max_chars: int = 6000) -> str:
    """Extract a short text preview locally for label inference only."""
    import logging

    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    logging.getLogger("pdfplumber").setLevel(logging.ERROR)
    ext = ext.lower()
    try:
        if ext in TEXT_EXT or ext in CODE_EXT:
            with path.open("rb") as fh:
                return _decode(fh.read(65536))[:max_chars]
        if ext in IMAGE_EXT or ext in {".zip", ".epub"}:
            return ""
        if ext == ".pdf":
            import pdfplumber  # local dependency already used by MarkItDown stack

            parts: list[str] = []
            with pdfplumber.open(str(path)) as pdf:
                for page in pdf.pages[:2]:
                    parts.append(page.extract_text() or "")
                    if sum(len(p) for p in parts) >= max_chars:
                        break
            return "\n".join(parts)[:max_chars]
        if ext == ".docx":
            try:
                import docx

                d = docx.Document(str(path))
                text = "\n".join(p.text for p in d.paragraphs[:60])
                for tbl in d.tables[:2]:
                    for row in tbl.rows[:8]:
                        text += "\n" + " | ".join(c.text for c in row.cells)
                return text[:max_chars]
            except Exception:
                with zipfile.ZipFile(path) as zf:
                    xml = zf.read("word/document.xml").decode("utf-8", errors="ignore")
                return re.sub(r"<[^>]+>", "", xml)[:max_chars]
        if ext == ".xlsx":
            try:
                import openpyxl

                wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
                ws = wb.worksheets[0]
                rows = []
                for i, row in enumerate(ws.iter_rows(values_only=True)):
                    if i >= 20:
                        break
                    rows.append(" | ".join("" if v is None else str(v) for v in row))
                wb.close()
                return "\n".join(rows)[:max_chars]
            except Exception:
                return ""
        if ext == ".pptx":
            with zipfile.ZipFile(path) as zf:
                names = [n for n in zf.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)][:3]
                out = []
                for n in names:
                    out.append(re.sub(r"<[^>]+>", " ", zf.read(n).decode("utf-8", errors="ignore")))
                return " ".join(out)[:max_chars]
        return ""
    except Exception:
        return ""


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def infer_label(ext: str, preview: str, name: str = "") -> tuple[str, str]:
    """Infer the pre-registered label from filename and content preview.

    Filename cues are used first (a human annotator sees the filename); content
    cues are a fallback for generically named files. Rules are deterministic
    and evaluated before any model call.
    """
    ext = ext.lower()
    stem = Path(name).stem if name else ""
    text = _clean(preview)
    head = text[:4000]

    if ext in IMAGE_EXT:
        return "图片素材", "extension:" + ext
    if ext == ".zip":
        return "压缩包", "extension:zip"
    if ext == ".epub":
        return "电子书", "extension:epub"
    if ext in CODE_EXT:
        return "代码与技术文档", "extension:" + ext

    def name_has(patterns: str) -> str | None:
        m = re.search(patterns, stem, re.I)
        return m.group(0) if m else None

    hit = name_has(r"(招标|投标|采购文件|采购公告|磋商|询价|发售稿|标书|中标|成交公告)")
    if hit:
        return "招投标文件", "name:" + hit

    hit = name_has(r"(合同|协议)")
    if hit and not name_has(r"(模板|范本)"):
        return "合同协议", "name:" + hit

    hit = name_has(
        r"(数学|语文|英语|物理|化学|生物|历史|地理|政治|试卷|试题|期中|期末|月考|统练|中考|高考|"
        r"真题|答案|讲义|知识地图|习题|练习|学案|刷题|题本|教材|复习|压轴|计算打卡|口算|作文|"
        r"小学|初中|初一|初二|初三|高一|高二|高三|年级|课程|通识课|复习版)"
    )
    if hit:
        return "教学与考试资料", "name:" + hit

    hit = name_has(r"(研究|研报|白皮书|报告|论文|综述|调研|策略|深度|招股|财报|年报|分析|评论|观察)")
    if hit:
        return "研究报告", "name:" + hit

    hit = name_has(r"(教程|指南|手册|笔记|方法论|入门|实战|学习|说明|清单|模板|技能|工具|框架|定义|方案|审阅稿|制作包|目录)")
    if hit:
        return "学习笔记与教程", "name:" + hit

    # ---- content-based fallback (strong cues only) ----
    def content_has(patterns: str) -> str | None:
        m = re.search(patterns, head)
        return m.group(0) if m else None

    hit = content_has(r"(招标文件|投标文件|招标公告|采购公告|竞争性磋商|竞争性谈判|招标编号|投标人须知)")
    if hit:
        return "招投标文件", "content:" + hit

    hit = content_has(r"(合同编号|甲方[：:]|乙方[：:]|发包人|承包人|买方[：:]|卖方[：:])")
    if hit and "合同" in head:
        return "合同协议", "content:" + hit

    hit = content_has(r"(试卷|试题|期中考试|期末考试|月考|选择题|填空题|解答题|注意事项.{0,30}考试)")
    if hit:
        return "教学与考试资料", "content:" + hit

    hit = content_has(r"(摘要|关键词|参考文献|研究报告|行业研究|白皮书|文献综述)")
    if hit:
        return "研究报告", "content:" + hit

    if ext in {".txt", ".md"}:
        return "学习笔记与教程", "text-default"
    if ext in {".doc", ".xlsx", ".pptx"}:
        return "其他", "metadata-only:" + ext
    return "其他", "content-unclassified:" + ext


# ---------------------------------------------------------------------------
# Candidate inventory and family grouping
# ---------------------------------------------------------------------------


@dataclass
class Candidate:
    rel: str
    path: Path
    ext: str
    size: int
    sha256: str
    label: str
    label_evidence: str
    family: str


def list_candidates(source: Path, *, min_size: int = 800, max_size: int = 6 * 1024 * 1024) -> tuple[list[Candidate], dict[str, int]]:
    exclusions = {"name": 0, "size": 0, "type": 0, "symlink": 0, "prefix": 0}
    rows: list[Candidate] = []
    for dirpath, dirnames, filenames in os.walk(source):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != "node_modules")
        for fn in sorted(filenames):
            if fn.startswith("."):
                continue
            p = Path(dirpath) / fn
            if p.is_symlink() or not p.is_file():
                exclusions["symlink"] += 1
                continue
            rel = str(p.relative_to(source))
            rel_decoded = unquote(rel)
            ext = p.suffix.lower()
            if EXCLUDE_PREFIX_RE.search(fn) or EXCLUDE_NAME_RE.search(rel_decoded):
                exclusions["name"] += 1
                continue
            if ext not in ALLOWED_EXT:
                exclusions["type"] += 1
                continue
            try:
                size = p.stat().st_size
            except OSError:
                exclusions["size"] += 1
                continue
            if size < min_size or size > max_size:
                exclusions["size"] += 1
                continue
            text = preview_text(p, ext)
            label, evidence = infer_label(ext, text, unquote(fn))
            rows.append(
                Candidate(
                    rel=rel,
                    path=p,
                    ext=ext,
                    size=size,
                    sha256=sha256_file(p),
                    label=label,
                    label_evidence=evidence,
                    family="",
                )
            )

    # Family = same content hash OR near-identical normalized filename (strip
    # leading digits and punctuation) OR same top-level dir + same extension
    # for bulk transcript/code groups.
    def norm_stem(c: Candidate) -> str:
        stem = Path(c.rel).stem
        stem = re.sub(r"[\s_\-—－()（）\[\]【】0-9①②③④⑤⑥⑦⑧⑨⑩]", "", stem)
        return stem.lower()

    n = len(rows)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[rj] = ri

    by_sha: dict[str, int] = {}
    for i, c in enumerate(rows):
        if c.sha256 in by_sha:
            union(by_sha[c.sha256], i)
        else:
            by_sha[c.sha256] = i

    stems = [norm_stem(c) for c in rows]
    for i in range(n):
        for j in range(i + 1, n):
            if rows[i].ext != rows[j].ext:
                continue
            if stems[i] and stems[j] and difflib.SequenceMatcher(None, stems[i], stems[j]).ratio() >= 0.86:
                union(i, j)

    fam_ids: dict[int, str] = {}
    for i in range(n):
        root = find(i)
        if root not in fam_ids:
            fam_ids[root] = f"fam-{len(fam_ids)+1:04d}"
        rows[i].family = fam_ids[root]

    exclusions["eligible"] = len(rows)
    return rows, exclusions


def lock_digest(payload: Any) -> str:
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
