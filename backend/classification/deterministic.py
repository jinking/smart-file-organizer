"""Deterministic format / content-cue rules (rule layer v2).

The P03 model ignores ``temperature=0`` on some providers (MiniMax fixes it at
1.0), so model-only classification is not reproducible.  This module adds a
deterministic, auditable layer in front of the model:

1. **Format rules** — container / media / code formats have an unambiguous
   document type and purpose: ``.zip`` is an archive, ``.epub`` an ebook,
   images are image assets, source/config/data files are code & technical
   documents, plain-text/markdown files are notes or tutorials.
2. **Content-cue rules** — for parsed documents (PDF/Office/plain text) a small
   set of structural cues decides the type when the signal is explicit:
   tender wording, contract clauses, exam paper structure, lecture-note /
   knowledge-map wording, research abstract wording, tutorial wording.

Rules never invent evidence: a rule outcome is only a document type / purpose
label.  The caller resolves the label against the *confirmed* taxonomy; if the
taxonomy has no matching category the rule abstains and the model decides.
Every outcome carries a stable ``rule`` id so decisions can be audited.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

RULE_VERSION = "det-v2"

ARCHIVE_EXT = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"}
EBOOK_EXT = {".epub", ".mobi", ".azw", ".azw3", ".fb2", ".djvu"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".bmp", ".gif", ".tif", ".tiff"}
SOURCE_EXT = {
    ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".go", ".rs", ".c", ".cc", ".cpp", ".h",
    ".rb", ".php", ".swift", ".kt", ".sh", ".bash", ".zsh", ".bat", ".ps1", ".sql", ".css", ".scss",
}
DATA_EXT = {".json", ".jsonl", ".csv", ".xml", ".ndjson"}
CONFIG_EXT = {".yaml", ".yml", ".toml", ".ini", ".cfg", ".conf", ".env", ".properties"}
WEB_EXT = {".html", ".htm", ".xhtml"}
TEXT_EXT = {".md", ".markdown", ".txt", ".rst"}

# detected_type values reported by the scanner for formats without a useful suffix
DETECTED_TYPE_EXT = {
    "zip": ".zip", "archive": ".zip", "epub": ".epub", "ebook": ".epub",
    "png": ".png", "jpeg": ".jpg", "jpg": ".jpg", "image": ".jpg", "webp": ".webp", "gif": ".gif",
    "python": ".py", "javascript": ".js", "json": ".json", "yaml": ".yaml", "toml": ".toml",
    "markdown": ".md", "html": ".html", "csv": ".csv",
}

# ---------------------------------------------------------------------------
# Canonical document types (product vocabulary, 2-12 chars, no format suffix)
# ---------------------------------------------------------------------------

# ordered (canonical type, predicate patterns) — first match wins
_DT_SYNONYMS: list[tuple[str, tuple[str, ...]]] = [
    ("投标文件", ("投标文件", "投标书", "响应文件")),
    ("招标文件", ("招标文件", "招标公告", "采购文件", "采购公告", "磋商文件", "询价文件", "发售稿", "标书")),
    ("合同", ("合同", "协议")),
    ("试卷", ("试卷", "期中", "期末", "月考", "统练", "大练习", "限时作业", "真题卷")),
    ("习题集", ("试题", "习题", "题库", "题本", "练习册", "刷题", "试题集", "习题集", "考试资料", "考试解析", "答案解析")),
    ("学案", ("学案", "学习单", "学习资料", "导学案", "自主学习")),
    ("教案", ("教案", "教学设计", "教学规划", "教学审核", "教学方案")),
    ("教材", ("教材", "课本", "教科书")),
    ("知识地图", ("知识地图", "知识速查", "知识点卡片", "知识清单")),
    ("课程标准", ("课程标准",)),
    ("讲义", ("讲义", "课件", "课堂笔记")),
    ("论文", ("论文", "期刊", "学术文章", "文献")),
    ("研究报告", ("研究报告", "研究", "研报", "白皮书", "调研报告", "综述", "分析报告", "解题报告", "报告")),
    ("教程", ("教程", "指南", "操作说明", "使用说明", "入门", "实战", "方法论", "手册")),
    ("学习笔记", ("笔记", "审阅稿", "审核稿", "审核记录", "交接包", "解题方案", "解题稿", "口播稿", "技术文章", "工具目录", "工具清单", "学习")),
    ("源代码", ("源代码", "源码", "代码", "脚本", "程序")),
    ("配置文件", ("配置文件", "配置", "模型配置")),
    ("数据文件", ("数据文件", "结构化数据", "数据")),
    ("技术文档", ("技术文档", "技术方案", "技术说明", "接口文档", "设计文档")),
    ("网页文件", ("网页", "HTML")),
    ("图片", ("图片", "图像", "照片", "截图", "插画", "海报", "封面", "视觉")),
    ("压缩包", ("压缩包", "压缩文件", "归档", "打包")),
    ("电子书", ("电子书", "图书", "书籍", "读物", "小说", "文学")),
    ("其他", ("其他", "其它", "未知", "杂项", "无法确认", "不可用")),
]

# fallback substring equivalence: canonical -> any token that maps a type to a purpose
TYPE_TO_LABEL: list[tuple[str, tuple[str, ...]]] = [
    ("招投标文件", ("招标文件", "投标文件", "招标公告", "投标邀请", "采购文件", "采购公告", "磋商文件", "询价文件", "中标公告", "成交公告", "招标", "投标", "标书")),
    ("合同协议", ("合同", "协议")),
    ("教学与考试资料", ("试卷", "试题", "考试", "习题", "真题", "讲义", "学案", "教案", "教学", "练习", "答案", "课业", "课程标准", "教材", "知识地图")),
    ("研究报告", ("研究报告", "行业研究", "白皮书", "论文", "研究进展", "调研报告", "综述", "研报", "深度研究", "分析报告")),
    ("学习笔记与教程", ("笔记", "教程", "指南", "手册", "课程", "学习资料", "知识手册", "方法论", "操作说明")),
    ("代码与技术文档", ("代码", "源码", "脚本", "程序", "技术文档", "配置文件", "JSON", "HTML", "JavaScript", "Python", "网页", "数据文件")),
    ("图片素材", ("图片", "图像", "照片", "截图", "插画", "海报", "封面", "视觉", "PNG", "JPG", "图像素材")),
    ("压缩包", ("压缩包", "压缩文件", "归档", "ZIP")),
    ("电子书", ("电子书", "图书", "书籍", "小说", "文学", "读物", "EPUB")),
    ("其他", ("其他", "其它", "杂项", "未分类", "未知")),
]

# Category-name tokens used to resolve a purpose label against a confirmed taxonomy.
LABEL_TOKENS: dict[str, tuple[str, ...]] = {
    "招投标文件": ("招投标", "招标", "投标", "标书", "采购文件", "采购公告", "磋商", "询价"),
    "合同协议": ("合同", "协议"),
    "教学与考试资料": ("教学", "考试", "试卷", "试题", "习题", "讲义", "学案", "教案", "教材", "复习", "答案", "课业", "课程"),
    "研究报告": ("研究", "报告", "白皮书", "论文", "综述", "调研", "行业分析", "深度分析"),
    "学习笔记与教程": ("笔记", "教程", "指南", "手册", "课程", "学习", "知识", "方法"),
    "代码与技术文档": ("代码", "源码", "技术文档", "程序", "脚本", "开发", "配置", "数据文件", "结构化数据", "网页", "技术"),
    "图片素材": ("图片", "图像", "素材", "视觉", "设计", "照片", "插画", "截图", "封面"),
    "压缩包": ("压缩包", "压缩文件", "打包", "归档"),
    "电子书": ("电子书", "图书", "书籍", "文学", "小说", "读物"),
    "其他": ("其他", "其它", "杂项", "未分类", "未知"),
}


def normalize_document_type(raw: Any) -> str:
    """Map a free-form model document_type to the canonical vocabulary.

    Unknown names are returned unchanged (trimmed); callers keep the raw value
    for display and only use the canonical form for rule matching.
    """
    t = re.sub(r"\s+", "", str(raw or ""))
    if not t:
        return ""
    for canonical, patterns in _DT_SYNONYMS:
        if any(p in t for p in patterns):
            return canonical
    return t.strip()


def type_to_label(document_type: Any) -> str | None:
    """Purpose label implied by a canonical (or raw) document type."""
    t = re.sub(r"\s+", "", str(document_type or ""))
    if not t:
        return None
    # Match the raw type name only: loose synonyms (学习资料/交接包/审阅稿 …)
    # must be normalised to the canonical vocabulary before they count.
    for label, tokens in TYPE_TO_LABEL:
        if any(tok in t for tok in tokens):
            return label
    return None


def resolve_category_id(label: str | None, taxonomy: dict[str, Any]) -> str | None:
    """Resolve a purpose label to a category in the confirmed taxonomy.

    Exact name match wins; otherwise category names containing a label token
    (longest token first) are accepted.  Ambiguous or missing → None (abstain).
    """
    if not label:
        return None
    cats = [c for c in (taxonomy.get("categories") or []) if isinstance(c, dict) and c.get("category_id")]
    for c in cats:
        if str(c.get("name") or "").strip() == label:
            return c["category_id"]
    tokens = LABEL_TOKENS.get(label, ())
    hits: list[tuple[int, str]] = []
    for c in cats:
        name = str(c.get("name") or "")
        matched = [tok for tok in tokens if tok and tok in name]
        if matched:
            hits.append((max(len(tok) for tok in matched), c["category_id"]))
    if not hits:
        return None
    hits.sort(reverse=True)
    if len(hits) > 1 and hits[0][0] == hits[1][0]:
        return None
    return hits[0][1]


# ---------------------------------------------------------------------------
# Format rules
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class DeterministicResult:
    label: str
    document_type: str
    rule: str
    reason: str


def _extension(original_name: str, detected_type: str | None) -> str:
    name = str(original_name or "").strip().lower()
    if "." in name:
        ext = "." + name.rsplit(".", 1)[-1]
        if 1 < len(ext) <= 8:
            return ext
    dt = str(detected_type or "").strip().lower()
    return DETECTED_TYPE_EXT.get(dt, "")


def format_rule(original_name: str, detected_type: str | None) -> DeterministicResult | None:
    ext = _extension(original_name, detected_type)
    if not ext:
        return None
    if ext in ARCHIVE_EXT:
        return DeterministicResult("压缩包", "压缩包", f"format:{ext}", f"归档格式 {ext}")
    if ext in EBOOK_EXT:
        return DeterministicResult("电子书", "电子书", f"format:{ext}", f"电子书格式 {ext}")
    if ext in IMAGE_EXT:
        return DeterministicResult("图片素材", "图片", f"format:{ext}", f"图像格式 {ext}")
    if ext in SOURCE_EXT:
        return DeterministicResult("代码与技术文档", "源代码", f"format:{ext}", f"源代码文件 {ext}")
    if ext in DATA_EXT:
        return DeterministicResult("代码与技术文档", "数据文件", f"format:{ext}", f"结构化数据文件 {ext}")
    if ext in CONFIG_EXT:
        return DeterministicResult("代码与技术文档", "配置文件", f"format:{ext}", f"配置文件 {ext}")
    if ext in WEB_EXT:
        return DeterministicResult("代码与技术文档", "网页文件", f"format:{ext}", f"网页文件 {ext}")
    return None


# ---------------------------------------------------------------------------
# Content-cue rules
# ---------------------------------------------------------------------------

_TENDER_STRONG_RE = re.compile(
    r"招标公告|投标邀请|采购公告|竞争性磋商|竞争性谈判|询价文件|磋商文件|招标编号|投标人须知|"
    r"评标办法|发售稿|中标公告|成交公告"
)
_TENDER_WORD_RE = re.compile(r"招标文件|投标文件")
_CONTRACT_RE = re.compile(r"合同编号|甲方[：:]|乙方[：:]|买方[：:]|卖方[：:]|发包人|承包人|合同书|采购合同|销售合同|服务合同")
_EXAM_STRONG_RE = re.compile(
    r"考生须知|本试卷|试卷共|答题卡|答题纸|期中考试|期末考试|月考试卷|统一练习|大练习|限时作业|测试卷|试题卷|"
    r"口算|脱式计算|竖式计算|题本|刷题本|真题卷|真题题本|真题集|国考|省考|联考|公考|行测(?!试)"
)
_EXAM_STRUCT_RE = re.compile(r"选择题|填空题|解答题|判断题|计算题")
_EXAM_ROSTER_RE = re.compile(r"姓名.{0,12}(班级|学号)|班级.{0,12}姓名|考号")
_TEACH_RE = re.compile(
    r"学习单|自主学习|导学案|概念篇|考情篇|知识地图|知识速查|知识点卡片|讲义|学案|教案|课程标准|复习资料|知识清单"
)
_RESEARCH_STRONG_RE = re.compile(r"执行摘要|内容摘要|文献综述|研究报告|调研报告|白皮书|研究论文")
_RESEARCH_ABS_RE = re.compile(r"摘\s*要")
_RESEARCH_CTX_RE = re.compile(r"关键词|参考文献|研究方法|研究结论|文献|doi", re.I)
_TECH_RE = re.compile(
    r"数据契约|Data\s*Contract|技术方案|系统架构|架构设计|接口文档|数据模型|数据库设计|部署文档|README|开发命令|项目结构|"
    r"字段分类|表结构|API\s*接口",
    re.I,
)
_TUTORIAL_RE = re.compile(
    r"教程|指南|手册|方法论|操作说明|入门|课堂|实操方法|基本步骤|审阅稿|审核稿|交接包|口播稿|技术文章"
)


def _title_hint(text: str) -> str:
    lines = text.splitlines()
    for line in lines[:5]:
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()[:120]
    m = re.search(r"^title:\s*[\"']?(.+?)[\"']?\s*$", text[:1500], re.M)
    if m:
        return m.group(1).strip()[:120]
    for line in lines[:10]:
        s = line.strip().lstrip("#").strip().strip("*").strip()
        if not s or s in ("---", "***", "___") or ":" in s or "：" in s:
            continue
        if not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", s):
            continue
        return s[:120]
    return ""


def _exam_type(text: str) -> str:
    if re.search(r"口算|脱式计算|竖式计算", text):
        return "练习题"
    if re.search(r"试卷|考生须知|期中|期末|月考|统练|大练习|限时作业|测试卷", text):
        return "试卷"
    if re.search(r"题本|刷题|习题|试题|真题|题库", text):
        return "习题集"
    return "试卷"


def content_rule(text: str, *, ext: str = "") -> DeterministicResult | None:
    """Content-cue rules for parsed documents.  Requires >=80 chars of text.

    Cues are looked up in the head of the document (title/front matter), not the
    whole body: a tutorial that mentions 招标文件 as an example is not a tender.
    """
    body = re.sub(r"\s+", " ", text or "").strip()
    if len(body) < 80:
        return None
    head = body[:6000]
    near = body[:800]
    title = _title_hint(text)

    tender_strong = _TENDER_STRONG_RE.search(near)
    tender_words = set(_TENDER_WORD_RE.findall(near))
    if tender_strong or len(tender_words) >= 2:
        dt = "投标文件" if "投标文件" in (near + title) else "招标文件"
        return DeterministicResult("招投标文件", dt, "cue:tender", "出现招标/投标文件结构用语")

    if _CONTRACT_RE.search(near) and ("合同" in near or "协议" in near):
        return DeterministicResult("合同协议", "合同", "cue:contract", "出现合同编号/甲乙方/买卖方条款")

    exam_head = body[:1500]
    exam_struct = bool(_EXAM_STRUCT_RE.search(exam_head)) and (
        bool(_EXAM_ROSTER_RE.search(exam_head)) or bool(re.search(r"填空题|解答题|判断题", exam_head))
    )
    if _EXAM_STRONG_RE.search(exam_head) or exam_struct:
        dt = _exam_type(exam_head)
        return DeterministicResult("教学与考试资料", dt, "cue:exam", "出现试卷/习题结构（选择题、填空题、口算等）")

    title_teach = bool(re.search(r"教学审核稿|教学规划|教学设计", title))
    if _TEACH_RE.search(near) or _TEACH_RE.search(title) or title_teach:
        if re.search(r"知识地图|知识速查|知识点卡片", near) or re.search(r"知识地图|知识速查", title):
            dt = "知识地图"
        elif re.search(r"课程标准", near):
            dt = "课程标准"
        elif re.search(r"学习单|学习资料|自主学习|导学案", near):
            dt = "学案"
        elif re.search(r"教案|教学设计", near):
            dt = "教案"
        elif re.search(r"教材|课本", near):
            dt = "教材"
        else:
            dt = "讲义"
        return DeterministicResult("教学与考试资料", dt, "cue:teaching", "出现讲义/学案/知识地图等教学资料用语")

    research_hit = bool(_RESEARCH_STRONG_RE.search(near))
    if not research_hit and _RESEARCH_ABS_RE.search(near) and _RESEARCH_CTX_RE.search(body[:2500]):
        research_hit = True
    if not research_hit and re.search(r"报告", title) and not re.search(r"试卷|招标|合同", title):
        research_hit = True
    if research_hit:
        dt = "论文" if re.search(r"论文|期刊|doi|参考文献", body[:2500], re.I) else "研究报告"
        return DeterministicResult("研究报告", dt, "cue:research", "出现摘要/关键词/参考文献等研究文献结构")

    if ext in TEXT_EXT and (_TECH_RE.search(body[:400]) or _TECH_RE.search(title)):
        return DeterministicResult("代码与技术文档", "技术文档", "cue:tech_doc", "出现技术方案/数据契约/接口/项目结构等技术文档用语")

    if _TUTORIAL_RE.search(near) or _TUTORIAL_RE.search(title):
        dt = "教程" if re.search(r"教程|指南|手册|入门|课堂", near + title) else "学习笔记"
        return DeterministicResult("学习笔记与教程", dt, "cue:tutorial", "出现教程/指南/手册/课堂等教程类用语")

    if ext in TEXT_EXT:
        dt = "教程" if re.search(r"教程|指南|如何|步骤|安装|配置", head) else "学习笔记"
        return DeterministicResult("学习笔记与教程", dt, "cue:text_default", "纯文本/Markdown 默认按学习笔记与教程处理")
    return None


def deterministic_classification(
    *,
    original_name: str,
    detected_type: str | None,
    text: str,
) -> DeterministicResult | None:
    """Deterministic outcome for one file, or None when rules abstain."""
    fmt = format_rule(original_name, detected_type)
    if fmt is not None:
        return fmt
    ext = _extension(original_name, detected_type)
    return content_rule(text, ext=ext)
