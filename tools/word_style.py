# -*- coding: utf-8 -*-
"""智能体 Word 排版标准：标题/正文/三线表。"""
from __future__ import annotations

from typing import Any, List, Optional

from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor, Twips

try:
    from services.codec_fix import ensure_zip_codecs

    ensure_zip_codecs()
except Exception:
    pass

from docx import Document


# 字号：三号=16pt，小四=12pt
PT_TITLE = 16       # 黑体三号
PT_H1 = 12          # 一级节标题 黑体小四
PT_BODY = 12        # 宋体小四
PT_TABLE = 10.5     # 表内略小，仍清晰
# 文件主标题 / 章节标题 / 正文统一黑色（避免 Word 主题色把 Heading 渲成蓝）
INK_BLACK = RGBColor(0, 0, 0)


def set_run_font(
    run,
    *,
    name_cn: str = "宋体",
    name_en: str = "Times New Roman",
    size_pt: float = PT_BODY,
    bold: bool = False,
) -> None:
    run.bold = bold
    run.font.size = Pt(size_pt)
    run.font.name = name_en
    try:
        run.font.color.rgb = INK_BLACK
    except Exception:
        pass
    rPr = run._element.get_or_add_rPr()
    rFonts = rPr.get_or_add_rFonts()
    rFonts.set(qn("w:ascii"), name_en)
    rFonts.set(qn("w:hAnsi"), name_en)
    rFonts.set(qn("w:eastAsia"), name_cn)


def setup_document(doc: Optional[Document] = None) -> Document:
    doc = doc or Document()
    for sec in doc.sections:
        sec.top_margin = Cm(2.54)
        sec.bottom_margin = Cm(2.54)
        sec.left_margin = Cm(3.17)
        sec.right_margin = Cm(3.17)
    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(PT_BODY)
    try:
        style.font.color.rgb = INK_BLACK
    except Exception:
        pass
    rPr = style.element.get_or_add_rPr()
    rFonts = rPr.get_or_add_rFonts()
    rFonts.set(qn("w:ascii"), "Times New Roman")
    rFonts.set(qn("w:hAnsi"), "Times New Roman")
    rFonts.set(qn("w:eastAsia"), "宋体")
    # 若模板里残留 Heading/Title 主题色，压成黑色
    for name in ("Title", "Heading 1", "Heading 2", "Heading 3"):
        try:
            st = doc.styles[name]
            st.font.color.rgb = INK_BLACK
        except Exception:
            pass
    return doc


def add_doc_title(doc: Document, text: str) -> None:
    """文档主标题：黑体三号，居中。"""
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    pf = p.paragraph_format
    pf.space_before = Pt(6)
    pf.space_after = Pt(18)
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    run = p.add_run((text or "").strip())
    set_run_font(run, name_cn="黑体", size_pt=PT_TITLE, bold=True)


def add_section_heading(doc: Document, text: str, *, level: int = 1) -> None:
    """
    一级：一、… → 黑体小四
    二级：（一）… → 宋体小四
    三级：1. … → 宋体小四
    """
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.first_line_indent = Cm(0)
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_before = Pt(14 if level == 1 else 8)
    pf.space_after = Pt(8 if level == 1 else 6)
    run = p.add_run((text or "").strip())
    if level <= 1:
        set_run_font(run, name_cn="黑体", size_pt=PT_H1, bold=True)
    else:
        set_run_font(run, name_cn="宋体", size_pt=PT_BODY, bold=False)


def add_strong_para(doc: Document, text: str, *, space_before_pt: float = 10) -> None:
    """加粗独立行（简历项目名等）：无首行缩进，段前留白。"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.first_line_indent = Cm(0)
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_before = Pt(space_before_pt)
    pf.space_after = Pt(6)
    run = p.add_run((text or "").strip())
    set_run_font(run, name_cn="黑体", size_pt=PT_BODY, bold=True)


def add_horizontal_line(doc: Document) -> None:
    """Markdown 分隔线 --- / *** / ___ → 段落下边框，不保留原文符号。"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.space_before = Pt(6)
    pf.space_after = Pt(6)
    pf.first_line_indent = Cm(0)
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    _set_border_el(bottom, val="single", sz="6", space="1", color="BFBFBF")
    pBdr.append(bottom)
    pPr.append(pBdr)


def add_quote_para(doc: Document, text: str) -> None:
    """Markdown 引用 > … → 左缩进正文，去掉引用符。"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.left_indent = Cm(0.74)
    pf.first_line_indent = Cm(0)
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_before = Pt(4)
    pf.space_after = Pt(6)
    run = p.add_run((text or "").strip())
    set_run_font(run, name_cn="宋体", size_pt=PT_BODY, bold=False)


def add_body_para(doc: Document, text: str, *, first_indent: bool = True) -> None:
    """正文：宋体小四，1.5 倍行距，首行缩进。"""
    p = doc.add_paragraph()
    pf = p.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_after = Pt(6)
    pf.space_before = Pt(0)
    if first_indent:
        pf.first_line_indent = Cm(0.74)
    else:
        pf.first_line_indent = Cm(0)
    run = p.add_run((text or "").strip())
    set_run_font(run, name_cn="宋体", size_pt=PT_BODY, bold=False)


def add_list_item(doc: Document, text: str, *, space_after_pt: float = 4) -> None:
    p = doc.add_paragraph(style="List Bullet")
    pf = p.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_after = Pt(space_after_pt)
    pf.space_before = Pt(2)
    # 清空默认 run 后重写字体
    if p.runs:
        p.runs[0].text = (text or "").strip()
        set_run_font(p.runs[0], name_cn="宋体", size_pt=PT_BODY)
    else:
        run = p.add_run((text or "").strip())
        set_run_font(run, name_cn="宋体", size_pt=PT_BODY)


def _set_border_el(element, **attrs) -> None:
    for k, v in attrs.items():
        element.set(qn(f"w:{k}"), str(v))


def _clear_cell_borders(cell) -> None:
    tc = cell._tc
    tcPr = tc.get_or_add_tcPr()
    for child in list(tcPr):
        if child.tag == qn("w:tcBorders"):
            tcPr.remove(child)
    borders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        el = OxmlElement(f"w:{edge}")
        _set_border_el(el, val="nil", sz="0", space="0", color="auto")
        borders.append(el)
    tcPr.append(borders)


def _set_row_borders(row, *, top: Optional[dict] = None, bottom: Optional[dict] = None) -> None:
    """为整行单元格设置指定上下边框（三线表用）。"""
    for cell in row.cells:
        tc = cell._tc
        tcPr = tc.get_or_add_tcPr()
        for child in list(tcPr):
            if child.tag == qn("w:tcBorders"):
                tcPr.remove(child)
        borders = OxmlElement("w:tcBorders")
        for edge in ("top", "left", "bottom", "right"):
            el = OxmlElement(f"w:{edge}")
            spec = None
            if edge == "top" and top:
                spec = top
            elif edge == "bottom" and bottom:
                spec = bottom
            if spec:
                _set_border_el(
                    el,
                    val=spec.get("val", "single"),
                    sz=str(spec.get("sz", 8)),
                    space="0",
                    color=spec.get("color", "000000"),
                )
            else:
                _set_border_el(el, val="nil", sz="0", space="0", color="auto")
            borders.append(el)
        tcPr.append(borders)


def apply_three_line_table(table) -> None:
    """
    三线表：顶线粗、表头下细线、底线粗；无竖线、无左右边框。
    sz 单位为 1/8 磅：12≈1.5pt，8≈1pt。
    """
    if not table.rows:
        return
    # 先清空全部边框
    for row in table.rows:
        for cell in row.cells:
            _clear_cell_borders(cell)

    thick = {"val": "single", "sz": 12, "color": "000000"}  # 约 1.5pt
    thin = {"val": "single", "sz": 6, "color": "000000"}   # 约 0.75pt

    # 顶线
    _set_row_borders(table.rows[0], top=thick, bottom=thin if len(table.rows) > 1 else thick)
    # 中间行无横线
    for row in table.rows[1:-1]:
        _set_row_borders(row, top=None, bottom=None)
    # 底线
    if len(table.rows) > 1:
        _set_row_borders(table.rows[-1], top=None, bottom=thick)

    # 取消表格网格样式影响
    try:
        tbl = table._tbl
        tblPr = tbl.tblPr
        if tblPr is not None:
            for child in list(tblPr):
                if child.tag == qn("w:tblBorders"):
                    tblPr.remove(child)
    except Exception:
        pass


def add_three_line_table(doc: Document, rows: List[List[str]]) -> Any:
    """插入三线表；首行表头居中加粗，单元格宋体。"""
    if not rows:
        return None
    width = max(len(r) for r in rows)
    norm = [list(r) + [""] * (width - len(r)) for r in rows]
    table = doc.add_table(rows=len(norm), cols=width)
    table.autofit = True

    for ri, row in enumerate(norm):
        for ci, val in enumerate(row):
            cell = table.rows[ri].cells[ci]
            cell.text = ""
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER if ri == 0 else WD_ALIGN_PARAGRAPH.LEFT
            pf = p.paragraph_format
            pf.space_before = Pt(2)
            pf.space_after = Pt(2)
            run = p.add_run(str(val or ""))
            set_run_font(
                run,
                name_cn="宋体",
                size_pt=PT_TABLE,
                bold=(ri == 0),
            )

    apply_three_line_table(table)
    # 表后空行
    doc.add_paragraph()
    return table
