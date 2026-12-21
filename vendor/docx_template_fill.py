"""Word 模板填充：源文档按模板版式原位生成 Word/PDF。"""
from __future__ import annotations

import io
import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from vendor.aspose_docx_processor import (
    AsposeDocxProcessor,
    ensure_aspose_installed,
    plain_text_preview_from_docx_bytes,
)

logger = logging.getLogger(__name__)

TEMPLATE_FILL_ALLOWED_EXT = frozenset({"docx", "doc", "odt", "pdf"})
CONFIDENCE_RULE_HIGH = 0.85
CONFIDENCE_LLM_DEFAULT = 0.72
CONFIDENCE_MANUAL_THRESHOLD = float(os.getenv("TEMPLATE_FILL_REVIEW_THRESHOLD", "0.55"))

_PLACEHOLDER_RES: List[Tuple[str, re.Pattern[str]]] = [
    ("mustache", re.compile(r"\{\{([^}]{1,120})\}\}")),
    ("dollar", re.compile(r"\$\{([^}]{1,120})\}")),
    ("bracket_cn", re.compile(r"【([^】]{1,120})】")),
    ("angle", re.compile(r"<<([^>]{1,120})>>")),
    ("underscore", re.compile(r"_{2,}([A-Za-z\u4e00-\u9fff0-9][\w\u4e00-\u9fff0-9]{0,60})_{2,}")),
]

_HEADING_STYLE_RE = re.compile(r"heading\s*(\d+)", re.I)
_CN_SECTION_RE = re.compile(
    r"^[\s　]*(?:第[一二三四五六七八九十百千\d]+[章节部分篇]|[（(]?[一二三四五六七八九十]+[）)]?[\s、.．]|"
    r"\d+(?:\.\d+)*[、.．\s])",
)
_MERGE_FIELD_RE = re.compile(r"MERGEFIELD\s+([^\s\\]+)", re.I)
_CELL_EMPTY_RE = re.compile(r"^(请填写|待填|此处填写|___+|××+|\s*)$", re.I)
_TABLE_CELL_SLOT_RE = re.compile(r"^table_cell:t(\d+):r(\d+):c(\d+)")
_BOOKMARK_SUFFIX_RE = re.compile(r"[-_]\d+$")
_CN_NUMERAL_PREFIX_RE = re.compile(
    r"^[\s　]*(?:第\s*)?([一二三四五六七八九十百千]+)[、.．\s]+|"
    r"^[\s　]*\d{1,2}[\s.．、]+",
)
_PLACEHOLDER_HINT_RE = re.compile(
    r"^[\s　]*（[^）]{0,40}）\s*$|"
    r"^[\s　]*(?:请填写|待填|此处填写).*$|"
    r".{0,40}[:：]\s*_{3,}\s*$|"
    r"^案例\d+[:：].*_{2,}\s*$",
)
_SECTION_BODY_HINTS = ("（简述）", "（简要列出主要操作步骤）", "（粘贴截图并说明）")
# 与 vendor/aspose_docx_processor._BLANK_BLOCK_MARKERS 保持一致：
# 抽取器给「空段落」打的占位标记，不是模板自带的填充点。
_BLANK_BLOCK_MARKERS = ("(空白待填)", "（空白待填）")


def _norm_key(s: str) -> str:
    t = (s or "").strip().lower()
    t = re.sub(r"[\s_\-：:·]+", "", t)
    return t


def _section_topic(s: str) -> str:
    """书签/标题归一化核心主题，便于「一实验目的-9」与「01 实验目的」互配。"""
    t = (s or "").strip()
    t = _BOOKMARK_SUFFIX_RE.sub("", t)
    t = _CN_NUMERAL_PREFIX_RE.sub("", t)
    t = re.sub(r"^[\s　]*[一二三四五六七八九十百千]+", "", t)
    t = re.sub(r"^[\s　]*[（(][^）)]{0,20}[）)]\s*", "", t)
    return _norm_key(t)


_SECTION_TOPIC_ALIASES: Dict[str, Tuple[str, ...]] = {
    _section_topic("实验内容与步骤"): (_section_topic("实验内容"),),
    _section_topic("实验结果与分析"): (
        _section_topic("实验结果"),
        _section_topic("2结果分析"),
    ),
}


def _topics_equivalent(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if a == b or a in b or b in a:
        return True
    for canonical, aliases in _SECTION_TOPIC_ALIASES.items():
        group = (canonical, *aliases)
        if a in group and b in group:
            return True
    return False


def _resolve_sec_for_topic(
    topic: str, sec_by_topic: Dict[str, SourceSection]
) -> Optional[SourceSection]:
    if topic in sec_by_topic:
        return sec_by_topic[topic]
    for alt in _SECTION_TOPIC_ALIASES.get(topic, ()):
        if alt in sec_by_topic:
            return sec_by_topic[alt]
    for ntitle, sec in sec_by_topic.items():
        if _topics_equivalent(topic, ntitle):
            return sec
    return None


def _subsection_bookmark_topics() -> frozenset[str]:
    return frozenset(
        {
            _section_topic("错误案例分析"),
            _section_topic("典型成功案例截图"),
            _section_topic("典型成功案例"),
            _section_topic("测试结果表格"),
            _section_topic("检索示例"),
        }
    )


def _parent_defer_topics() -> frozenset[str]:
    return frozenset({_section_topic("实验结果与分析")})


def _table_only_section_topics() -> frozenset[str]:
    """这些章节正文由模板表格承载，不在标题下插入段落。"""
    return frozenset({_section_topic("遇到的问题及解决方法")})


def _is_label_like_cell(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > 24:
        return False
    if _extract_placeholder_labels(t):
        return False
    return True


def _cell_label_for_slot(
    *,
    row_h: str,
    col_h: str,
    row_index: int,
    col_index: int,
    header_cols: int,
) -> str:
    """表单式表格：值列优先用行标题（姓名/学号），避免误用跨列共享的列标题。"""
    rh = (row_h or "").strip()
    ch = (col_h or "").strip()
    if col_index >= max(1, header_cols) and rh and _is_label_like_cell(rh):
        return rh
    if rh and _is_label_like_cell(rh) and (not ch or len(rh) <= len(ch)):
        return rh
    if ch and _is_label_like_cell(ch):
        return ch
    return rh or ch or f"单元格{row_index + 1}_{col_index + 1}"


def validate_template_fill_filename(filename: str) -> str:
    ext = (filename or "").rsplit(".", 1)[-1].lower() if "." in (filename or "") else ""
    if ext not in TEMPLATE_FILL_ALLOWED_EXT:
        raise ValueError(
            f"不支持的文件类型「.{ext or '?'}」，仅支持："
            + "、".join(sorted(TEMPLATE_FILL_ALLOWED_EXT))
        )
    return ext


def _resolve_fill_ext(raw: bytes, filename: str) -> str:
    """魔数优先：已是 docx/zip 则不再按 .pdf 二次转换。"""
    if raw and raw[:4] == b"%PDF":
        return "pdf"
    if raw and raw[:2] == b"PK":
        return "docx"
    return validate_template_fill_filename(filename or "upload.docx")


def normalize_upload_to_docx(raw: bytes, filename: str) -> bytes:
    """将 docx/doc/odt/pdf 统一为 docx 字节（PDF 模板经 Aspose 转入 Word）。"""
    if not raw:
        raise ValueError(f"空文件：{filename}")
    ext = _resolve_fill_ext(raw, filename)
    if ext == "docx":
        return raw

    ensure_aspose_installed()
    import aspose.words as aw  # type: ignore

    from services.doc_gateway import apply_aspose_license

    apply_aspose_license()

    stream = io.BytesIO(raw)
    try:
        if ext == "pdf":
            try:
                opts = aw.loading.LoadOptions()
                opts.load_format = aw.LoadFormat.PDF
                doc = aw.Document(stream, opts)
            except Exception as e:
                raise ValueError(
                    f"无法将 PDF「{filename}」转为 Word 模板：{e}。"
                    "请改用 .docx 模板，或确认已安装支持 PDF 导入的 aspose-words。"
                ) from e
        else:
            doc = aw.Document(stream)
    except ValueError:
        raise
    except Exception as e:
        raise ValueError(f"无法打开「{filename}」：{e}") from e
    bio = io.BytesIO()
    doc.save(bio, aw.SaveFormat.DOCX)
    return bio.getvalue()


@dataclass
class SourceSection:
    key: str
    title: str
    body: str
    style: str = ""
    level: int = 0


@dataclass
class TableGrid:
    """文档内一张表的二维单元格文本（含表头推断）。"""

    table_index: int
    rows: List[List[str]]
    row_headers: List[str] = field(default_factory=list)
    col_headers: List[str] = field(default_factory=list)
    header_rows: int = 1
    header_cols: int = 0


@dataclass
class TemplateSlot:
    slot_id: str
    label: str
    kind: str  # placeholder | bookmark | merge_field | sdt | table_cell
    raw: str = ""
    context: str = ""
    location_hint: str = ""
    table_index: int = 0
    row: int = 0
    col: int = 0


@dataclass
class SlotMapping:
    slot_id: str
    label: str
    value: str
    confidence: float
    method: str  # rule | llm | manual | empty
    source_key: str = ""
    needs_review: bool = False


@dataclass
class TemplateFillReport:
    source_summary: Dict[str, Any]
    template_slots: List[Dict[str, Any]]
    mappings: List[Dict[str, Any]]
    stats: Dict[str, Any] = field(default_factory=dict)
    template_profile: Dict[str, Any] = field(default_factory=dict)
    source_profile: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "source_summary": self.source_summary,
            "template_slots": self.template_slots,
            "mappings": self.mappings,
            "stats": self.stats,
            "template_profile": self.template_profile,
            "source_profile": self.source_profile,
        }


@dataclass
class ParagraphProfile:
    """模板/源文档段落轮廓（用于阶段 1/2 扫描）。"""

    role: str  # title | body | list_item | placeholder | table_caption
    text: str
    style: str = ""
    font_name: str = ""
    font_size_pt: float = 0.0
    bold: bool = False
    section_topic: str = ""
    bookmark: str = ""


@dataclass
class TableSchemaProfile:
    """表格结构轮廓：列头 + 行数 + 用途推断。"""

    table_index: int
    col_headers: List[str]
    row_count: int
    header_rows: int = 1
    schema_kind: str = "grid"  # form_kv | problem_solution | metrics | grid
    near_section: str = ""


def _para_is_section_header(text: str, style: str) -> bool:
    """区分「一、实验目的」类章节标题与「1. 执行步骤」类列表项。"""
    if _HEADING_STYLE_RE.search(style or ""):
        return True
    t = (text or "").strip()
    if not t or len(t) > 120:
        return False
    if not _CN_SECTION_RE.match(t):
        return False
    if re.match(r"^\d+\.\s+\S", t):
        if re.match(r"^\d+\.\d+", t):
            short = len(t) <= 48
            section_kw = (
                "实验",
                "章",
                "节",
                "部分",
                "总结",
                "目的",
                "环境",
                "结果",
                "步骤",
                "内容",
                "分析",
                "评估",
                "检索",
                "展示",
                "问题",
            )
            if short and any(k in t for k in section_kw):
                return True
        return False
    return True


def _table_schema_kind(col_headers: List[str]) -> str:
    hs = " ".join(col_headers or [])
    if any("遇到" in h for h in col_headers or []):
        return "problem_solution"
    if any("指标" in h or "数值" in h for h in col_headers or []):
        return "metrics"
    if any(k in hs for k in ("姓名", "学号", "班级", "日期", "实验名称")):
        return "form_kv"
    return "grid"


def _format_grid_as_text(grid: TableGrid) -> str:
    """将源表格转为可读文本，便于写入模板正文占位。"""
    lines: List[str] = []
    headers = [h.strip() for h in (grid.col_headers or []) if h.strip()]
    if headers:
        lines.append(" | ".join(headers))
        lines.append(" | ".join("---" for _ in headers))
    start = max(grid.header_rows, 1 if headers else 0)
    for row in grid.rows[start:]:
        if any(c.strip() for c in row):
            lines.append(" | ".join((c or "").strip() for c in row))
    return "\n".join(lines).strip()


def _scan_paragraph_profiles(doc: Any, proc: AsposeDocxProcessor) -> List[ParagraphProfile]:
    """阶段 1/2：扫描段落角色与样式（保留模板字体/字号信息供填位时沿用）。"""
    aw = proc._aw
    profiles: List[ParagraphProfile] = []
    cur_topic = ""
    for para in _iter_body_paragraphs(doc, aw):
        t = _para_plain_text(para)
        if not t:
            continue
        style = ""
        font_name = ""
        font_size = 0.0
        bold = False
        try:
            style = (para.paragraph_format.style_name or "").strip()
            if para.runs.count > 0:
                run = para.runs[0]
                font_name = (run.font.name or "").strip()
                if run.font.size:
                    font_size = float(run.font.size)
                bold = bool(run.font.bold)
        except Exception:
            pass
        role = "body"
        if _para_is_section_header(t, style):
            role = "title"
            cur_topic = _section_topic(t)
        elif _is_body_placeholder_para(t):
            role = "placeholder"
        elif _para_is_list_item(para):
            role = "list_item"
        profiles.append(
            ParagraphProfile(
                role=role,
                text=t,
                style=style,
                font_name=font_name,
                font_size_pt=font_size,
                bold=bold,
                section_topic=cur_topic,
            )
        )
    return profiles


def _scan_table_schemas(
    grids: List[TableGrid], sections: Optional[List[SourceSection]] = None
) -> List[TableSchemaProfile]:
    """阶段 1/2：扫描表格列头与结构类型。"""
    sec_topics = [_section_topic(s.title or "") for s in (sections or []) if s.style != "Table"]
    profiles: List[TableSchemaProfile] = []
    for g in grids:
        near = ""
        if sections:
            for i, sec in enumerate(sections):
                if sec.key == f"table_{g.table_index}" or (
                    sec.style == "Table" and f"表格{g.table_index}" in (sec.title or "")
                ):
                    for j in range(i - 1, -1, -1):
                        if sections[j].style != "Table":
                            near = _section_topic(sections[j].title or "")
                            break
                    break
        profiles.append(
            TableSchemaProfile(
                table_index=g.table_index,
                col_headers=list(g.col_headers or []),
                row_count=len(g.rows),
                header_rows=g.header_rows,
                schema_kind=_table_schema_kind(g.col_headers or []),
                near_section=near,
            )
        )
    return profiles


def _build_document_profile(
    docx_bytes: bytes,
    *,
    doc_role: str,
    sections: Optional[List[SourceSection]] = None,
    slots: Optional[List[TemplateSlot]] = None,
) -> Dict[str, Any]:
    ensure_aspose_installed()
    proc = AsposeDocxProcessor()
    doc = proc.load_document_bytes(docx_bytes)
    paragraphs = _scan_paragraph_profiles(doc, proc)
    grids = extract_table_grids_from_docx(docx_bytes)
    if sections is None:
        structured, _ = proc.extract_structured_text(doc)
        sections = _sections_from_structured(structured)
    tables = _scan_table_schemas(grids, sections)
    titles = [p for p in paragraphs if p.role == "title"]
    placeholders = [p for p in paragraphs if p.role == "placeholder"]
    return {
        "role": doc_role,
        "section_count": len(titles),
        "table_count": len(tables),
        "placeholder_count": len(placeholders),
        "sections": [
            {
                "topic": p.section_topic or _section_topic(p.text),
                "text": p.text[:80],
                "style": p.style,
                "font": p.font_name,
                "size_pt": p.font_size_pt,
                "bold": p.bold,
            }
            for p in titles[:40]
        ],
        "tables": [asdict(t) for t in tables],
        "slots_count": len(slots or []),
    }


def _find_template_table_index(
    template_grids: List[TableGrid], *header_keywords: str
) -> int:
    for g in template_grids:
        joined = " ".join(g.col_headers or [])
        if all(kw in joined for kw in header_keywords):
            return g.table_index
    return 0


def _tables_near_section(
    sections: List[SourceSection],
    start_hints: List[str],
    *,
    until_hints: Optional[List[str]] = None,
    max_tables: int = 4,
) -> List[str]:
    """取某章节范围内（含标题前后）的源表格 Markdown。"""
    until_hints = until_hints or []
    start_idx = -1
    end_idx = len(sections)
    for i, sec in enumerate(sections):
        t = sec.title or ""
        st = _section_topic(t)
        if start_idx < 0 and any(h in t or h in st for h in start_hints):
            start_idx = i
        if start_idx >= 0 and i > start_idx and until_hints:
            if any(h in t or h in st or _section_topic(h) == st for h in until_hints):
                end_idx = i
                break
    if start_idx < 0:
        return []
    out: List[str] = []
    for sec in sections[start_idx:end_idx]:
        if sec.style == "Table" or (sec.key.startswith("table_") and sec.body.strip()):
            out.append(sec.body.strip())
            if len(out) >= max_tables:
                break
    return out


def _tables_after_section_topic(
    sections: List[SourceSection], topic_hint: str, *, max_tables: int = 4
) -> List[str]:
    """取某章节之后、下一同级章节之前的源表格 Markdown。"""
    want = _section_topic(topic_hint)
    out: List[str] = []
    in_block = False
    for sec in sections:
        st = _section_topic(sec.title or "")
        if want and (st == want or want in st or st in want):
            in_block = True
            continue
        if not in_block:
            continue
        if sec.style == "Table" or sec.key.startswith("table_"):
            if sec.body.strip():
                out.append(sec.body.strip())
                if len(out) >= max_tables:
                    break
            continue
        if st and _para_is_section_header(sec.title or "", sec.style) and st != want:
            if any(k in st for k in ("结果分析", "性能评估", "实验总结", "遇到的问题")):
                break
    return out


def _infer_environment_content(sections: List[SourceSection]) -> str:
    """源文档无「实验环境」节时，从全文推断硬件/软件/数据（通用关键词）。"""
    corpus = "\n".join(
        f"{s.title}\n{s.body}"
        for s in sections
        if not s.key.startswith("t") and s.style != "Table"
    )
    low = corpus.lower()
    lines: List[str] = []
    hw: List[str] = []
    sw: List[str] = []
    data: List[str] = []
    if re.search(r"\bgpu\b|cuda|显卡|nvidia", low):
        hw.append("GPU 加速计算环境")
    if re.search(r"cpu|内存|ram", low):
        hw.append("CPU / 内存")
    if not hw and re.search(r"clip|faiss|pytorch|tensorflow|python", low):
        hw.append("支持 Python 深度学习的计算机环境")
    for kw, label in (
        ("clip", "CLIP 多模态模型"),
        ("faiss", "FAISS 向量检索"),
        ("pytorch", "PyTorch"),
        ("tensorflow", "TensorFlow"),
        ("python", "Python"),
        ("flask", "Flask"),
        ("fastapi", "FastAPI"),
        ("huggingface", "HuggingFace 模型库"),
    ):
        if kw in low:
            sw.append(label)
    if re.search(r"数据集|测试集|图片|image|coco|imagenet", low):
        data.append("实验用图像/文本数据集")
    if re.search(r"batch|批量|224", low):
        data.append("224×224 批量图像输入")
    if hw:
        lines.append("● 硬件：" + "；".join(dict.fromkeys(hw)))
    if sw:
        lines.append("● 软件：" + "、".join(dict.fromkeys(sw)))
    if data:
        lines.append("● 数据：" + "；".join(dict.fromkeys(data)))
    return "\n".join(lines).strip()


def _extract_placeholder_labels(text: str) -> List[str]:
    """从单元格/段落文本中提取占位符标签。"""
    labels: List[str] = []
    seen: set[str] = set()
    for _, pat in _PLACEHOLDER_RES:
        for m in pat.finditer(text or ""):
            lab = (m.group(1) or "").strip()
            if lab and lab not in seen:
                seen.add(lab)
                labels.append(lab)
    return labels


def _iter_document_tables(doc: Any, aw: Any) -> List[Any]:
    nodes = doc.get_child_nodes(aw.NodeType.TABLE, True)
    tables: List[Any] = []
    for i in range(nodes.count):
        try:
            t = nodes[i].as_table()
            if t is not None:
                tables.append(t)
        except Exception:
            continue
    return tables


def _table_to_grid(table: Any) -> List[List[str]]:
    rows: List[List[str]] = []
    try:
        nrows = table.rows.count
    except Exception:
        return rows
    for ri in range(nrows):
        row_node = table.rows[ri]
        row = row_node
        try:
            if hasattr(row_node, "as_row"):
                r2 = row_node.as_row()
                if r2 is not None:
                    row = r2
        except Exception:
            pass
        cells: List[str] = []
        try:
            ncells = row.cells.count
        except Exception:
            continue
        for ci in range(ncells):
            cell_node = row.cells[ci]
            cell = cell_node
            try:
                if hasattr(cell_node, "as_cell"):
                    c2 = cell_node.as_cell()
                    if c2 is not None:
                        cell = c2
            except Exception:
                pass
            raw = (
                (cell.get_text() or "")
                .replace("\x07", "")
                .replace("\r", "")
                .strip()
            )
            cells.append(raw.replace("\n", "<br/>"))
        rows.append(cells)
    return rows


def _infer_table_headers(grid: List[List[str]]) -> Tuple[List[str], List[str], int, int]:
    """推断列标题行、行标题列。"""
    if not grid:
        return [], [], 0, 0
    col_headers: List[str] = []
    row_headers: List[str] = []
    header_rows = 0
    header_cols = 0
    if len(grid) >= 1:
        first = grid[0]
        if first and sum(1 for c in first if c.strip()) >= max(1, len(first) // 2):
            col_headers = list(first)
            header_rows = 1
    if len(grid) >= 2 and len(grid[0]) >= 2:
        col0 = [grid[ri][0] if grid[ri] else "" for ri in range(len(grid))]
        data_col0 = [x.strip() for x in col0[header_rows:] if x.strip()]
        # 首列数据若多为长句，则是内容列而非行标题列（如「遇到的问题」表）
        label_like = sum(1 for x in data_col0 if _is_label_like_cell(x))
        if data_col0 and label_like >= max(1, len(data_col0) * 2 // 3):
            row_headers = col0
            header_cols = 1
    return col_headers, row_headers, header_rows, header_cols


def extract_table_grids_from_docx(docx_bytes: bytes) -> List[TableGrid]:
    ensure_aspose_installed()
    proc = AsposeDocxProcessor()
    doc = proc.load_document_bytes(docx_bytes)
    aw = proc._aw
    grids: List[TableGrid] = []
    for ti, table in enumerate(_iter_document_tables(doc, aw), start=1):
        rows = _table_to_grid(table)
        if not rows:
            continue
        col_h, row_h, hr, hc = _infer_table_headers(rows)
        grids.append(
            TableGrid(
                table_index=ti,
                rows=rows,
                col_headers=col_h,
                row_headers=row_h,
                header_rows=hr,
                header_cols=hc,
            )
        )
    return grids


def build_source_cell_inventory(grids: List[TableGrid]) -> Dict[str, str]:
    """源文档表格 → 单元格级键值库（坐标 / 表头 / 键值对表）。"""
    inv: Dict[str, str] = {}

    def put(key: str, val: str) -> None:
        v = (val or "").strip()
        k = key.strip()
        if not k or not v:
            return
        if k not in inv or len(v) > len(inv.get(k, "")):
            inv[k] = v

    for g in grids:
        ti = g.table_index
        max_cols = max((len(r) for r in g.rows), default=0)
        # 横向表头行 + 数据行（如 姓名|学号|班级 与下方一行数据）
        if len(g.rows) == 2 and max_cols >= 3 and g.header_rows >= 1:
            header_row = g.rows[0]
            data_row = g.rows[1]
            for ci, head in enumerate(header_row):
                h = head.strip()
                if not h or ci >= len(data_row):
                    continue
                val = data_row[ci].strip()
                if h and val and not _extract_placeholder_labels(h):
                    nk = _norm_key(h)
                    put(f"kv|{nk}", val)
                    put(f"t{ti}|{nk}", val)
        # 两列表单：左列字段名、右列值
        if max_cols == 2 and len(g.rows) >= 2:
            for ri, row in enumerate(g.rows):
                if ri < g.header_rows:
                    continue
                if len(row) < 2:
                    continue
                left, right = row[0].strip(), row[1].strip()
                if left and right and not _extract_placeholder_labels(left):
                    nk = _norm_key(left)
                    put(f"kv|{nk}", right)
                    put(f"t{ti}|{nk}", right)
        for ri, row in enumerate(g.rows):
            for ci, cell in enumerate(row):
                if ri < g.header_rows or ci < g.header_cols:
                    continue
                put(f"t{ti}_r{ri + 1}_c{ci + 1}", cell)
                col_h = ""
                row_h = ""
                if g.col_headers and ci < len(g.col_headers):
                    col_h = g.col_headers[ci].strip()
                if g.row_headers and ri < len(g.row_headers):
                    row_h = g.row_headers[ri].strip()
                if col_h and not _extract_placeholder_labels(col_h):
                    put(f"t{ti}|{_norm_key(col_h)}", cell)
                    if row_h:
                        put(f"t{ti}|{_norm_key(col_h)}|{_norm_key(row_h)}", cell)
                if row_h and not _extract_placeholder_labels(row_h):
                    put(f"t{ti}|r|{_norm_key(row_h)}|c{ci + 1}", cell)
    return inv


def scan_template_table_cell_slots(template_docx: bytes) -> List[TemplateSlot]:
    """扫描模板每张表每个需填充的单元格。"""
    slots: List[TemplateSlot] = []
    seen: set[str] = set()
    grids = extract_table_grids_from_docx(template_docx)

    for g in grids:
        ti = g.table_index
        for ri, row in enumerate(g.rows):
            for ci, cell in enumerate(row):
                cell_plain = (cell or "").replace("<br/>", "\n").strip()
                labels = _extract_placeholder_labels(cell_plain)
                is_empty = not cell_plain or _CELL_EMPTY_RE.match(cell_plain)
                if not labels and not is_empty:
                    continue
                if not labels:
                    col_h = (
                        g.col_headers[ci].strip()
                        if g.col_headers and ci < len(g.col_headers)
                        else ""
                    )
                    row_h = (
                        g.row_headers[ri].strip()
                        if g.row_headers and ri < len(g.row_headers)
                        else ""
                    )
                    labels = [
                        _cell_label_for_slot(
                            row_h=row_h,
                            col_h=col_h,
                            row_index=ri,
                            col_index=ci,
                            header_cols=g.header_cols,
                        )
                    ]
                for lab in labels:
                    sid = f"table_cell:t{ti}:r{ri + 1}:c{ci + 1}:{_norm_key(lab)}"
                    if sid in seen:
                        continue
                    seen.add(sid)
                    ctx_parts = [f"表{ti}", f"行{ri + 1}", f"列{ci + 1}"]
                    if g.col_headers and ci < len(g.col_headers) and g.col_headers[ci].strip():
                        ctx_parts.append(f"列标题:{g.col_headers[ci].strip()}")
                    if g.row_headers and ri < len(g.row_headers) and g.row_headers[ri].strip():
                        ctx_parts.append(f"行标题:{g.row_headers[ri].strip()}")
                    slots.append(
                        TemplateSlot(
                            slot_id=sid,
                            label=lab,
                            kind="table_cell",
                            raw=cell_plain or lab,
                            context=" | ".join(ctx_parts),
                            location_hint="table_cell",
                            table_index=ti,
                            row=ri,
                            col=ci,
                        )
                    )
    return slots


def _resolve_source_table_index(
    template_index: int,
    tpl_by_idx: Dict[int, TableGrid],
    source_grids: List[TableGrid],
) -> int:
    """模板表序号与源表序号不一致时，按列标题匹配（如模板表2↔源表5）。"""
    tg = tpl_by_idx.get(template_index)
    if not tg:
        return 0
    th = [_norm_key(h) for h in (tg.col_headers or []) if h.strip()]

    for sg in source_grids:
        sh = [_norm_key(h) for h in (sg.col_headers or []) if h.strip()]
        if th and sh and th == sh:
            return sg.table_index

    if any("遇到" in (h or "") for h in (tg.col_headers or [])):
        for sg in source_grids:
            if any("遇到" in (h or "") for h in (sg.col_headers or [])):
                return sg.table_index
    if any("指标" in (h or "") for h in (tg.col_headers or [])):
        for sg in source_grids:
            if any("指标" in (h or "") for h in (sg.col_headers or [])):
                return sg.table_index
    if any("排名" in (h or "") for h in (tg.col_headers or [])):
        for sg in source_grids:
            if any("排名" in (h or "") for h in (sg.col_headers or [])):
                return sg.table_index

    src_by_idx = {g.table_index: g for g in source_grids}
    if template_index in src_by_idx:
        sg = src_by_idx[template_index]
        sh = [_norm_key(h) for h in (sg.col_headers or []) if h.strip()]
        if th and sh and th == sh:
            return template_index
        # 序号对得上就用序号。表单式表格（标签列+空值列）常无可比对的列标题，
        # 此前因标题不等直接返回 0，导致「1 模板表 ↔ 1 源表」这种最常见场景下
        # 整表槽位一个都填不上（实测 0/4、0/9、0/6）。
        return template_index
    return 0


def map_table_cells_with_rules(
    slots: List[TemplateSlot],
    cell_inventory: Dict[str, str],
    source_grids: List[TableGrid],
    template_grids: List[TableGrid],
) -> Tuple[List[SlotMapping], List[TemplateSlot]]:
    """表格单元格：表头/键值/同坐标规则匹配。"""
    src_by_idx = {g.table_index: g for g in source_grids}
    tpl_by_idx = {g.table_index: g for g in template_grids}
    mapped: List[SlotMapping] = []
    remaining: List[TemplateSlot] = []

    for slot in slots:
        if slot.kind != "table_cell":
            remaining.append(slot)
            continue
        nk = _norm_key(slot.label)
        value = ""
        source_key = ""
        confidence = 0.0
        method = ""
        ti = slot.table_index
        src_ti = _resolve_source_table_index(ti, tpl_by_idx, source_grids)
        ri, ci = slot.row, slot.col
        tg = tpl_by_idx.get(ti)
        is_data_row = bool(tg and ri >= tg.header_rows)
        data_rows_src = 0
        rel_row = -1
        if tg and src_ti and src_ti in src_by_idx:
            sg = src_by_idx[src_ti]
            data_rows_src = max(0, len(sg.rows) - sg.header_rows)
            rel_row = ri - tg.header_rows if ri >= tg.header_rows else ri
        beyond_source = is_data_row and rel_row >= data_rows_src

        if not value.strip() and src_ti and not beyond_source:
            coord = f"t{src_ti}_r{ri + 1}_c{ci + 1}"
            if coord in cell_inventory:
                value = cell_inventory[coord]
                source_key = coord
                confidence = 0.88
                method = "rule_table_coord"

        if not value.strip() and src_ti and src_ti in src_by_idx and ti in tpl_by_idx and not beyond_source:
            sg, tg = src_by_idx[src_ti], tpl_by_idx[ti]
            sri = ri
            src_rows = len(sg.rows)
            rel_row = ri - tg.header_rows if ri >= tg.header_rows else ri
            data_rows_src = max(0, len(sg.rows) - sg.header_rows)
            if rel_row >= data_rows_src:
                rel_row = -1
            if sg.header_rows and ri >= tg.header_rows and rel_row >= 0:
                sri = sg.header_rows + rel_row
                sri = min(sri, src_rows - 1)
            elif rel_row >= 0:
                sri = rel_row
            else:
                sri = -1
            if 0 <= sri < src_rows and ci < len(sg.rows[sri]):
                cand = sg.rows[sri][ci].strip()
                if cand and not _extract_placeholder_labels(cand):
                    value = cand
                    source_key = f"t{src_ti}_r{sri + 1}_c{ci + 1}"
                    confidence = 0.86
                    method = "rule_table_position"

        if not value.strip() and src_ti and not beyond_source:
            scoped = f"t{src_ti}|{nk}"
            if scoped in cell_inventory:
                value = cell_inventory[scoped]
                source_key = scoped
                confidence = 0.87
                method = "rule_table_scoped"

        _form_kv = frozenset(
            {
                _norm_key("姓名"),
                _norm_key("学号"),
                _norm_key("班级"),
                _norm_key("日期"),
                _norm_key("实验名称"),
            }
        )
        if not value.strip() and (not is_data_row or nk in _form_kv):
            for key, val in cell_inventory.items():
                if key == f"kv|{nk}" or key.endswith(f"|{nk}") or f"|{nk}|" in key:
                    value = val
                    source_key = key
                    confidence = 0.9
                    method = "rule_table_kv"
                    break

        if not value.strip() and src_ti and not beyond_source:
            for key, val in cell_inventory.items():
                if key.startswith(f"t{src_ti}|") and _norm_key(slot.label) in key:
                    value = val
                    source_key = key
                    confidence = 0.84
                    method = "rule_table_header"
                    break

        if value.strip():
            mapped.append(
                SlotMapping(
                    slot_id=slot.slot_id,
                    label=slot.label,
                    value=value.strip(),
                    confidence=confidence,
                    method=method,
                    source_key=source_key,
                    needs_review=confidence < CONFIDENCE_RULE_HIGH,
                )
            )
        else:
            remaining.append(slot)

    return mapped, remaining


def _filter_table_slots_beyond_source(
    slots: List[TemplateSlot],
    source_grids: List[TableGrid],
    template_grids: List[TableGrid],
) -> List[TemplateSlot]:
    """模板表格空行多于源数据时，跳过超出源行数的单元格槽位。"""
    src_by_idx = {g.table_index: g for g in source_grids}
    tpl_by_idx = {g.table_index: g for g in template_grids}
    out: List[TemplateSlot] = []
    for slot in slots:
        if slot.kind != "table_cell":
            out.append(slot)
            continue
        ti = slot.table_index
        src_ti = _resolve_source_table_index(ti, tpl_by_idx, source_grids)
        if not src_ti or src_ti not in src_by_idx or ti not in tpl_by_idx:
            out.append(slot)
            continue
        sg, tg = src_by_idx[src_ti], tpl_by_idx[ti]
        data_rows_src = max(0, len(sg.rows) - sg.header_rows)
        rel_row = slot.row - tg.header_rows if slot.row >= tg.header_rows else slot.row
        if rel_row >= data_rows_src:
            continue
        out.append(slot)
    return out


def _set_table_cell_text(proc: AsposeDocxProcessor, table: Any, row: int, col: int, text: str) -> None:
    from vendor.aspose_docx_processor import _set_paragraph_text_keep_doc  # noqa: PLC0415

    aw = proc._aw
    try:
        row_node = table.rows[row]
        row_obj = row_node.as_row() if hasattr(row_node, "as_row") else row_node
        cell_node = row_obj.cells[col]
        cell = cell_node.as_cell() if hasattr(cell_node, "as_cell") else cell_node
    except Exception as e:
        logger.debug("table cell access failed r=%s c=%s: %s", row, col, e)
        return
    txt = (text or "").replace("<br/>", "\n")
    if cell.paragraphs.count == 0:
        cell.append_child(aw.Run(cell.document, txt))
        return
    for pi in range(cell.paragraphs.count):
        para = cell.paragraphs[pi]
        if pi == 0:
            _set_paragraph_text_keep_doc(aw, para, txt)
        else:
            _set_paragraph_text_keep_doc(aw, para, "")


def _para_plain_text(para: Any) -> str:
    return (
        (para.get_text() or "")
        .replace("\x07", "")
        .replace("\r", "")
        .strip()
    )


def _ensure_paragraph(node: Any, aw: Any) -> Any:
    if node is None:
        return None
    try:
        if node.node_type == aw.NodeType.PARAGRAPH:
            if hasattr(node, "as_paragraph"):
                p = node.as_paragraph()
                return p if p is not None else node
            return node
    except Exception:
        pass
    try:
        return node.get_ancestor(aw.NodeType.PARAGRAPH)
    except Exception:
        return None


def _collect_bookmark_paragraphs(bm: Any, aw: Any) -> List[Any]:
    """按书签实际覆盖的正文，收集其段落节点（避免误扫到下一节）。"""
    start_p = _ensure_paragraph(bm.bookmark_start.get_ancestor(aw.NodeType.PARAGRAPH), aw)
    if start_p is None:
        return []
    target = (bm.text or "").replace("\r", "\n").strip()
    if not target:
        return [start_p]
    paras: List[Any] = []
    acc: List[str] = []
    cur = start_p
    while cur is not None and cur.node_type == aw.NodeType.PARAGRAPH:
        t = _para_plain_text(cur)
        paras.append(_ensure_paragraph(cur, aw) or cur)
        acc.append(t)
        joined = "\n".join(acc)
        if joined == target:
            break
        if len(joined) > len(target) + 2:
            paras.pop()
            break
        if len(acc) > 1 and _CN_SECTION_RE.match(t) and not _CN_SECTION_RE.match(acc[0]):
            paras.pop()
            break
        nxt = cur.next_sibling
        while nxt is not None and nxt.node_type != aw.NodeType.PARAGRAPH:
            nxt = nxt.next_sibling
        cur = nxt
    return paras


def _is_body_placeholder_para(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if _PLACEHOLDER_HINT_RE.match(t):
        return True
    return any(h in t for h in _SECTION_BODY_HINTS)


def _is_subsection_heading(text: str) -> bool:
    t = (text or "").strip()
    if re.match(r"^\d+\.\s+\S", t):
        return True
    return any(
        k in t
        for k in ("错误案例", "成功案例", "测试结果", "粘贴一张")
    )


def _iter_body_paragraphs(doc: Any, aw: Any):
    """正文区段落（跳过表格内段落，表格由 table_cell 处理）。"""
    try:
        nodes = doc.get_child_nodes(aw.NodeType.PARAGRAPH, True)
        for i in range(nodes.count):
            node = nodes[i]
            try:
                if node.get_ancestor(aw.NodeType.TABLE) is not None:
                    continue
                para = node.as_paragraph()
                if para is not None:
                    yield para
            except Exception:
                continue
    except Exception as e:
        logger.debug("iter body paragraphs: %s", e)


def _is_table_like_section(sec: SourceSection) -> bool:
    if sec.style == "Table" or sec.key.startswith("table_"):
        return True
    body = (sec.body or "").strip()
    title = (sec.title or "").strip()
    if body.startswith("|") and "|" in body[1:]:
        return True
    if title.startswith("表格") and body.startswith("|"):
        return True
    return False


def _parse_reflective_qa(text: str) -> List[Tuple[str, str]]:
    """解析源文档「Q1:…\\n答案」或「问句\\n答案」式思考题（双换行分隔多组）。"""
    raw = (text or "").strip()
    if not raw:
        return []
    out: List[Tuple[str, str]] = []
    if re.search(r"Q\d+\s*[:：]", raw, re.I):
        chunks = re.split(r"\n(?=Q\d+\s*[:：])", raw)
        for chunk in chunks:
            chunk = chunk.strip()
            if not chunk:
                continue
            lines = chunk.split("\n", 1)
            q = lines[0].strip()
            a = lines[1].strip() if len(lines) > 1 else ""
            if a:
                out.append((q, a))
        if out:
            return out
    for block in re.split(r"\n\n+", raw):
        block = block.strip()
        if not block or block.startswith("|"):
            continue
        lines = block.split("\n", 1)
        q = lines[0].strip()
        a = lines[1].strip() if len(lines) > 1 else ""
        if q and a and not q.startswith("表格"):
            out.append((q, a))
    return out


def _reflective_prompt_match(prompt: str, question: str) -> float:
    p = _section_topic(re.sub(r"[？?]", "", prompt))
    q = _section_topic(re.sub(r"[？?]", "", question))
    if not p or not q:
        return 0.0
    if p == q or p in q or q in p:
        return 1.0
    for kw in ("收获", "耗时", "优化", "部署", "检索", "实验"):
        if kw in p and kw in q:
            return 0.85
    return 0.0


def _apply_paragraph_placeholder(
    doc: Any, proc: AsposeDocxProcessor, label: str, raw: str, value: str
) -> bool:
    """在模板原段落原位替换占位符，保留段落样式。"""
    from vendor.aspose_docx_processor import _set_paragraph_text_keep_doc  # noqa: PLC0415

    aw = proc._aw
    label = (label or "").strip()
    raw = (raw or label).strip()
    value = (value or "").replace("<br/>", "\n").strip()
    if not value:
        return False

    def _strip_dup_label(val: str, lbl: str, line: str) -> str:
        """去掉值开头与**同一行已有标签**重复的部分。

        模型常把字段名连同值一起返回（模板 `会议主题：____` →
        值 `会议主题：第三季度项目进度复盘`）。由于本行左侧的标签文字在
        原位保留，直接代入就会得到「会议主题：会议主题：…」。
        只在本行确已包含该标签时才剥离，避免误裁正常值。
        """
        lbl = (lbl or "").strip().rstrip("：:").strip()
        # label 形如「会议主题：____」——尾部的下划线是空白占位，不属于标签名；
        # 末尾残留的中文冒号也要一起去掉，否则永远匹配不到。
        lbl = re.sub(r"[_…\s]+$", "", lbl).rstrip("：:").strip()
        if not lbl:
            return val
        # label 可能是「6. 标签下划线：测试环境：____」这种带序号前缀的整行，
        # 而值只重复了**最后一段**字段名（`测试环境：…`）。因此同时准备
        # 「整行去掉序号」与「最后一段」两种候选，取能匹配上的那个。
        cands = [lbl]
        tail = re.split(r"[：:]", lbl)[-1].strip()
        if tail and tail != lbl:
            cands.append(tail)
        for cand in cands:
            if cand not in line and (cand + "：") not in line and (cand + ":") not in line:
                continue
            # 模型有时把值写成 markdown 列表项（`- 讨论内容：…`），先剥列表符号
            v = re.sub(r"^[-*•●]\s*", "", val.lstrip()).lstrip()
            for sep in ("：", ":", " ", "　", "、"):
                if v.startswith(cand + sep):
                    return v[len(cand) + len(sep):].lstrip()
            if v.startswith(cand) and len(v) > len(cand):
                return v[len(cand):].lstrip()
        return re.sub(r"^[-*•●]\s*", "", val.lstrip()).lstrip()

    for para in _iter_body_paragraphs(doc, aw):
        t = _para_plain_text(para)
        if not t:
            continue
        if (t == label or t == raw) and re.search(r"_{2,}", t):
            # 「实验名称：________」类空栏：只填下划线，保留左侧字段名，
            # 而不是整段替换成值（否则字段名被吞，读者看不出这一栏是什么）。
            _set_paragraph_text_keep_doc(
                aw, para, re.sub(r"_{2,}", _strip_dup_label(value, label, t), t)
            )
            return True
        if t == label or t == raw:
            _set_paragraph_text_keep_doc(aw, para, value)
            return True
        if _is_body_placeholder_para(t) and (label in t or raw in t or t in label or t in raw):
            # 同上：整段替换前先剥掉重复标签（行内已有该标签时）
            _set_paragraph_text_keep_doc(aw, para, _strip_dup_label(value, label, t))
            return True
        if re.search(r"_{2,}", t) and any(kw in label[:8] for kw in ("硬件", "软件", "数据", "案例")):
            if any(kw in t[:8] for kw in ("硬件", "软件", "数据", "案例")):
                line = value.lstrip("●").strip() if value.startswith("●") else value
                line = _strip_dup_label(line, label, t)
                if re.search(r"_{2,}", t) and line:
                    _set_paragraph_text_keep_doc(aw, para, re.sub(r"_{2,}", line, t))
                else:
                    _set_paragraph_text_keep_doc(aw, para, line)
                return True
        # 先按完整占位符 token（{{x}} / ${x} / 【x】）替换。
        # 必须早于下面的 raw 分支：当 raw 缺失而回退成裸 label 时，
        # t.replace(label, value) 会替换**所有**出现位置，
        # 把「编写人：{{编写人}}」里的标签一起吞掉（实测复现）。
        for pat in (
            "{{" + label + "}}",
            "${" + label + "}",
            "【" + label + "】",
        ):
            if pat in t:
                _set_paragraph_text_keep_doc(aw, para, t.replace(pat, value))
                return True
        if raw and raw in t and raw != t:
            _set_paragraph_text_keep_doc(aw, para, t.replace(raw, value))
            return True
    return False


def _apply_inline_blank(
    doc: Any, proc: AsposeDocxProcessor, label: str, raw: str, value: str
) -> bool:
    """句内填空：把 ``____`` 换成值，**保留整句其余文字与版式**。

    公文/合同里大量出现「不少于____个」「受理时限压缩至____个工作日」这类
    句子中间的空白。它不能整段替换成值（否则整句话没了），必须只填空白。
    定位方式：用 ``raw``（模板原句）匹配到段落，再按 ``label`` 在句中的位置
    替换**紧邻其后**的那个 ``____``。
    """
    from vendor.aspose_docx_processor import _set_paragraph_text_keep_doc  # noqa: PLC0415

    aw = proc._aw
    label = (label or "").strip()
    raw = (raw or "").strip()
    value = (value or "").replace("<br/>", "\n").strip()
    if not value or not label:
        return False

    blank_re = re.compile(r"_{2,}|…{2,}")

    def _candidates():
        """句内空白可能落在正文段落，也可能落在**表格单元格**里
        （如实验报告签名行的「____ 年 ____ 月 ____ 日」）。
        `_iter_body_paragraphs` 刻意跳过表格，这里必须自己补上。"""
        for para in _iter_body_paragraphs(doc, aw):
            yield para
        try:
            tnodes = doc.get_child_nodes(aw.NodeType.TABLE, True)
            for i in range(tnodes.count):
                table = tnodes[i].as_table()
                if table is None:
                    continue
                pnodes = table.get_child_nodes(aw.NodeType.PARAGRAPH, True)
                for j in range(pnodes.count):
                    para = pnodes[j].as_paragraph()
                    if para is not None:
                        yield para
        except Exception as e:  # pragma: no cover - 防御
            logger.debug("iter table paragraphs for inline blank: %s", e)

    for para in _candidates():
        t = _para_plain_text(para)
        if not t or not blank_re.search(t):
            continue
        # 日期组特例：「____ 年 ____ 月 ____ 日」整体替换成值里的「YYYY 年 MM 月 DD 日」
        # （值可能是「2026 年 09 月 18 日」「2026-09-18」等）。必须最先处理，
        # 否则下面按「第一个空白」定位会只替换掉一格、把年月日拆散。
        date_group = re.search(
            r"(?:_{2,}|…{2,})\s*年\s*(?:_{2,}|…{2,})\s*月\s*(?:_{2,}|…{2,})\s*日",
            t,
        )
        if date_group and date_group.start() >= max(0, t.find(label) if label in t else 0):
            nums = re.findall(r"\d+", value)
            if len(nums) >= 3:
                def _pad(n: str) -> str:
                    return n.zfill(2) if len(n) < 2 else n

                repl = f"{nums[0]} 年 {_pad(nums[1])} 月 {_pad(nums[2])} 日"
                _set_paragraph_text_keep_doc(
                    aw, para, t[: date_group.start()] + repl + t[date_group.end() :]
                )
                return True
        # label 可能带「（单位）」后缀（同一句多空白时用来区分）——定位时要剥掉
        want_unit = ""
        m_unit = re.search(r"（(年|月|日|时|分|个|万元|元|P|个工作日|天)）\s*$", label)
        if m_unit:
            want_unit = m_unit.group(1)
            label = label[: m_unit.start()].strip()
        # 优先按「原句」精确定位；回退到「标签在句中」定位
        if raw and raw in t:
            anchor = t.index(raw) + raw.index(label) if label in raw else t.index(raw)
        else:
            m = re.search(re.escape(label) + r"\s*", t)
            if not m:
                continue
            anchor = m.start()
        # 找 anchor 之后匹配的那个空白：带单位后缀时，要求空白紧后就是这个单位
        base = max(0, anchor)
        if want_unit:
            # 优先取下 unit 前已有该值、后面又要填单位的那个空白
            cand = None
            for bm in blank_re.finditer(t, base):
                nxt = t[bm.end() : bm.end() + 4].lstrip()
                if nxt.startswith(want_unit):
                    cand = bm
                    break
            nxt = cand
        else:
            nxt = None
            for bm in blank_re.finditer(t, base):
                nxt = bm
                break
        if nxt is None:
            continue
        # 幂等/去重：模型常把「字段名」连同值一起返回（模板原句已带该标签，
        # 例如模板 `会议主题：____` → 值 `会议主题：第三季度项目进度复盘`），
        # 直接在空白处插入会得到「会议主题：会议主题：…」。
        # 这里剥掉值开头与模板标签重复的部分（含 `：`/`:` 与紧跟的空白）。
        if label:
            for sep in ("：", ":", " ", "　", "、"):
                dup = label + sep
                if value.startswith(dup):
                    value = value[len(dup):].lstrip()
                    break
            else:
                if value.startswith(label) and len(value) > len(label):
                    value = value[len(label):].lstrip()
        if not value:
            return False
        # 幂等保护：若紧邻空白之前已经有该值（说明本句已被填过），
        # 或空白之后的文字已经等于 value（模型把值同时写进了 label 与空白），
        # 就不要再拼一次，否则出现「不少于12…个…12」这类重复。
        pre = t[max(0, nxt.start() - len(value)) : nxt.start()]
        if pre == value:
            return True
        tail = t[nxt.end() : nxt.end() + len(value)]
        if tail == value:
            _set_paragraph_text_keep_doc(
                aw, para, t[: nxt.start()] + " " + t[nxt.end() + len(value) :]
            )
            return True
        # 值里若已经包含空白后面的量词（如值=「12个」而句尾是「个示范场景」），
        # 去掉重复量词，避免「12个个」。
        post_char = t[nxt.end() : nxt.end() + 1]
        if post_char and value.endswith(post_char):
            value = value[: -len(post_char)]
        _set_paragraph_text_keep_doc(aw, para, t[: nxt.start()] + value + t[nxt.end() :])
        return True
    return False


def _para_is_list_item(para: Any) -> bool:
    try:
        return bool(para.list_format.is_list_item)
    except Exception:
        return False


def _strip_manual_prefix(text: str) -> str:
    """去掉源文档手打编号，避免与 Word 自动编号叠加成「1. 2. xxx」。"""
    t = (text or "").strip()
    t = re.sub(r"^Q\d+\s*[:：]\s*", "", t, flags=re.I)
    t = re.sub(r"^\d+\.\s*", "", t)
    return t.strip()


def _text_for_list_para(para: Any, text: str) -> str:
    if _para_is_list_item(para):
        return _strip_manual_prefix(text)
    return (text or "").strip()


def _insert_indented_answer_after(
    doc: Any, aw: Any, proc: AsposeDocxProcessor, after_para: Any, answer: str
) -> None:
    """在问句段后插入答案段：无编号、首行缩进两字符。"""
    from vendor.aspose_docx_processor import _set_paragraph_text_keep_doc  # noqa: PLC0415

    answer = (answer or "").strip()
    if not answer:
        return
    anchor = _ensure_paragraph(after_para, aw)
    if anchor is None:
        return
    builder = aw.DocumentBuilder(doc)
    builder.move_to(anchor)
    builder.insert_paragraph()
    new_p = _ensure_paragraph(builder.current_paragraph, aw)
    if new_p is None:
        return
    try:
        new_p.list_format.remove_numbers()
    except Exception:
        pass
    fmt = new_p.paragraph_format
    try:
        fmt.style = doc.styles.get_by_name("First Paragraph")
    except Exception:
        try:
            fmt.style = doc.styles.get_by_name("Body Text")
        except Exception:
            pass
    try:
        fmt.character_unit_first_line_indent = 2.0
        fmt.character_unit_left_indent = 0.0
    except Exception:
        fmt.first_line_indent = 24.0
        fmt.left_indent = 0.0
    _set_paragraph_text_keep_doc(aw, new_p, answer)


def _apply_reflective_qa_bookmark(
    doc: Any, proc: AsposeDocxProcessor, paras: List[Any], value: str
) -> bool:
    """实验总结：保留模板编号问句，下一行首行缩进两格写答案（答案不再编号）。"""
    aw = proc._aw
    qa = _parse_reflective_qa(value)
    if not qa:
        return False
    prompt_paras = [p for p in paras[1:] if _para_is_list_item(p)]
    if not prompt_paras:
        prompt_paras = [
            p
            for p in paras[1:]
            if not _CN_SECTION_RE.match(_para_plain_text(p))
            and not _is_body_placeholder_para(_para_plain_text(p))
        ]
    if not prompt_paras:
        return False
    used: set[int] = set()
    matched = 0
    for prompt_para in prompt_paras:
        prompt_text = _para_plain_text(prompt_para)
        best_i = -1
        best_score = 0.35
        for i, (q, a) in enumerate(qa):
            if i in used or not a:
                continue
            score = _reflective_prompt_match(prompt_text, q)
            if score > best_score:
                best_score = score
                best_i = i
        if best_i < 0:
            for i, (_, a) in enumerate(qa):
                if i not in used and a:
                    best_i = i
                    break
        if best_i < 0:
            continue
        _, answer = qa[best_i]
        _insert_indented_answer_after(doc, aw, proc, prompt_para, answer)
        used.add(best_i)
        matched += 1
    return matched > 0


def _apply_steps_bookmark(
    doc: Any, proc: AsposeDocxProcessor, paras: List[Any], value_lines: List[str]
) -> bool:
    """实验步骤：写入模板已有编号列表，去掉源文档手打「1. 2.」。"""
    from vendor.aspose_docx_processor import _set_paragraph_text_keep_doc  # noqa: PLC0415

    aw = proc._aw
    if not paras or not value_lines:
        return False
    step_paras = [p for p in paras[1:] if _para_is_list_item(p)]
    if not step_paras:
        step_paras = [
            p
            for p in paras[1:]
            if not _is_body_placeholder_para(_para_plain_text(p))
            and not _CN_SECTION_RE.match(_para_plain_text(p))
        ]
    for para in paras[1:]:
        if _is_body_placeholder_para(_para_plain_text(para)):
            p = _ensure_paragraph(para, aw)
            if p is not None:
                _set_paragraph_text_keep_doc(aw, p, "")
                try:
                    p.paragraph_format.character_unit_first_line_indent = 0.0
                except Exception:
                    pass
    for i, line in enumerate(value_lines):
        if i >= len(step_paras):
            break
        p = _ensure_paragraph(step_paras[i], aw)
        if p is not None:
            _set_paragraph_text_keep_doc(aw, p, _text_for_list_para(p, line))
    return bool(step_paras)


def _apply_bookmark_mapping(
    doc: Any, proc: AsposeDocxProcessor, label: str, value: str
) -> bool:
    """按段落写入书签内容，保留标题与正文分属不同段落（避免 PDF 中标题正文粘连）。"""
    from vendor.aspose_docx_processor import _set_paragraph_text_keep_doc  # noqa: PLC0415

    aw = proc._aw
    try:
        bm = doc.range.bookmarks.get_by_name(label)
    except Exception:
        return False
    if bm is None:
        return False

    paras = _collect_bookmark_paragraphs(bm, aw)
    if not paras:
        return False

    value = (value or "").replace("<br/>", "\n").strip()
    if not value:
        return False

    value_lines = [ln.strip() for ln in value.split("\n") if ln.strip()]
    if not value_lines:
        return False

    topic = _section_topic(label)

    # 表格专节：只保留标题，正文由 table_cell 写入模板表格
    if topic in _table_only_section_topics():
        head_t = _para_plain_text(paras[0])
        if _CN_SECTION_RE.match(head_t):
            _set_paragraph_text_keep_doc(aw, paras[0], head_t.split("\n")[0].strip())
        return True

    # 实验总结：问句保留，答案另起段落
    if topic == _section_topic("实验总结与思考"):
        if _apply_reflective_qa_bookmark(doc, proc, paras, value):
            head_t = _para_plain_text(paras[0])
            if _CN_SECTION_RE.match(head_t):
                _set_paragraph_text_keep_doc(aw, paras[0], head_t.split("\n")[0].strip())
            return True

    # 实验步骤：使用模板自动编号列表，不写入手动「1. 2.」
    if topic == _section_topic("实验内容与步骤"):
        head_t = _para_plain_text(paras[0])
        if _CN_SECTION_RE.match(head_t):
            _set_paragraph_text_keep_doc(aw, paras[0], head_t.split("\n")[0].strip())
        if _apply_steps_bookmark(doc, proc, paras, value_lines):
            return True

    # 子小节书签：保留「2. 错误案例分析」等标题段，只填正文/案例段
    if topic in _subsection_bookmark_topics():
        if paras and _is_subsection_heading(_para_plain_text(paras[0])):
            _set_paragraph_text_keep_doc(aw, paras[0], _para_plain_text(paras[0]).split("\n")[0].strip())
            body_paras = paras[1:]
        else:
            body_paras = paras
        if not body_paras:
            p0 = _ensure_paragraph(paras[-1], aw)
            if p0 is not None:
                _set_paragraph_text_keep_doc(aw, p0, value_lines[0])
            return True
        if len(value_lines) == 1:
            tgt = next(
                (p for p in body_paras if _is_body_placeholder_para(_para_plain_text(p)) or re.search(r"_{2,}", _para_plain_text(p))),
                body_paras[0],
            )
            p = _ensure_paragraph(tgt, aw)
            if p is not None:
                _set_paragraph_text_keep_doc(aw, p, value_lines[0])
            for p in body_paras:
                pp = _ensure_paragraph(p, aw)
                if pp is not None and pp != tgt and _is_body_placeholder_para(_para_plain_text(pp)):
                    _set_paragraph_text_keep_doc(aw, pp, "")
            return True
        for i, line in enumerate(value_lines):
            if i < len(body_paras):
                p = _ensure_paragraph(body_paras[i], aw)
                if p is not None:
                    _set_paragraph_text_keep_doc(aw, p, _text_for_list_para(p, line))
        return True

    # 首段：仅保留标题行
    head_t = _para_plain_text(paras[0])
    if _CN_SECTION_RE.match(head_t) or _section_topic(head_t) == _section_topic(label):
        title_only = head_t.split("\n")[0].strip()
        for hint in _SECTION_BODY_HINTS:
            title_only = title_only.replace(hint, "").strip()
        _set_paragraph_text_keep_doc(aw, paras[0], title_only)
        body_paras = paras[1:]
    else:
        body_paras = paras

    if not body_paras:
        if topic in _table_only_section_topics():
            return True
        builder = aw.DocumentBuilder(doc)
        builder.move_to(paras[-1])
        for line in value_lines:
            builder.insert_paragraph()
            _set_paragraph_text_keep_doc(aw, builder.current_paragraph, line)
        return True

    # 环境类：硬件/软件/数据各行原位填入，保留模板分段
    if len(body_paras) >= 2 and any(
        kw in _para_plain_text(p) for p in body_paras for kw in ("硬件", "软件", "数据")
    ):
        buckets: Dict[str, List[str]] = {"硬件": [], "软件": [], "数据": []}
        for line in value_lines:
            ln = line.lstrip("●").strip()
            if "硬件" in ln[:8]:
                buckets["硬件"].append(ln)
            elif any(k in ln[:10] for k in ("软件", "依赖", "库", "Python")):
                buckets["软件"].append(ln)
            elif any(k in ln[:10] for k in ("数据", "测试")):
                buckets["数据"].append(ln)
        for para in body_paras:
            pt = _para_plain_text(para)
            key = ""
            if "硬件" in pt[:6]:
                key = "硬件"
            elif "软件" in pt[:6] or "python" in pt.lower()[:12]:
                key = "软件"
            elif "数据" in pt[:6]:
                key = "数据"
            if not key or not buckets[key]:
                continue
            p = _ensure_paragraph(para, aw)
            if p is not None:
                _set_paragraph_text_keep_doc(aw, p, "\n".join(buckets[key]))
        return True

    # 通用：跳过占位提示段，将正文逐段写入
    slots: List[Any] = []
    for para in body_paras:
        t = _para_plain_text(para)
        if _is_body_placeholder_para(t):
            slots.append(para)
        elif not slots:
            slots.append(para)
        else:
            slots.append(para)

    if not slots:
        slots = list(body_paras)

    for i, line in enumerate(value_lines):
        if i < len(slots):
            para = _ensure_paragraph(slots[i], aw)
            if para is not None:
                _set_paragraph_text_keep_doc(aw, para, _text_for_list_para(para, line))
        else:
            builder = aw.DocumentBuilder(doc)
            builder.move_to(_ensure_paragraph(slots[-1], aw) or slots[-1])
            builder.insert_paragraph()
            new_p = _ensure_paragraph(builder.current_paragraph, aw)
            if new_p is not None:
                _set_paragraph_text_keep_doc(aw, new_p, _text_for_list_para(new_p, line))
                slots.append(new_p)

    filled_ids = {id(_ensure_paragraph(p, aw) or p) for p in slots[: len(value_lines)]}
    for para in body_paras:
        p = _ensure_paragraph(para, aw)
        if p is None:
            continue
        if id(p) in filled_ids:
            continue
        t = _para_plain_text(p)
        if t and t not in value_lines and _is_body_placeholder_para(t):
            _set_paragraph_text_keep_doc(aw, p, "")
        elif t and t not in value_lines and not any(t == ln for ln in value_lines):
            _set_paragraph_text_keep_doc(aw, p, "")

    return True


def _cleanup_paragraphs_before_table(
    doc: Any, aw: Any, proc: AsposeDocxProcessor, heading_topic: str, table_index: int
) -> None:
    """清除章节标题与指定表格之间误插入的正文段，只保留标题+表格。"""
    from vendor.aspose_docx_processor import _set_paragraph_text_keep_doc  # noqa: PLC0415

    tables = _iter_document_tables(doc, aw)
    if table_index <= 0 or table_index > len(tables):
        return
    target_table = tables[table_index - 1]
    heading_para = None
    for para in _iter_body_paragraphs(doc, aw):
        t = _para_plain_text(para)
        if not t:
            continue
        if _section_topic(t) == heading_topic or (
            heading_topic in _section_topic(t) and _CN_SECTION_RE.match(t)
        ):
            heading_para = _ensure_paragraph(para, aw)
            break
    if heading_para is None:
        return
    cur = heading_para.next_sibling
    while cur is not None and cur != target_table:
        nxt = cur.next_sibling
        if cur.node_type == aw.NodeType.PARAGRAPH:
            p = _ensure_paragraph(cur, aw)
            if p is not None:
                t = _para_plain_text(p)
                if t and not _CN_SECTION_RE.match(t):
                    try:
                        p.remove()
                    except Exception:
                        _set_paragraph_text_keep_doc(aw, p, "")
        cur = nxt


def _clone_table_row(table: Any, row_index: int) -> Any:
    """克隆指定行并追加到表末；清空单元格文字，保留版式。"""
    row_node = table.rows[row_index]
    row = row_node.as_row() if hasattr(row_node, "as_row") else row_node
    cloned = row.clone(True)
    try:
        table.rows.add(cloned)
    except Exception:
        # 部分版本用 insert
        table.insert_after(cloned, table.rows[table.rows.count - 1])
    new_row = table.rows[table.rows.count - 1]
    nr = new_row.as_row() if hasattr(new_row, "as_row") else new_row
    try:
        for ci in range(nr.cells.count):
            cell = nr.cells[ci]
            cobj = cell.as_cell() if hasattr(cell, "as_cell") else cell
            for p in list(cobj.paragraphs):
                try:
                    p_obj = p.as_paragraph() if hasattr(p, "as_paragraph") else p
                    # 清空 runs
                    for r in list(p_obj.runs):
                        r_obj = r.as_run() if hasattr(r, "as_run") else r
                        r_obj.text = ""
                except Exception:
                    pass
    except Exception as e:
        logger.debug("clear cloned row cells: %s", e)
    return new_row


def _ensure_table_data_rows(
    doc: Any,
    proc: AsposeDocxProcessor,
    *,
    table_index: int,
    data_row_count: int,
    header_rows: int = 1,
) -> None:
    """模板表格数据行不足时按末行版式追加空行。"""
    if data_row_count < 0:
        return
    aw = proc._aw
    tables = _iter_document_tables(doc, aw)
    if table_index <= 0 or table_index > len(tables):
        return
    table = tables[table_index - 1]
    header_rows = max(0, min(header_rows, table.rows.count))
    needed = header_rows + max(0, data_row_count)
    while table.rows.count < needed:
        ref_i = table.rows.count - 1 if table.rows.count > 0 else 0
        _clone_table_row(table, ref_i)


def _trim_table_data_rows(
    doc: Any,
    proc: AsposeDocxProcessor,
    *,
    table_index: int,
    data_row_count: int,
    header_rows: int = 1,
    also_drop_trailing_empty: bool = True,
) -> None:
    """
    按目标数据行数删多余行；并可再删末尾全空数据行。
    data_row_count: 需要保留的数据行数（不含表头）。
    """
    aw = proc._aw
    tables = _iter_document_tables(doc, aw)
    if table_index <= 0 or table_index > len(tables):
        return
    table = tables[table_index - 1]
    header_rows = max(0, min(header_rows, table.rows.count))
    needed = header_rows + max(0, data_row_count)
    # 先按源数据行数裁掉多余模板行
    while table.rows.count > max(needed, header_rows):
        # 安全闸：末行已有内容就停手。
        # 行数不够只是版式问题，把刚填进去的数据删掉则是内容丢失，两者不可同等对待。
        grid = _table_to_grid(table)
        last = grid[-1] if grid else []
        if any((c or "").strip() for c in last):
            break
        try:
            table.rows[table.rows.count - 1].remove()
        except Exception:
            row = table.rows[table.rows.count - 1]
            (row.as_row() if hasattr(row, "as_row") else row).remove()
    if not also_drop_trailing_empty:
        return
    # 再删末尾仍全空的数据行（保留至少 header）
    while table.rows.count > header_rows:
        grid = _table_to_grid(table)
        last = grid[-1] if grid else []
        if any((c or "").strip() for c in last):
            break
        try:
            table.rows[table.rows.count - 1].remove()
        except Exception:
            break


def _sync_tables_to_source(
    doc: Any,
    proc: AsposeDocxProcessor,
    *,
    template_grids: List[TableGrid],
    source_grids: List[TableGrid],
) -> None:
    """按源文档表格数据行数，增删模板对应表的行（解决空行多余/行不够）。"""
    src_by_idx = {g.table_index: g for g in source_grids}
    tpl_by_idx = {g.table_index: g for g in template_grids}
    for ti, tg in tpl_by_idx.items():
        # 竖排「标签-值」表（每行一个字段，如实验报告封面：实验名称/姓名/学号/班级/日期）：
        # 它的行数 = 字段个数，与源表「记录条数」完全不是一回事。
        # 按源数据行数去裁会把已经填好的字段整行删掉 —— 这类表直接跳过行数同步。
        if getattr(tg, "header_cols", 0):
            continue
        src_ti = _resolve_source_table_index(ti, tpl_by_idx, source_grids)
        if not src_ti or src_ti not in src_by_idx:
            # 无对应源表：删掉模板数据区全空多余行
            _trim_table_data_rows(
                doc,
                proc,
                table_index=ti,
                data_row_count=10**6,
                header_rows=tg.header_rows or 1,
                also_drop_trailing_empty=True,
            )
            continue
        sg = src_by_idx[src_ti]
        # 源表有内容的数据行数（跳过全空）
        data_n = 0
        for ri, row in enumerate(sg.rows):
            if ri < sg.header_rows:
                continue
            if any((c or "").strip() for c in row):
                data_n += 1
        hr = tg.header_rows or 1
        _ensure_table_data_rows(
            doc, proc, table_index=ti, data_row_count=data_n, header_rows=hr
        )
        _trim_table_data_rows(
            doc,
            proc,
            table_index=ti,
            data_row_count=data_n,
            header_rows=hr,
            also_drop_trailing_empty=True,
        )


def _fill_extra_rows_from_source(
    doc: Any,
    proc: AsposeDocxProcessor,
    *,
    template_grids: List[TableGrid],
    source_grids: List[TableGrid],
) -> int:
    """
    源表数据行多于模板空行时，把多出来的行按列位置补进新增的空行。

    _ensure_table_data_rows 只负责「把行数撑够」，但槽位是在撑行**之前**扫的，
    新增的那一行没有对应 slot，映射阶段自然不会写它 —— 结果就是「行留出来了，
    却是空的」。这里做一遍兜底填充：模板第 k 个数据行 ← 源第 k 条数据行。
    """
    aw = proc._aw
    if not source_grids:
        return 0
    tables = _iter_document_tables(doc, aw)
    src_by_idx = {g.table_index: g for g in source_grids}
    tpl_by_idx = {g.table_index: g for g in template_grids}
    written = 0
    for ti, tg in tpl_by_idx.items():
        # 只处理有表头的横排数据表；竖排标签-值表不适用逐行复制
        if getattr(tg, "header_cols", 0) or not tg.header_rows:
            continue
        src_ti = _resolve_source_table_index(ti, tpl_by_idx, source_grids)
        if not src_ti or src_ti not in src_by_idx:
            continue
        if ti <= 0 or ti > len(tables):
            continue
        sg = src_by_idx[src_ti]
        table = tables[ti - 1]
        hr = tg.header_rows or 1
        src_rows = [
            r for r in sg.rows[sg.header_rows:] if any((c or "").strip() for c in r)
        ]
        for k, srow in enumerate(src_rows):
            ri = hr + k
            if ri >= table.rows.count:
                break
            row = table.rows[ri]
            row = row.as_row() if hasattr(row, "as_row") else row
            # 该行已有内容就不覆盖（可能是已映射好的）
            try:
                if any(
                    (c.to_string(aw.SaveFormat.TEXT) or "").strip() for c in row.cells
                ):
                    continue
            except Exception:
                continue
            for ci in range(min(row.cells.count, len(srow))):
                val = (srow[ci] or "").strip()
                if not val:
                    continue
                try:
                    _set_table_cell_text(proc, table, ri, ci, val)
                    written += 1
                except Exception as e:
                    logger.debug("补填行失败 t%s r%s c%s: %s", ti, ri, ci, e)
    return written


def _dedupe_table_rows(
    doc: Any, proc: AsposeDocxProcessor, *, table_index: int, header_rows: int = 1
) -> None:
    """删除与上一行完全相同的表格数据行（清空重复内容；真删行交给 _trim）。"""
    aw = proc._aw
    tables = _iter_document_tables(doc, aw)
    if table_index <= 0 or table_index > len(tables):
        return
    table = tables[table_index - 1]
    grid = _table_to_grid(table)
    prev: Optional[Tuple[str, ...]] = None
    for ri in range(header_rows, len(grid)):
        row = tuple((c or "").strip() for c in grid[ri])
        if not any(row):
            continue
        if row == prev:
            for ci in range(len(row)):
                _set_table_cell_text(proc, table, ri, ci, "")
        else:
            prev = row


def _apply_table_cell_mappings(
    doc: Any, proc: AsposeDocxProcessor, mappings: List[Dict[str, Any]], *, min_confidence: float
) -> int:
    aw = proc._aw
    tables = _iter_document_tables(doc, aw)
    table_by_idx = {i + 1: t for i, t in enumerate(tables)}
    filled = 0
    for m in mappings:
        if float(m.get("confidence") or 0) < min_confidence:
            continue
        value = (m.get("value") or "").strip()
        if not value:
            continue
        slot_id = m.get("slot_id") or ""
        if not slot_id.startswith("table_cell:"):
            continue
        ti = int(m.get("table_index") or 0)
        row = int(m.get("row") if m.get("row") is not None else -1)
        col = int(m.get("col") if m.get("col") is not None else -1)
        if ti <= 0 or row < 0 or col < 0:
            mm = _TABLE_CELL_SLOT_RE.match(slot_id)
            if mm:
                ti, row, col = int(mm.group(1)), int(mm.group(2)) - 1, int(mm.group(3)) - 1
        if ti not in table_by_idx:
            continue
        table = table_by_idx[ti]
        label = (m.get("label") or "").strip()
        cell_before = ""
        try:
            grid = _table_to_grid(table)
            if row < len(grid) and col < len(grid[row]):
                cell_before = grid[row][col]
        except Exception:
            pass
        write_text = value
        if cell_before and label:
            merged = cell_before
            replaced = False
            for pat in (
                str(m.get("raw") or ""),
                "{{" + label + "}}",
                "${" + label + "}",
                "【" + label + "】",
                "<<" + label + ">>",
            ):
                if pat and pat in merged:
                    merged = merged.replace(pat, value)
                    replaced = True
            if replaced:
                write_text = merged
            elif not cell_before.strip() or _CELL_EMPTY_RE.match(cell_before.strip()):
                write_text = value
        _set_table_cell_text(proc, table, row, col, write_text)
        filled += 1
    return filled


def parse_source_model(docx_bytes: bytes) -> Tuple[Dict[str, Any], List[SourceSection], Dict[str, str]]:
    """从源文档抽取段落树、表格与单元格级索引。"""
    ensure_aspose_installed()
    proc = AsposeDocxProcessor()
    doc = proc.load_document_bytes(docx_bytes)
    structured, n_blocks = proc.extract_structured_text(doc)
    sections = _sections_from_structured(structured)
    tables_md = _extract_tables_from_structured(structured)
    source_grids = extract_table_grids_from_docx(docx_bytes)
    cell_inventory = build_source_cell_inventory(source_grids)
    meta = {
        "block_count": n_blocks,
        "section_count": len(sections),
        "table_count": len(tables_md),
        "table_cell_keys": len(cell_inventory),
        "preview_chars": min(8000, len(structured)),
    }
    inventory: Dict[str, str] = dict(cell_inventory)
    for sec in sections:
        inventory[sec.key] = sec.body
        if sec.title:
            inventory[_norm_key(sec.title)] = sec.body
    for i, tbl in enumerate(tables_md):
        inventory[f"table_{i + 1}"] = tbl
    for g in source_grids:
        for ri, row in enumerate(g.rows):
            for ci, cell in enumerate(row):
                if cell.strip():
                    sections.append(
                        SourceSection(
                            key=f"t{g.table_index}_r{ri + 1}_c{ci + 1}",
                            title=f"表{g.table_index}·{ri + 1}行·{ci + 1}列",
                            body=cell,
                            style="TableCell",
                        )
                    )
    summary = {
        **meta,
        "sections": [
            {"key": s.key, "title": s.title, "level": s.level, "chars": len(s.body)}
            for s in sections[:120]
        ],
        "inventory_keys": list(inventory.keys())[:80],
    }
    return summary, sections, cell_inventory


def scan_template_slots(template_docx: bytes) -> List[TemplateSlot]:
    """扫描模板中的填充点：占位符、书签、合并域、SDT。"""
    ensure_aspose_installed()
    import aspose.words as aw  # type: ignore

    proc = AsposeDocxProcessor()
    doc = proc.load_document_bytes(template_docx)
    slots: List[TemplateSlot] = []
    seen: set[str] = set()

    def add(kind: str, label: str, raw: str = "", hint: str = "") -> None:
        label = (label or "").strip()
        if not label or len(label) > 200:
            return
        sid = f"{kind}:{_norm_key(label)}"
        if sid in seen:
            return
        seen.add(sid)
        slots.append(
            TemplateSlot(
                slot_id=sid,
                label=label,
                kind=kind,
                raw=raw or label,
                location_hint=hint,
            )
        )

    # 书签
    try:
        for bm in doc.range.bookmarks:
            name = (bm.name or "").strip()
            if name and not name.startswith("_"):
                add("bookmark", name, name, "bookmark")
    except Exception as e:
        logger.debug("scan bookmarks: %s", e)

    # 域：MERGEFIELD
    try:
        aw = proc._aw
        for field in doc.range.fields:
            if field.type != aw.fields.FieldType.FIELD_MERGE_FIELD:
                continue
            code = (field.get_field_code() or "").strip()
            m = _MERGE_FIELD_RE.search(code)
            if m:
                add("merge_field", m.group(1), code, "field")
    except Exception as e:
        logger.debug("scan merge fields: %s", e)

    # SDT 内容控件
    try:
        aw = proc._aw
        tags = doc.get_child_nodes(aw.NodeType.STRUCTURED_DOCUMENT_TAG, True)
        for node in tags:
            try:
                sdt = node.as_structured_document_tag()
                tag = (sdt.tag or sdt.title or "").strip()
                if tag:
                    add("sdt", tag, tag, "sdt")
            except Exception:
                continue
    except Exception as e:
        logger.debug("scan sdt: %s", e)

    # "\r" 是 Aspose 的段落分隔符，必须换成 "\n" 而不是删掉：
    # 删掉会把所有段落粘连成一行，导致跨段落的正则误匹配——
    # 实测「课程名称：数据结构与算法」+「姓名：____」被拼成一个假槽位
    # '数据结构与算法姓名：________'。
    full_text = doc.get_text().replace("\r", "\n")
    for pkind, pat in _PLACEHOLDER_RES:
        for m in pat.finditer(full_text):
            add("placeholder", m.group(1).strip(), m.group(0), pkind)

    structured, _ = proc.extract_structured_text(doc)
    para_texts: List[str] = []
    for m in re.finditer(r"\[PARA[^\]]*\]\n(.*?)\n\[/PARA\]", structured or "", re.S):
        t = m.group(1).strip()
        if t:
            para_texts.append(t)
    # 表格也被抽成 markdown（``| a | b |``）——句内空白（「实验日期：____ 年 ____ 月 ____ 日」）
    # 常落在表格行里，必须一并扫，否则这类槽位永远得不到槽位、也就填不上。
    table_rows: List[str] = []
    for tm in re.finditer(r"\[TABLE[^\]]*\]\n(.*?)\n\[/TABLE\]", structured or "", re.S):
        body = tm.group(1)
        # 形式一：`[CELL] ... [/CELL]`（本项目的抽取器）
        for cm in re.finditer(r"\[CELL[^\]]*\]\n(.*?)\n\[/CELL\]", body, re.S):
            cell = cm.group(1).strip()
            if cell and re.search(r"_{2,}|…{2,}", cell):
                table_rows.append(cell)
        # 形式二：markdown 表格行（`| a | b |`）——只取含空白的单元格
        if not re.search(r"\[CELL", body):
            for row in body.splitlines():
                if "|" not in row:
                    continue
                for c in (x.strip() for x in row.strip().strip("|").split("|")):
                    if c and not re.fullmatch(r"-{2,}", c) and re.search(r"_{2,}|…{2,}", c):
                        table_rows.append(c)
    if not para_texts:
        para_texts = [full_text]
    # ---- 补充：Aspose 的 get_text() 会**丢掉**纯下划线内容 ----
    # 实测「以下占位符应被正确识别：____。」「补充内容 A：____」这类段落，
    # python-docx 能读到 `____`，但 Aspose 抽成空串 → 被标成「(空白待填)」
    # → 扫描器永远看不见这个空白，槽位直接漏掉。这里用 python-docx 再扫一遍，
    # 把含下划线、而 Aspose 段落文本里读不到的句子补进 inline_texts。
    try:
        from docx import Document as _PyDocx  # noqa: PLC0415
        import io as _io  # noqa: PLC0415

        _seen = set(para_texts)
        _py = _PyDocx(_io.BytesIO(template_docx))
        for _p in _py.paragraphs:
            _t = (_p.text or "").strip()
            if not _t or _t in _seen:
                continue
            if re.search(r"_{2,}|…{2,}", _t):
                para_texts.append(_t)
                _seen.add(_t)
        for _tb in _py.tables:
            for _r in _tb.rows:
                for _c in _r.cells:
                    _t = (_c.text or "").strip()
                    if not _t or _t in _seen:
                        continue
                    if re.search(r"_{2,}|…{2,}", _t):
                        table_rows.append(_t)
                        _seen.add(_t)
    except Exception as e:  # pragma: no cover - 防御
        logger.debug("supplement blank paragraphs via python-docx: %s", e)
    inline_texts = list(para_texts) + table_rows

    # 常见「待填写」提示行（段落级；表格单元格由 table_cell 扫描）
    for line in para_texts:
        s = line.strip()
        if not s or len(s) > 200:
            continue
        # 「(空白待填)」是抽取器给空段落打的占位标记，不是模板自带的填充点：
        # 它没有任何语义，无法映射到源内容，只会拉低槽位精确率。
        if s in _BLANK_BLOCK_MARKERS:
            continue
        # **整行就是空白**（如「____」「……」「姓名：____」）才算本段落的填充点。
        # 若下划线**夹在句子里**（「不少于____个」「压缩至____个工作日」），
        # 那是「句内填空」，不能把整句当槽位标签 —— 否则模型要重写整句、
        # 且无法与源内容对齐，实测会直接返回空值（见下方 inline_blank 分支）。
        has_inline_blank = bool(re.search(r"_{2,}|…{2,}|××+", s)) and bool(
            re.search(r"[\u4e00-\u9fff]", re.sub(r"[_…×]+", "", s))
        )
        if _PLACEHOLDER_HINT_RE.match(s) or (
            re.search(r"(请填写|待填|此处填写|___+|××+)", s) and not has_inline_blank
        ):
            add("placeholder", s[:80], s, "hint_para")

    # 句内填空（inline blank）：把每个 ``____`` 单独提成槽位，
    # 标签取空白**前面最近的短语**（问的是「填什么」），而不是整句。
    # 这样源文档里的「500」「300」这类数字才映射得进来。
    for line in inline_texts:
        s = line.strip()
        if not s or len(s) > 200:
            continue
        blanks = list(re.finditer(r"_{2,}|…{2,}", s))
        # 「____ 年 ____ 月 ____ 日」这类**同一段里成组出现的日期/时间空白**：
        # 它们其实是一个值（日期）拆成几格写。整组只提**一个**槽位（用第一个空白前的
        # 短语做 label），写回时再由 `_apply_inline_blank` 一次性把整组补成标准日期，
        # 避免三个槽位各填一遍、拼出「2026 年 09 月 18 日 年 王老师 月 ____ 日」。
        group = re.match(
            r"^(?P<head>[^_…]{1,20}?)\s*(?:_{2,}|…{2,})\s*年\s*(?:_{2,}|…{2,})\s*月\s*(?:_{2,}|…{2,})\s*日",
            s,
        )
        if group:
            label = (group.group("head") or "").strip()[-30:]
            if label:
                add("inline_blank", label, s, f"inline|{s[:32]}")
            # 日期组后面同一段里可能还有别的空白（「… 日          指导教师：____」）——
            # 继续把剩余空白也扫成槽位，不要因为日期组就丢掉整段。
            rest = s[group.end() :]
            for m in re.finditer(r"_{2,}|…{2,}", rest):
                head = rest[: m.start()]
                head = re.sub(r"^[\s　]*[（(]?[一二三四五六七八九十\d]+[）).、．]?\s*", "", head)
                head = re.split(r"[，,。.；;：:、]", head.rstrip("　 ，,。.；;：:、"))[-1].strip()
                sub = head[-30:].strip()
                if sub:
                    add(
                        "inline_blank",
                        sub,
                        s,
                        f"inline|{rest[max(0, m.start() - 12) : m.end() + 12].strip()}",
                    )
            continue
        for bi, m in enumerate(blanks):
            head = s[: m.start()]
            # 往前截取一段有意义的上下文（去掉序号与标点尾巴）
            head = re.sub(r"^[\s　]*[（(]?[一二三四五六七八九十\d]+[）).、．]?\s*", "", head)
            head = head.rstrip("　 ，,。.；;：:、")
            # 取最后一个分句（更像「字段名」）
            tail = re.split(r"[，,。.；;：:、]", head)[-1].strip()
            label = (tail or head)[-30:].strip()
            if not label:
                continue
            # 同一句里多个空白（「____ 年 ____ 月 ____ 日」）→ 给 label 带上**紧后的单位**，
            # 既避免三个槽位同槽位 ID 被去重，也让模型知道每个空要填什么。
            nxt_txt = s[m.end() : m.end() + 4]
            unit = (re.match(r"\s*(年|月|日|时|分|个|万元|元|P|个工作日|天)", nxt_txt) or [None, ""])[1]
            if len(blanks) > 1 and unit:
                label = f"{label}（{unit}）"
            ctx = s[max(0, m.start() - 16) : m.end() + 16].strip()
            add("inline_blank", label, s, f"inline|{ctx}")
    # Aspose get_text() 常把多段合并为一行，再按关键词补扫下划线填空
    for kw in ("硬件", "软件", "数据", "依赖", "案例"):
        for m in re.finditer(
            re.escape(kw) + r"[^：:\n\x07]{0,12}[:：]\s*_{2,}",
            full_text,
        ):
            add("placeholder", m.group(0)[:80], m.group(0), "hint_inline")
    for m in re.finditer(r"（[^）]{1,40}）", full_text):
        hint = m.group(0)
        if any(k in hint for k in ("简述", "简要", "粘贴", "填写")):
            add("placeholder", hint[:80], hint, "hint_paren")

    table_slots = scan_template_table_cell_slots(template_docx)
    table_labels = {_norm_key(s.label) for s in table_slots}
    slots = [
        s
        for s in slots
        if _norm_key(s.label) not in table_labels or s.kind != "placeholder"
    ]
    slots.extend(table_slots)
    return slots


def _section_by_topic(sections: List[SourceSection]) -> Dict[str, SourceSection]:
    by_topic: Dict[str, SourceSection] = {}
    for sec in sections:
        topic = _section_topic(sec.title or sec.key)
        if topic and topic not in by_topic:
            by_topic[topic] = sec
    return by_topic


def _is_numbered_section_header(title: str) -> bool:
    t = (title or "").strip()
    if re.match(r"^\d{1,2}\s{2,}\S", t):
        return True
    if re.match(r"^0\d\s", t):
        return True
    if _CN_SECTION_RE.match(t) and any(
        k in t for k in ("实验", "章节", "部分", "总结", "目的", "环境", "结果", "步骤", "问题")
    ):
        return True
    return False


def _body_for_section(sec: SourceSection, sections: List[SourceSection]) -> str:
    body = (sec.body or "").strip()
    if body:
        return body
    title = (sec.title or "").strip()
    if title and not _PLACEHOLDER_HINT_RE.match(title):
        if re.match(r"^\d+\.\s+\S", title) and len(title) < 80:
            return title
        if _is_numbered_section_header(title):
            return ""
        if _section_topic(title) in (
            _section_topic("实验目的"),
            _section_topic("实验环境"),
            _section_topic("实验内容与步骤"),
            _section_topic("实验结果与分析"),
            _section_topic("实验总结与思考"),
            _section_topic("遇到的问题及解决方法"),
        ):
            return ""
        return title
    return ""


def _collect_purpose_body(sections: List[SourceSection]) -> str:
    """源文档「实验目的」下常为空，要点在后续列表项中。"""
    lines: List[str] = []
    in_block = False
    for sec in sections:
        if sec.key.startswith("t") and "_r" in sec.key:
            continue
        st = _section_topic(sec.title or "")
        if st == _section_topic("实验目的"):
            in_block = True
            if sec.body.strip():
                lines.append(sec.body.strip())
            continue
        if not in_block:
            continue
        if _topics_equivalent(st, _section_topic("实验内容")) or st in (
            _section_topic("实验环境"),
            _section_topic("实验内容与步骤"),
        ):
            break
        line = _body_for_section(sec, sections)
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def _collect_reflective_sections(sections: List[SourceSection]) -> List[SourceSection]:
    out: List[SourceSection] = []
    in_block = False
    for sec in sections:
        if sec.key.startswith("t") and "_r" in sec.key:
            continue
        if _is_table_like_section(sec):
            if in_block:
                break
            continue
        st = _section_topic(sec.title or "")
        if st == _section_topic("实验总结与思考"):
            in_block = True
            continue
        if not in_block:
            continue
        if st in (_section_topic("遇到的问题及解决方法"),):
            break
        if (sec.title or "").strip() and _CN_SECTION_RE.match(sec.title or ""):
            if any(k in st for k in ("问题", "解决")):
                break
            continue
        if sec.body.strip():
            out.append(sec)
    return out


def _reflective_qa_text(sections: List[SourceSection]) -> str:
    parts: List[str] = []
    for sec in _collect_reflective_sections(sections):
        if _is_table_like_section(sec):
            continue
        t = (sec.title or "").strip()
        b = sec.body.strip()
        if t and b:
            parts.append(f"{t}\n{b}")
    return "\n\n".join(parts).strip()


def _collect_retrieval_example_body(sections: List[SourceSection]) -> str:
    parts: List[str] = []
    in_block = False
    for sec in sections:
        st = _section_topic(sec.title or "")
        if st == _section_topic("1检索效果展示") or "检索效果" in (sec.title or ""):
            in_block = True
        if not in_block:
            continue
        if st == _section_topic("2结果分析") or st == _section_topic("结果分析"):
            break
        if sec.body.strip() and sec.style != "Table":
            parts.append(sec.body.strip())
    tbls = _tables_near_section(
        sections,
        ["检索效果", "实验结果"],
        until_hints=["结果分析", "性能评估", "3.2"],
        max_tables=4,
    )
    if not tbls:
        tbls = _tables_after_section_topic(sections, "检索效果") or _tables_after_section_topic(
            sections, "检索"
        )
    parts.extend(tbls)
    return "\n\n".join(parts).strip()


def _collect_result_analysis_body(sections: List[SourceSection]) -> str:
    parts: List[str] = []
    for sec in sections:
        st = _section_topic(sec.title or "")
        if st in (
            _section_topic("2结果分析"),
            _section_topic("结果分析"),
            _section_topic("实验结果"),
        ):
            line = _body_for_section(sec, sections)
            if line:
                parts.append(line)
    return "\n\n".join(parts).strip()


def _metric_value_from_inventory(label: str, inv: Dict[str, str]) -> str:
    raw = (label or "").strip()
    m = re.search(r"(P@?\d+|R@?\d+|AP|mAP)", raw, re.I)
    if not m:
        return ""
    nk = _norm_key(m.group(1).upper())
    if f"kv|{nk}" in inv:
        return inv[f"kv|{nk}"]
    for key, val in inv.items():
        if key.endswith(f"|{nk}") and val:
            return val
    return ""


def _lcs(a: str, b: str) -> str:
    """最长公共子串（只用于少量短词，暴力即可）。"""
    a, b = a or "", b or ""
    if not a or not b:
        return ""
    best = ""
    for i in range(len(a)):
        for j in range(i + 1, len(a) + 1):
            if j - i <= len(best):
                continue
            if a[i:j] in b:
                best = a[i:j]
    return best


def _blank_units(raw: str, label: str = "") -> List[str]:
    """列出 raw 里每个空白位**紧后**的量词/单位。

    同一行常有多个空白（「提供不少于____P…联系人：____，联系电话：____」），
    每个空白后的量词不同，必须逐位判断，不能拿整行的第一个量词去套所有槽位
    （否则「联系人」槽位也会按「____P」的规则要求数字）。
    """
    raw = raw or ""
    out: List[str] = []
    for m in re.finditer(r"_{2,}|…{2,}|××+", raw):
        nxt = re.sub(r"^\s+", "", raw[m.end() : m.end() + 6])
        pm = re.match(r"(P|个工作日|个|万元|元|家|%|天|小时|月|年|分钟)", nxt)
        out.append(pm.group(1) if pm else "")
    return out


def _unit_fit(value: str, raw: str, label: str = "") -> tuple[bool, int]:
    """判断候选值能否被模板原句里**该空白位**的量词/单位解释。

    返回 ``(是否接受, 加分)``。

    * 空白位后有量词（``____P``、``____个工作日``、``____万元``）时，值类型必须相容：
        - 要求数字 → 值必须是**单一数值**（可带千分位/小数或自带单位）；
          电话这种多段数字串（``0000-00000000``）一律拒绝。
        - 要求人名（``联系人：____``）→ 无西文量词，不受约束。
    * 空白位后无量词 → 不在此处约束，交给 ``_value_shape_ok`` 做值形态检查。
    """
    value = (value or "").strip()
    if not value:
        return True, 0
    units = _blank_units(raw, label)
    # 找到 label 之后**第一个**空白位——扫描器就是把 label 定义为「该空白前的片段」，
    # 所以用 label 在 raw 中的出现位置来锁定它对应的那个量词。
    unit = ""
    if label and raw:
        lab = label.strip()
        pos = raw.find(lab)
        if pos < 0 and lab:
            pos = raw.find(lab.splitlines()[-1].strip())
        if pos >= 0:
            after = raw[pos + len(lab) :]
            mm = re.search(r"_{2,}|…{2,}|××+", after)
            if mm is not None:
                blank_pos = pos + len(lab) + mm.start()
                ord_ = sum(
                    1 for m in re.finditer(r"_{2,}|…{2,}|××+", raw) if m.start() < blank_pos
                )
                unit = units[ord_] if 0 <= ord_ < len(units) else ""
    if not unit and units:
        unit = units[0]
    if not unit:
        # 空白位后没有量词。若 label 形如「联系人：」「电话：」「姓名：」，
        # 说明这是**人名/账号类**槽位，数字型候选（500、0000-00000000）不接受；
        # 否则数字数量类字段（算力资源不少于 → 500）会靠词重叠蹭进这些槽位。
        if re.search(r"(联系人|电话|手机|姓名|签字|签发|负责人|经办人)\s*[：:]?\s*$", label or ""):
            if re.fullmatch(r"[\d\s\-+()]+", value):
                return False, 0
        return True, 0
    # 值自带单位（500P / 6个月 / 480000元）→ 直接通过
    if re.search(r"(P|万元|元|个工作日|个|家|%|天|小时|月|年|分钟)\s*$", value):
        return True, 1
    # 单一数值：123 / 1200 / 480,000 / 3.5（不允许 0000-00000000 这种多段串）
    single_number = bool(re.fullmatch(r"\d+(?:,\d{3})*(?:\.\d+)?", value))
    if unit in ("个工作日", "天", "小时", "月", "年", "分钟"):
        return single_number, 2
    if unit == "P":
        return single_number, 3
    # ____个 / ____万元 / ____家
    if not single_number:
        return False, 0
    return True, 2


def _value_shape_ok(value: str, label: str, raw: str) -> bool:
    """句子没写量词位时的**值形态**约束。

    防止「联系人/联系电话____」这类槽位被填成会议日期串
    （``2026 年 10 月 8 日上午 9:00`` 与句子的词重叠度很高，光靠打分分不开）。
    """
    v = (value or "").strip()
    if not v:
        return True
    date_like = bool(re.search(r"\d\s*年\s*\d{1,2}\s*月|\d{1,2}\s*[:：]\s*\d{2}|^\d{4}-\d{2}-\d{2}", v))
    if not date_like:
        return True
    # 只看 label（槽位自身的语义），不看整行 raw——
    # 一行里可能同时有「会议时间」和「主持人」，用 raw 会互相污染。
    ctx = label or ""
    if re.search(r"(联系人|电话|手机|姓名|签字|签发|主持人|主讲人|负责人|经办人|主题|地点|名称|机关|单位|部门)", ctx):
        return False
    return True


def _inline_blank_value(
    label: str,
    sections: List[SourceSection],
    inv: Optional[Dict[str, str]],
    raw: str = "",
) -> str:
    """句内填空的规则兜底：从源文里找与 label / raw 语义对应的**短值**。

    只返回数字/单位/日期/姓名/电话这类短内容，绝不返回整段正文。
    匹配优先级：源字段名与「句子上下文」的**实词重叠** → 末段字段名 → 数字兜底。
    """
    label = (label or "").strip()
    raw = (raw or "").strip()
    if not label and not raw:
        return ""
    # 句子上下文：用于与源字段名对齐的实词。
    # **只取 label 自身**——扫描器保证 label 是「空白前那一段」，已经包含足够语义
    # （「2026 年底前建成不少于」「市财政局负责落实专项资金」）。
    # 若把整行句子也算进来，同一行的相邻槽位会互相看见对方的字段词而串号
    # （「提供不少于____P…联系人：____」→ 联系人也会命中「算力资源不少于 → 500」）。
    probe_words = set(re.findall(r"[\u4e00-\u9fff]{2,}", re.sub(r"_{2,}|…{2,}", " ", label or "")))

    def _pick_from_kv(pool: List[tuple[str, str]]) -> str:
        """在「字段名, 值」池里挑与 probe 重叠最多、且单位可解释的短值。"""
        best_v, best_score = "", 0
        for k, v in pool:
            k = (k or "").strip()
            v = (v or "").strip()
            if not k or not v or len(v) > 24:
                continue
            kwords = set(re.findall(r"[\u4e00-\u9fff]{2,}", k))
            hit = False
            score = 0
            for kw in kwords:
                for pw in probe_words:
                    if kw and (kw in pw or pw in kw):
                        hit = True
                        score += 2
                        break
                else:
                    for part in re.split(r"[与和及]", kw):
                        if len(part) >= 2 and any(part in pw for pw in probe_words):
                            hit = True
                            score += 1
                            break
            # 字段名核心词：去掉「数量/额度/金额」这类通用后缀后的**成片词**。
            # 它必须能对上句子的实词，否则判为「只是靠通用后缀蹭上的，不算命中」
            # —— 既让「建成示范场景数量」对上句中的「个示范场景」，
            # 又避免「数量/额度」把两个不同字段都命中（12 填进「专项资金____万元」）。
            core = re.sub(r"(数量|额度|金额|时限|期限|比例|费用|经费|人数|电话|标准)$", "", k).strip()
            core_len = 0
            if core and len(core) >= 2:
                for pw in probe_words:
                    if core in pw or pw in core:
                        core_len = max(core_len, len(core))
                    else:
                        core_len = max(core_len, len(_lcs(core, pw)))
            core_ok = core_len >= 2
            # 「多值字段」（合同总额里带大写金额、电话带区号）排除在规则兜底之外：
            # 这类值必须由模型按语义切分，规则只要一取就会整串塞进空白。
            if re.search(r"[（(]\s*大写", v):
                continue
            if not (hit or core_ok):
                continue
            # 核心词越长说明字段越具体（「算力资源」比「费用」更贴合句子），加权领先
            score += 2 + min(core_len, 6) if core_ok else 0
            # 值单位必须能被句子里的量词/单位解释：
            #   「提供不少于____P」→ 只接受「500P」，不接受「王示例」/「0000-00000000」；
            #   「受理时限压缩至____个工作日」→ 只接受带「工作日/天/小时」等时间单位的数字。
            unit_ok, multiplier = _unit_fit(v, raw, label)
            if not unit_ok:
                continue
            if not _value_shape_ok(v, label, raw):
                continue
            score += multiplier
            if score > best_score:
                best_score, best_v = score, v
        return best_v if best_score > 0 else ""

    def _line_values(field: str) -> List[str]:
        """取「字段：值」里与 probe 相关的**短值**（同字段多值时按空白顺序一一对应）。"""
        out: List[str] = []
        for k, v in pool:
            k, v = (k or "").strip(), (v or "").strip()
            if not k or not v:
                continue
            if not any(k in pw or pw in k for pw in probe_words):
                continue
            for val in re.split(r"[、,，;；/]", v):
                val = val.strip()
                if val and len(val) <= 24:
                    out.append(val)
        return out

    # 1) 源文档「字段：值」池（sections 已被 _is_kv_para 切成逐字段）
    pool: List[tuple[str, str]] = []
    for sec in sections or []:
        body = (sec.body or "").strip()
        if "\n" in body:
            continue
        m = re.match(r"^([^：:\n]{1,20})[：:]\s*(\S.{0,60})$", body)
        if m:
            pool.append((m.group(1).strip(), m.group(2).strip()))
        elif sec.title and body and len(body) <= 24:
            pool.append((sec.title.strip(), body))
    if inv:
        pool.extend((str(k), str(v)) for k, v in inv.items())

    hit = _pick_from_kv(pool)
    if hit:
        return hit

    # 2) label 末段就是字段名（「共计约」「项目总投资」→ 源字段名）
    tail = re.split(r"[，,。.；;、]", label)[-1].strip("　 ：:；")
    if tail:
        exact: List[str] = []
        loose: List[tuple[str, str]] = []
        tail_core = re.sub(r"(数量|额度|金额|时限|期限|比例|费用|经费|人数|电话|标准)$", "", tail)
        for k, v in pool:
            k2 = (k or "").strip()
            if k2 == tail or (len(tail) >= 2 and tail.endswith(k2)):
                exact.append(v)
                continue
            k_core = re.sub(r"(数量|额度|金额|时限|期限|比例|费用|经费|人数|电话|标准)$", "", k2)
            if len(tail_core) >= 3 and len(k_core) >= 3 and tail_core.endswith(k_core):
                loose.append((k2, v))
        cands_order = [v for v in exact]
        cands_order += [v for _k, v in sorted(loose, key=lambda kv: -len(kv[0]))]
        for v in cands_order:
            if _unit_fit(v, raw, label)[0] and not re.search(r"[（(]\s*大写", v):
                return v
    # 不能再做「松散的词重叠 → 抓同行数字」兜底：
    # probe_words 来自模板句子，会命中完全无关的字段
    # （「提供不少于____P」曾因此填成「王示例」）。宁可留空。
    return ""


def _metric_placeholder_value(label: str, inv: Dict[str, str]) -> str:
    val = _metric_value_from_inventory(label, inv)
    if not val:
        return ""
    raw = (label or "").strip()
    if re.search(r"_{2,}", raw):
        return re.sub(r"_{2,}", val, raw)
    if "=" in raw:
        return re.sub(r"(=\s*)(?:_{2,}|____|\s*)$", rf"\g<1>{val}", raw)
    return val


_STEP_END_MARKERS = frozenset(
    {
        _section_topic("实验结果"),
        _section_topic("实验总结"),
        _section_topic("遇到的问题"),
        _section_topic("实验环境"),
        _section_topic("实验目的"),
        _section_topic("性能评估"),
        _section_topic("1检索效果展示"),
        _section_topic("2结果分析"),
    }
)


def _collect_steps_body(sections: List[SourceSection], topic: str) -> str:
    """源文档中「实验内容与步骤」常为空节，步骤标题在后续小节。"""
    want = _section_topic(topic)
    start_topics = {_section_topic("实验内容与步骤"), _section_topic("实验内容")}
    if want:
        start_topics.add(want)
    lines: List[str] = []
    in_block = False
    for sec in sections:
        if sec.key.startswith("t") and "_r" in sec.key:
            continue
        st = _section_topic(sec.title or "")
        if st in start_topics or _topics_equivalent(st, want):
            in_block = True
            line = _body_for_section(sec, sections)
            if line:
                lines.append(line)
            continue
        if not in_block:
            continue
        if st and (st in _STEP_END_MARKERS or any(k in st for k in ("实验结果", "检索效果", "结果分析"))):
            break
        line = _body_for_section(sec, sections)
        if line:
            lines.append(line)
    return "\n".join(lines).strip()


def _extract_subsection(body: str, *markers: str) -> str:
    text = (body or "").strip()
    if not text or not markers:
        return text
    for marker in markers:
        mk = marker.strip()
        if not mk or mk not in text:
            continue
        idx = text.find(mk)
        chunk = text[idx + len(mk) :].lstrip("：:\n ")
        if not chunk:
            continue
        end = len(chunk)
        for other in markers:
            om = other.strip()
            if om == mk:
                continue
            pos = chunk.find(om)
            if pos > 0:
                end = min(end, pos)
        return chunk[:end].strip()
    return ""


def _value_for_bookmark_slot(
    slot: TemplateSlot,
    sections: List[SourceSection],
    sec_by_topic: Dict[str, SourceSection],
) -> Tuple[str, str, float, str]:
    topic = _section_topic(slot.label)
    if not topic:
        return "", "", 0.0, ""

    if topic in ("测试结果表格",):
        return "", "", 0.0, ""

    if topic in ("错误案例分析",):
        sec = _resolve_sec_for_topic(_section_topic("实验结果与分析"), sec_by_topic)
        if sec:
            val = _extract_subsection(sec.body, "▸ 错误案例分析", "错误案例分析", "▸ 典型成功案例")
            if val:
                return val, sec.key, 0.9, "rule_bookmark_subsection"
        return "", "", 0.0, ""

    if topic in ("典型成功案例截图", "典型成功案例"):
        sec = _resolve_sec_for_topic(_section_topic("实验结果与分析"), sec_by_topic)
        if sec:
            val = _extract_subsection(sec.body, "▸ 典型成功案例", "典型成功案例")
            if val:
                return val, sec.key, 0.9, "rule_bookmark_subsection"
        return "", "", 0.0, ""

    if topic == _section_topic("检索示例"):
        val = _collect_retrieval_example_body(sections)
        if val:
            return val, "retrieval_example", 0.9, "rule_bookmark_subsection"
        return "", "", 0.0, ""

    if topic == _section_topic("实验目的"):
        val = _collect_purpose_body(sections)
        sec = _resolve_sec_for_topic(topic, sec_by_topic)
        if not val and sec:
            val = _body_for_section(sec, sections)
        if val:
            return val, sec.key if sec else "purpose", 0.91, "rule_bookmark_purpose"
        return "", "", 0.0, ""

    if topic == _section_topic("实验环境"):
        sec = _resolve_sec_for_topic(topic, sec_by_topic)
        val = _body_for_section(sec, sections) if sec else ""
        if not val.strip():
            val = _infer_environment_content(sections)
        if val:
            return val, sec.key if sec else "env_inferred", 0.85, "rule_bookmark_env"
        return "", "", 0.0, ""

    if topic == _section_topic("实验总结与思考"):
        val = _reflective_qa_text(sections)
        sec = _resolve_sec_for_topic(topic, sec_by_topic)
        if not val and sec and sec.body.strip():
            val = sec.body.strip()
        if val:
            return val, sec.key if sec else "reflective", 0.92, "rule_bookmark_reflective"
        return "", "", 0.0, ""

    sec = _resolve_sec_for_topic(topic, sec_by_topic)
    if sec:
        if topic == _section_topic("实验内容与步骤"):
            val = _collect_steps_body(sections, slot.label)
        elif topic == _section_topic("遇到的问题及解决方法"):
            return "", "", 0.0, ""
        elif topic == _section_topic("实验结果与分析"):
            val = _collect_result_analysis_body(sections)
        else:
            val = _body_for_section(sec, sections)
        if val:
            return val, sec.key, 0.93, "rule_bookmark_topic"

    return "", "", 0.0, ""


def map_slots_with_rules(
    slots: List[TemplateSlot],
    sections: List[SourceSection],
    cell_inventory: Optional[Dict[str, str]] = None,
) -> Tuple[List[SlotMapping], List[TemplateSlot]]:
    """规则引擎：标题/标签精确或包含匹配；表格键值库辅助。"""
    sec_by_key: Dict[str, SourceSection] = {s.key: s for s in sections}
    sec_by_topic = _section_by_topic(sections)
    inv = cell_inventory or {}
    norm_sections: List[Tuple[str, SourceSection]] = [
        (_section_topic(s.title or s.key), s) for s in sections
    ]
    mapped: List[SlotMapping] = []
    remaining: List[TemplateSlot] = []

    for slot in slots:
        nk = _norm_key(slot.label)
        topic = _section_topic(slot.label)
        value = ""
        source_key = ""
        confidence = 0.0
        method = ""

        if slot.kind == "bookmark":
            value, source_key, confidence, method = _value_for_bookmark_slot(
                slot, sections, sec_by_topic
            )

        if not value.strip() and nk in sec_by_key:
            value = _body_for_section(sec_by_key[nk], sections)
            source_key = sec_by_key[nk].key
            confidence = 0.92
            method = "rule_exact_key"
        elif not value.strip():
            for ntitle, sec in norm_sections:
                if not ntitle:
                    continue
                if topic and ntitle and (
                    _topics_equivalent(topic, ntitle)
                    or topic == ntitle
                    or topic in ntitle
                    or ntitle in topic
                ):
                    if topic in (_section_topic("实验内容与步骤"),) or ntitle in (
                        _section_topic("实验内容"),
                    ):
                        value = _collect_steps_body(sections, slot.label) or _body_for_section(
                            sec, sections
                        )
                    else:
                        value = _body_for_section(sec, sections)
                    source_key = sec.key
                    confidence = 0.9 if topic == ntitle else 0.84
                    method = "rule_topic_match"
                    break
                if nk == ntitle or (len(nk) >= 2 and nk in ntitle) or (len(ntitle) >= 2 and ntitle in nk):
                    value = _body_for_section(sec, sections)
                    source_key = sec.key
                    confidence = 0.88 if nk == ntitle else 0.78
                    method = "rule_title_match"
                    break

        if not value.strip() and slot.kind == "inline_blank":
            # 句内填空只接受「短值」，禁止用整段正文回填（会把整句撑爆）。
            value = _inline_blank_value(slot.label, sections, cell_inventory, slot.raw)

        if not value.strip() and slot.kind == "placeholder":
            if "简述" in slot.label:
                value = _collect_purpose_body(sections)
                if value:
                    source_key = "purpose"
                    confidence = 0.88
                    method = "rule_placeholder_purpose"
            elif "步骤" in slot.label:
                value = _collect_steps_body(sections, "实验内容与步骤")
                if value:
                    source_key = "steps"
                    confidence = 0.88
                    method = "rule_placeholder_steps"
            elif "截图" in slot.label:
                value = _collect_retrieval_example_body(sections)
                if value:
                    source_key = "retrieval_example"
                    confidence = 0.86
                    method = "rule_placeholder_retrieval"
            elif re.search(r"P@|R@|(?:^|\s)AP\s", slot.label, re.I):
                value = _metric_placeholder_value(slot.label, inv)
                if value:
                    source_key = "metric"
                    confidence = 0.9
                    method = "rule_metric"
            env_sec = _resolve_sec_for_topic(_section_topic("实验环境"), sec_by_topic)
            env_text = (env_sec.body if env_sec else "") or _infer_environment_content(sections)
            if not value.strip() and env_text.strip():
                for kw in ("硬件", "软件", "数据", "依赖库"):
                    if kw in slot.label:
                        for line in env_text.replace("\r", "").split("\n"):
                            ln = line.strip()
                            if kw not in ln:
                                continue
                            if "：" in ln:
                                value = ln.split("：", 1)[-1].strip()
                            else:
                                value = ln.lstrip("●").strip()
                            source_key = env_sec.key if env_sec else "env_inferred"
                            confidence = 0.84 if env_sec else 0.78
                            method = "rule_env_line" if env_sec else "rule_env_inferred"
                            break
                    if value:
                        break

        if not value.strip() and inv:
            if f"kv|{nk}" in inv:
                value = inv[f"kv|{nk}"]
                source_key = f"kv|{nk}"
                confidence = 0.87
                method = "rule_kv_table"
            else:
                for key, val in inv.items():
                    if key.endswith(f"|{nk}") and len(val) < 2000:
                        value = val
                        source_key = key
                        confidence = 0.82
                        method = "rule_cell_key"
                        break

        if value.strip():
            mapped.append(
                SlotMapping(
                    slot_id=slot.slot_id,
                    label=slot.label,
                    value=value.strip(),
                    confidence=confidence,
                    method=method,
                    source_key=source_key,
                    needs_review=confidence < CONFIDENCE_RULE_HIGH,
                )
            )
        else:
            remaining.append(slot)

    return mapped, remaining


def map_slots_with_llm(
    client: Any,
    model: str,
    remaining: List[TemplateSlot],
    sections: List[SourceSection],
    *,
    structured_excerpt: str = "",
    cell_inventory: Optional[Dict[str, str]] = None,
    template_profile: Optional[Dict[str, Any]] = None,
) -> List[SlotMapping]:
    """对未匹配槽位做语义映射。"""
    if not remaining or not client:
        return []

    from vendor.ai_text_cleaner import _extract_chat_completion_text  # noqa: PLC0415

    slot_lines = "\n".join(
        f"- {s.slot_id} | {s.label} ({s.kind})"
        + (f" [{s.context}]" if s.kind == "table_cell" and s.context else "")
        for s in remaining[:60]
    )
    sec_lines = "\n".join(
        f"- {s.key}: {(s.title or s.key)[:40]} → {s.body[:500]}"
        for s in sections[:40]
    )
    excerpt = (structured_excerpt or "")[: int(os.getenv("TEMPLATE_FILL_LLM_CHARS", "60000"))]
    cell_lines = ""
    if cell_inventory:
        sample = list(cell_inventory.items())[:80]
        cell_lines = "\n".join(f"- {k}: {v[:200]}" for k, v in sample)
    tpl_lines = ""
    if template_profile:
        tpl_secs = template_profile.get("sections") or []
        tpl_tables = template_profile.get("tables") or []
        tpl_lines = "【模板结构（阶段1扫描）】\n"
        tpl_lines += "章节标题：\n" + "\n".join(
            f"- {s.get('text','')[:50]} (style={s.get('style','')}, font={s.get('font','')})"
            for s in tpl_secs[:20]
        )
        tpl_lines += "\n表格：\n" + "\n".join(
            f"- 表{t.get('table_index')}: 列头={t.get('col_headers')} 类型={t.get('schema_kind')}"
            for t in tpl_tables[:10]
        )
    sys_msg = """你是 Word 模板填表助手。根据「模板结构」与「源文档内容」，为「待填槽位」选择最合适正文。
只输出 JSON 数组，无其它文字。每项格式：
{"slot_id":"...","value":"填入的正文（可多段，用\\n）","confidence":0.0-1.0,"source_key":"章节key或空"}
规则：
- 标题与正文分开：value 只填正文，不要重复章节标题
- 表格槽位：从源文档表格按列头匹配提取单元格文字
- 源文档有表格而模板要求表格时，按行列填入，勿改列头
- inline_blank（句内填空）槽位：label 是空白**前面**的短语（问的是「填什么」），
  例如「每年遴选不少于」「受理时限压缩至」「共计约」。value 只填**空白处那一个短值**
  （数字/单位/日期/姓名/电话），不要带 label 本身、不要补全整句。
  例：label=「受理时限压缩至」→ value=「5」；label=「共计约」→ value=「1200」。
  若源文档确实没有对应数据，value 留空。
- 无合适内容时 value 为空、confidence 低于 0.3；勿编造事实"""
    user_msg = f"""{tpl_lines}

【待填槽位】
{slot_lines}

【源文档章节】
{sec_lines}

【源文档结构化摘录（节选）】
{excerpt}

【源文档表格单元格索引（节选）】
{cell_lines or "（无）"}

请输出 JSON 数组："""

    try:
        from vendor.openai_compat import analysis_completion_kwargs  # noqa: PLC0415

        # 关键：deepseek / kimi 等推理模型必须显式关思考（extra_body.thinking=disabled），
        # 否则 4096 token 会全烧在 reasoning 上 —— finish_reason=length 且 content 为空，
        # 表现为「槽位识别到了但一处都没写入」。
        llm_kwargs = analysis_completion_kwargs(0.2)
    except Exception:
        llm_kwargs = {"temperature": 0.2}

    try:
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": sys_msg},
                {"role": "user", "content": user_msg},
            ],
            max_tokens=int(os.getenv("TEMPLATE_FILL_LLM_MAX_TOKENS", "8192")),
            **llm_kwargs,
        )
        raw = _extract_chat_completion_text(response)
    except Exception as e:
        logger.warning("template fill LLM failed: %s", e)
        return []

    items = _parse_llm_mappings_json(raw)
    out: List[SlotMapping] = []
    rem_ids = {s.slot_id for s in remaining}
    label_by_id = {s.slot_id: s.label for s in remaining}
    for it in items:
        sid = (it.get("slot_id") or "").strip()
        if sid not in rem_ids:
            continue
        val = (it.get("value") or "").strip()
        conf = float(it.get("confidence") or CONFIDENCE_LLM_DEFAULT)
        out.append(
            SlotMapping(
                slot_id=sid,
                label=label_by_id.get(sid, sid),
                value=val,
                confidence=min(1.0, max(0.0, conf)),
                method="llm",
                source_key=(it.get("source_key") or "").strip(),
                needs_review=conf < CONFIDENCE_MANUAL_THRESHOLD or not val,
            )
        )
    return out


def analyze_template_fill(
    source_docx: bytes,
    template_docx: bytes,
    client: Any = None,
    model: str = "",
    *,
    use_llm: bool = True,
    source_name: str = "source.docx",
    template_name: str = "template.docx",
) -> TemplateFillReport:
    """完整分析：三阶段扫描 + 槽位映射（不写文件）。"""
    source_docx = normalize_upload_to_docx(source_docx, source_name or "source.docx")
    template_docx = normalize_upload_to_docx(
        template_docx, template_name or "template.docx"
    )

    # 阶段 1：扫描模板版式与空位
    slots = scan_template_slots(template_docx)
    template_grids = extract_table_grids_from_docx(template_docx)
    template_profile = _build_document_profile(
        template_docx, doc_role="template", slots=slots
    )

    # 阶段 2：扫描源文档内容与表格
    src_summary, sections, cell_inventory = parse_source_model(source_docx)
    source_grids = extract_table_grids_from_docx(source_docx)
    source_profile = _build_document_profile(
        source_docx, doc_role="source", sections=sections
    )

    proc = AsposeDocxProcessor()
    structured, _ = proc.extract_structured_text(proc.load_document_bytes(source_docx))

    # 阶段 3：按模板格式映射并填位
    table_slots = [s for s in slots if s.kind == "table_cell"]
    other_slots = [s for s in slots if s.kind != "table_cell"]
    table_maps, rem_after_table = map_table_cells_with_rules(
        table_slots, cell_inventory, source_grids, template_grids
    )
    rule_maps, remaining = map_slots_with_rules(other_slots, sections, cell_inventory)
    remaining = rem_after_table + remaining
    remaining = _filter_table_slots_beyond_source(remaining, source_grids, template_grids)
    remaining = [
        s
        for s in remaining
        if not (
            s.kind == "bookmark"
            and _section_topic(s.label) in _table_only_section_topics()
        )
    ]
    llm_maps: List[SlotMapping] = []
    if use_llm and client and remaining:
        llm_maps = map_slots_with_llm(
            client,
            model,
            remaining,
            sections,
            structured_excerpt=structured,
            cell_inventory=cell_inventory,
            template_profile=template_profile,
        )

    mapped_ids = {m.slot_id for m in table_maps + rule_maps + llm_maps}
    all_maps = table_maps + rule_maps + llm_maps

    # 句内填空兜底校正：模型常把「整句/整段」写进 inline_blank，
    # 拼接后会出现「提供不少于王示例P」「联系人：联系人：张三」这类脏结果。
    # 这里统一收紧：① 与 label 重复的片段剥离；② 超长的回退到规则短值；
    # ③ 仍不合格则留空（宁可不填，也不要污染公文语句）。
    slot_by_id = {s.slot_id: s for s in slots}
    for m in all_maps:
        slot = slot_by_id.get(m.slot_id)
        if slot is None or slot.kind != "inline_blank":
            continue
        rule_val = _inline_blank_value(slot.label, sections, cell_inventory, slot.raw)
        val = (m.value or "").strip()
        # 剥掉「字段：」前缀（模型爱把 label 一起带上）
        val = re.sub(r"^[^：:\n]{0,20}[：:]\s*", "", val).strip()
        # 剥掉重复的 label 片段
        lab = (slot.label or "").strip()
        if lab and lab in val:
            val = val.replace(lab, "").strip()
        # 剥掉「字段：字段」的自重复（如「联系人：联系人」）
        m2 = re.match(r"^(.{2,12})[：:]\1$", val)
        if m2:
            val = m2.group(1)
        # 模型给的太长/明显不合规 → 用规则短值；规则也没有就留空
        if len(val) > 24 or "\n" in val:
            val = rule_val
        # 低置信度且**值形态明显不对**（模型把整句/别处内容塞进短空白）→ 以规则为准。
        # 注意：不能只凭 confidence<0.5 就覆盖——实测模型对「提供不少于____P」会给出
        # 低置信度的正确答案「500」，而规则兜底反而取到「0000-00000000」（电话）。
        elif rule_val and (m.confidence or 0) < 0.5 and not _value_shape_ok(val, slot.label, slot.raw):
            val = rule_val
        m.value = val
        if not val:
            m.confidence = 0.0
            m.needs_review = True

    # 印章/附注类「说明性括号」不是可填数据，禁止被源文覆盖
    # （实测「（此处加盖发文机关印章）」被填成「发文机关：示例市人民政府」）
    for m in all_maps:
        slot = slot_by_id.get(m.slot_id)
        if slot is None:
            continue
        lab = (slot.label or "").strip()
        if re.match(r"^[（(]\s*(此处|本件|本通知|附注|加盖|印章|联系人)", lab) or (
            len(lab) <= 24 and re.match(r"^[（(].*[）)]$", lab) and "____" not in lab
            and not any(k in lab for k in ("简述", "填写", "粘贴"))
        ):
            m.value = ""
            m.confidence = 0.0
            m.needs_review = False

    for slot in slots:
        if slot.slot_id not in mapped_ids:
            all_maps.append(
                SlotMapping(
                    slot_id=slot.slot_id,
                    label=slot.label,
                    value="",
                    confidence=0.0,
                    method="empty",
                    needs_review=True,
                )
            )

    review_count = sum(1 for m in all_maps if m.needs_review)
    stats = {
        "slot_total": len(slots),
        "table_cell_slots": len(table_slots),
        "mapped": sum(1 for m in all_maps if m.value),
        "needs_review": review_count,
        "rule_count": sum(1 for m in all_maps if m.method.startswith("rule")),
        "table_cell_mapped": sum(1 for m in table_maps if m.value),
        "llm_count": sum(1 for m in all_maps if m.method == "llm"),
        "pipeline": [
            "1_scan_template_layout",
            "2_scan_source_content",
            "3_map_and_fill_slots",
        ],
    }

    slot_meta = {s.slot_id: s for s in slots}
    slot_raw = {s.slot_id: s.raw for s in slots}
    mapping_dicts: List[Dict[str, Any]] = []
    for m in all_maps:
        d = asdict(m)
        if m.slot_id in slot_raw:
            d["raw"] = slot_raw[m.slot_id]
        sm = slot_meta.get(m.slot_id)
        if sm and sm.kind == "table_cell":
            d["kind"] = "table_cell"
            d["table_index"] = sm.table_index
            d["row"] = sm.row
            d["col"] = sm.col
            if sm.context:
                d["context"] = sm.context
        mapping_dicts.append(d)

    return TemplateFillReport(
        source_summary=src_summary,
        template_slots=[asdict(s) for s in slots],
        mappings=mapping_dicts,
        stats=stats,
        template_profile=template_profile,
        source_profile=source_profile,
    )


def apply_mappings_to_template(
    template_docx: bytes,
    mappings: List[Dict[str, Any]],
    *,
    min_confidence: float = 0.0,
    template_grids: Optional[List[TableGrid]] = None,
    source_grids: Optional[List[TableGrid]] = None,
) -> bytes:
    """按映射原位写回模板：表格单元格 → 子节书签 → 大节书签 → 段落占位。"""
    ensure_aspose_installed()
    import aspose.words as aw  # type: ignore

    proc = AsposeDocxProcessor()
    doc = proc.load_document_bytes(template_docx)

    if template_grids is None:
        template_grids = extract_table_grids_from_docx(template_docx)
    if source_grids is None:
        source_grids = []

    # 先只增行（不裁），保证源表多出行能写入
    if source_grids:
        src_by_idx = {g.table_index: g for g in source_grids}
        tpl_by_idx = {g.table_index: g for g in template_grids}
        for ti, tg in tpl_by_idx.items():
            src_ti = _resolve_source_table_index(ti, tpl_by_idx, source_grids)
            if not src_ti or src_ti not in src_by_idx:
                continue
            sg = src_by_idx[src_ti]
            data_n = sum(
                1
                for ri, row in enumerate(sg.rows)
                if ri >= sg.header_rows and any((c or "").strip() for c in row)
            )
            _ensure_table_data_rows(
                doc,
                proc,
                table_index=ti,
                data_row_count=data_n,
                header_rows=tg.header_rows or 1,
            )

    _apply_table_cell_mappings(doc, proc, mappings, min_confidence=min_confidence)

    def _iter_non_table_maps() -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for m in mappings:
            if (m.get("kind") or "").strip() == "table_cell" or str(m.get("slot_id") or "").startswith(
                "table_cell:"
            ):
                continue
            if float(m.get("confidence") or 0) < min_confidence:
                continue
            if not (m.get("value") or "").strip():
                continue
            out.append(m)
        return out

    pending = _iter_non_table_maps()
    sub_topics = _subsection_bookmark_topics()
    parent_defer = _parent_defer_topics()

    filled_bookmarks: set[str] = set()
    filled_para_labels: set[str] = set()

    # 1) 子区域书签（错误案例、成功案例等）
    for m in pending:
        slot_id = m.get("slot_id") or ""
        kind = slot_id.split(":", 1)[0] if ":" in slot_id else "placeholder"
        if kind != "bookmark":
            continue
        label = (m.get("label") or "").strip()
        if _section_topic(label) not in sub_topics:
            continue
        if _apply_bookmark_mapping(doc, proc, label, str(m.get("value") or "")):
            filled_bookmarks.add(label)

    # 2) 大节书签（实验目的、环境、步骤、总结）
    for m in pending:
        slot_id = m.get("slot_id") or ""
        kind = slot_id.split(":", 1)[0] if ":" in slot_id else "placeholder"
        if kind != "bookmark":
            continue
        label = (m.get("label") or "").strip()
        topic = _section_topic(label)
        if topic in sub_topics:
            continue
        if topic in parent_defer and any(
            _section_topic(lbl) in sub_topics for lbl in filled_bookmarks
        ):
            continue
        if label in filled_bookmarks:
            continue
        if _apply_bookmark_mapping(doc, proc, label, str(m.get("value") or "")):
            filled_bookmarks.add(label)

    # 3) 段落级占位（硬件下划线、（简述）等）——原位替换，不做全文 replace
    for m in pending:
        slot_id = m.get("slot_id") or ""
        kind = slot_id.split(":", 1)[0] if ":" in slot_id else "placeholder"
        if kind == "bookmark":
            continue
        label = (m.get("label") or "").strip()
        if label in filled_para_labels:
            continue
        # 原意：书签已填时，跳过「（简述）」这类无字段名的笼统提示行。
        # 但 .{0,40}[:：]\s*_{3,}$ 也会命中「实验名称：________」这种**带字段名**的下划线空栏，
        # 导致书签一填上，实验名称就被整段跳过（实测复现）。带下划线的一律不跳。
        if (
            _PLACEHOLDER_HINT_RE.match(label)
            and filled_bookmarks
            and not re.search(r"_{2,}", label)
        ):
            continue
        if any(kw in label[:8] for kw in ("硬件", "软件", "数据", "案例")) and any(
            _section_topic(lbl) == _section_topic("实验环境")
            or _section_topic(lbl) == _section_topic("实验结果与分析")
            for lbl in filled_bookmarks
        ):
            continue
        raw = str(m.get("raw") or label)
        if kind == "inline_blank":
            if _apply_inline_blank(doc, proc, label, raw, str(m.get("value") or "")):
                filled_para_labels.add(label)
            continue
        if _apply_paragraph_placeholder(doc, proc, label, raw, str(m.get("value") or "")):
            filled_para_labels.add(label)

    if template_grids is None:
        template_grids = extract_table_grids_from_docx(template_docx)
    problems_ti = _find_template_table_index(template_grids, "遇到", "解决")
    if not problems_ti:
        problems_ti = _find_template_table_index(template_grids, "遇到")
    if problems_ti:
        _cleanup_paragraphs_before_table(
            doc,
            proc._aw,
            proc,
            _section_topic("遇到的问题及解决方法"),
            problems_ti,
        )
        _dedupe_table_rows(doc, proc, table_index=problems_ti, header_rows=1)

    # 源数据行多于模板空行时，把撑出来的空行按列位置补上（槽位是撑行前扫的，覆盖不到）
    if source_grids:
        _fill_extra_rows_from_source(
            doc,
            proc,
            template_grids=template_grids,
            source_grids=source_grids,
        )

    # 填充后再按源表裁掉多余空行 / 补齐行数
    if source_grids:
        # 行数可能已变，重新扫模板网格列头信息用旧的 header_rows 即可
        _sync_tables_to_source(
            doc,
            proc,
            template_grids=template_grids,
            source_grids=source_grids,
        )

    try:
        doc.update_fields()
        doc.update_page_layout()
    except Exception as e:
        logger.debug("update_fields: %s", e)

    raw = proc.save_document_bytes(doc)
    try:
        from vendor.aspose_watermark_remover import remove_evaluation_watermark_bytes  # noqa: PLC0415

        return remove_evaluation_watermark_bytes(raw)
    except Exception:
        return raw


def run_template_fill_export(
    source_docx: bytes,
    template_docx: bytes,
    client: Any = None,
    model: str = "",
    *,
    use_llm: bool = True,
    mappings_override: Optional[List[Dict[str, Any]]] = None,
    out_format: str = "docx",
    min_confidence: float = 0.0,
    source_name: str = "source.docx",
    template_name: str = "template.docx",
) -> Tuple[bytes, TemplateFillReport]:
    """分析 + 生成；返回 (文件字节, 报告)。"""
    source_docx = normalize_upload_to_docx(source_docx, source_name or "source.docx")
    template_docx = normalize_upload_to_docx(
        template_docx, template_name or "template.docx"
    )

    report = analyze_template_fill(
        source_docx,
        template_docx,
        client,
        model,
        use_llm=use_llm,
        source_name=source_name or "source.docx",
        template_name=template_name or "template.docx",
    )
    maps = mappings_override if mappings_override is not None else report.mappings
    tpl_grids = extract_table_grids_from_docx(template_docx)
    src_grids = extract_table_grids_from_docx(source_docx)
    filled = apply_mappings_to_template(
        template_docx,
        maps,
        min_confidence=min_confidence,
        template_grids=tpl_grids,
        source_grids=src_grids,
    )

    fmt = (out_format or "docx").strip().lower()
    if fmt == "pdf":
        from vendor.aspose_doc_merge import convert_doc_aspose  # noqa: PLC0415

        filled = convert_doc_aspose(filled, out_format="pdf")
    return filled, report


def preview_filled_text(docx_bytes: bytes, max_chars: int = 50000) -> str:
    return plain_text_preview_from_docx_bytes(docx_bytes, max_chars=max_chars)


_KV_PARA_RE = re.compile(r"^[^：:\n]{1,20}[：:]\s*\S.{0,60}$")


def _is_kv_para(text: str) -> bool:
    """是否为「字段：值」单行（素材/表单里的键值对）。

    注意只在**单行**时判定：多行段落即便首行像 KV 也不拆，
    避免把正文段落误切碎。
    """
    t = (text or "").strip()
    if not t or "\n" in t or len(t) > 90:
        return False
    if not _KV_PARA_RE.match(t):
        return False
    # 排除「（一）xxx」这类序号行与纯冒号结尾
    head = t.split("：", 1)[0].split(":", 1)[0].strip()
    if not head or re.search(r"[（(][一二三四五六七八九十\d]+[）)]", head):
        return False
    val = t.split("：", 1)[1] if "：" in t else t.split(":", 1)[1]
    return bool(val.strip())


def _sections_from_structured(structured: str) -> List[SourceSection]:
    lines = (structured or "").replace("\r", "").split("\n")
    sections: List[SourceSection] = []
    cur_style = "Normal"
    cur_title = ""
    cur_body: List[str] = []
    idx = 0

    def flush() -> None:
        nonlocal idx, cur_title, cur_body, cur_style
        body = "\n".join(cur_body).strip()
        if not body and not cur_title:
            cur_body = []
            return
        idx += 1
        title = cur_title or f"段落{idx}"
        key = f"sec_{idx}"
        level = 0
        hm = _HEADING_STYLE_RE.search(cur_style or "")
        if hm:
            level = int(hm.group(1))
        elif cur_title and _CN_SECTION_RE.match(cur_title):
            level = 2
        sections.append(
            SourceSection(key=key, title=title, body=body, style=cur_style, level=level)
        )
        cur_body = []
        cur_title = ""

    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("[PARA"):
            m = re.search(r"style=([^\]]+)", s)
            cur_style = (m.group(1) if m else "Normal").strip()
            i += 1
            buf: List[str] = []
            while i < len(lines) and lines[i].strip() != "[/PARA]":
                buf.append(lines[i])
                i += 1
            text = "\n".join(buf).strip()
            if _para_is_section_header(text, cur_style):
                flush()
                cur_title = text
            elif _is_kv_para(text):
                # 「字段：值」段（素材/表单常见）单独成节，便于按字段名精确取值。
                # 否则一屏字段会被并成一个大节点，句内填空只能靠猜。
                flush()
                idx += 1
                sections.append(
                    SourceSection(
                        key=f"sec_{idx}",
                        title=text.split("：", 1)[0].split(":", 1)[0].strip(),
                        body=text,
                        style=cur_style,
                        level=0,
                    )
                )
            else:
                if text:
                    cur_body.append(text)
            i += 1
            continue
        if s == "[TABLE]":
            i += 1
            buf = []
            while i < len(lines) and lines[i].strip() != "[/TABLE]":
                buf.append(lines[i])
                i += 1
            tbl = "\n".join(buf).strip()
            if tbl:
                idx += 1
                sections.append(
                    SourceSection(
                        key=f"table_{idx}",
                        title=f"表格{idx}",
                        body=tbl,
                        style="Table",
                        level=0,
                    )
                )
            i += 1
            continue
        i += 1
    flush()
    if not sections:
        plain = re.sub(r"\[/?PARA[^\]]*\]|\[/?TABLE\]", "", structured or "")
        sections.append(
            SourceSection(key="sec_1", title="正文", body=plain.strip(), style="Normal")
        )
    return sections


def _extract_tables_from_structured(structured: str) -> List[str]:
    out: List[str] = []
    raw = structured or ""
    for m in re.finditer(r"\[TABLE\](.*?)\[/TABLE\]", raw, re.S):
        out.append(m.group(1).strip())
    return out


def _parse_llm_mappings_json(raw: str) -> List[Dict[str, Any]]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\s*", "", text)
        text = re.sub(r"\s*```\s*$", "", text)
    start = text.find("[")
    end = text.rfind("]")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    try:
        data = json.loads(text)
        if isinstance(data, list):
            return [x for x in data if isinstance(x, dict)]
    except json.JSONDecodeError:
        pass
    return []
