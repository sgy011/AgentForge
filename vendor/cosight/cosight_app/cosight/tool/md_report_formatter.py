# Copyright 2025 ZTE Corporation.
# 智城通报告格式化：Markdown → Word 友好 HTML

import os
import re
from pathlib import Path
from typing import List, Optional

import markdown


# 公文版式：标题黑体三号；一级黑体小四；二/三级与正文宋体小四；表格三线表
FARMER_REPORT_CSS = """
body {
    font-family: "SimSun", "宋体", "STSong", serif;
    font-size: 12pt; /* 小四 */
    line-height: 1.55;
    color: #000;
    max-width: 900px;
    margin: 0 auto;
    padding: 24px 32px;
}
.report-header {
    text-align: center;
    padding: 12px 12px 8px;
    margin-bottom: 12px;
    border-bottom: none;
}
.report-header h1,
h1 {
    font-family: "SimHei", "黑体", "Microsoft YaHei", sans-serif;
    font-size: 16pt; /* 三号 */
    font-weight: bold;
    color: #000;
    margin: 0 0 6px 0;
    line-height: 1.4;
    text-align: center;
}
.report-meta {
    font-family: "SimSun", "宋体", serif;
    font-size: 12pt;
    color: #000;
    line-height: 1.55;
}
.report-meta span { margin: 0 10px; }
/* 一级标题：一、二、三… — 黑体小四 */
h2 {
    font-family: "SimHei", "黑体", "Microsoft YaHei", sans-serif;
    font-size: 12pt;
    font-weight: bold;
    color: #000;
    margin: 10px 0 2px;
    padding-bottom: 0;
    border-bottom: none;
}
/* 二级标题：（一）（二）… — 宋体小四加粗 */
h3 {
    font-family: "SimSun", "宋体", serif;
    font-size: 12pt;
    font-weight: bold;
    color: #000;
    margin: 8px 0 2px;
}
/* 三级标题：1. 2. 3.… — 宋体小四 */
h4 {
    font-family: "SimSun", "宋体", serif;
    font-size: 12pt;
    font-weight: bold;
    color: #000;
    margin: 6px 0 2px;
}
.report-body, p, li, td, th {
    font-family: "SimSun", "宋体", serif;
    font-size: 12pt;
    color: #000;
}
p { margin: 2px 0; text-align: justify; text-indent: 0; }
.report-body > p:empty { display: none; }
ul, ol { margin: 2px 0 2px 22px; }
li { margin: 1px 0; }
blockquote {
    margin: 6px 0;
    padding: 2px 0 2px 12px;
    background: transparent;
    border-left: 2px solid #999;
    color: #000;
    font-size: 12pt;
}
/* 三线表：顶线、表头下线、底线；无竖线、无底色 */
table {
    width: 100%;
    border-collapse: collapse;
    margin: 4px 0 8px;
    font-size: 12pt;
    border-top: 1.5pt solid #000;
    border-bottom: 1.5pt solid #000;
}
thead th {
    background: transparent;
    color: #000;
    font-family: "SimSun", "宋体", serif;
    font-weight: bold;
    text-align: center;
    padding: 8px 10px;
    border: none;
    border-bottom: 1pt solid #000;
}
tbody td {
    padding: 7px 10px;
    border: none;
    vertical-align: top;
    text-align: left;
}
tbody tr:nth-child(even) { background: transparent; }
tbody tr:hover { background: transparent; }
hr {
    border: none;
    border-top: 1px solid #ccc;
    margin: 20px 0;
}
.report-footer {
    margin-top: 28px;
    padding-top: 12px;
    border-top: 1px solid #ccc;
    font-family: "SimSun", "宋体", serif;
    font-size: 10.5pt;
    color: #666;
    text-align: center;
}
"""


def _extract_title(md_text: str) -> str:
    for line in md_text.splitlines():
        line = line.strip()
        if line.startswith("# "):
            return line[2:].strip()
    return "智慧城市服务报告"


def _strip_leading_h1(md_text: str) -> str:
    lines = md_text.splitlines()
    if lines and lines[0].strip().startswith("# "):
        return "\n".join(lines[1:]).lstrip()
    return md_text


def _clean_md_for_word(md_text: str) -> str:
    text = md_text.replace("\r\n", "\n")
    # 规范化：###（一）→ ### （一）；避免标题与 # 粘连
    text = re.sub(r"^(#{1,6})([^\s#])", r"\1 \2", text, flags=re.MULTILINE)
    # 去掉 emoji 标题前缀（Word 里有时显示异常）
    text = re.sub(r"^(#{1,3})\s*[📋📊📈🍊🔍✅⚠️]+\s*", r"\1 ", text, flags=re.MULTILINE)
    # 禁止独立 --- 分隔线：紧跟表格后会被 tables 扩展吞进 <td>，Word 显示 ##/###/--- 原文
    text = re.sub(r"^[ \t]*-{3,}[ \t]*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[ \t]*_{3,}[ \t]*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"^[ \t]*\*{3,}[ \t]*$", "", text, flags=re.MULTILINE)
    # 修复被挤成一行的表格 / 列表
    text = _repair_collapsed_md_blocks(text)
    # 仅压缩多余空行；必须保留表格块前后空行
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = _ensure_md_table_spacing(text)
    text = _ensure_md_list_spacing(text)
    text = _strip_identity_and_appendix(text)
    return text.strip()


def _strip_identity_and_appendix(md_text: str) -> str:
    """去掉身份抬头、页脚声明，以及文末「附：」版式/转换说明。"""
    text = md_text or ""
    text = re.sub(
        r"\n+#{0,3}\s*附[：:录][\s\S]*$",
        "",
        text,
    )
    text = re.sub(r"(?m)^.*编制单位[：:].*$", "", text)
    text = re.sub(r"(?m)^.*本报告由\s*Co-Sight.*$", "", text)
    text = re.sub(r"(?m)^.*智慧城市应用助手[「『].*$", "", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _repair_collapsed_md_blocks(md_text: str) -> str:
    """把挤在同一行的 Markdown 表格/分隔行拆成多行。"""
    lines = md_text.split("\n")
    out: list[str] = []
    for line in lines:
        s = line.strip()
        # 一行内含多段 |...| 且含分隔符 —— 典型 LLM 挤表
        if s.count("|") >= 6 and re.search(r"\|[-: ]+\|", s):
            parts = re.split(r"(?<=\|)\s*(?=\|)", s)
            # 更稳：按「| ---」边界拆成表头 / 分隔 / 数据行
            chunks = re.findall(r"(?:\|[^|\n]*)+\|", s)
            if len(chunks) >= 2:
                for ch in chunks:
                    out.append(ch.strip())
                continue
        out.append(line)
    return "\n".join(out)


def _is_md_table_row(line: str) -> bool:
    s = line.strip()
    return s.startswith("|") and s.count("|") >= 2


def _is_md_table_sep(line: str) -> bool:
    if not _is_md_table_row(line):
        return False
    cells = [c.strip() for c in line.strip().strip("|").split("|")]
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", c or "") for c in cells)


def _strip_inline_md(text: str) -> str:
    """去掉行内 Markdown / 简单 HTML，保留可读文字。"""
    s = text or ""
    s = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", s)
    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
    s = re.sub(r"<(https?://[^>\s]+)>", r"\1", s)
    s = re.sub(r"</?(?:br|u|strong|em|b|i|p|span|div|sub|sup|code|mark|a)\b[^>]*>", "", s, flags=re.I)
    s = re.sub(r"~~([^~]+)~~", r"\1", s)
    s = re.sub(r"`([^`]*)`", r"\1", s)
    return s


def _md_cell_to_html(text: str) -> str:
    """转义单元格文本，保留简单 **加粗**。"""
    import html as html_lib

    raw = _strip_inline_md(text)
    parts = re.split(r"(\*\*[^*]+\*\*)", raw)
    buf: list[str] = []
    for part in parts:
        if not part:
            continue
        if part.startswith("**") and part.endswith("**") and len(part) > 4:
            buf.append("<strong>" + html_lib.escape(part[2:-2]) + "</strong>")
        else:
            plain = re.sub(r"(?<!\*)\*(?!\*)([^*]+)(?<!\*)\*(?!\*)", r"\1", part)
            plain = plain.replace("**", "")
            buf.append(html_lib.escape(plain))
    return "".join(buf)


def _pipe_tables_to_html(md_text: str) -> str:
    """
    将 Markdown 管道表预转为 HTML <table>。

    Python-Markdown 的 tables 扩展按「空行分块」；若表后紧跟 --- / 标题且中间无空行，
    会把后续章节整段吞进 <td>，Word 里露出 ## / ### / --- 原文。预转 HTML 可彻底规避。
    """
    lines = md_text.split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if (
            _is_md_table_row(line)
            and i + 1 < n
            and _is_md_table_sep(lines[i + 1])
        ):
            rows: list[list[str]] = []
            while i < n and _is_md_table_row(lines[i]):
                if _is_md_table_sep(lines[i]):
                    i += 1
                    continue
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                rows.append(cells)
                i += 1
            # 跳过表后多余空行，稍后再统一补空行
            while i < n and not lines[i].strip():
                i += 1
            if rows:
                cols = max(len(r) for r in rows)
                chunks = ["", "<table>", "<thead>", "<tr>"]
                for c in range(cols):
                    val = rows[0][c] if c < len(rows[0]) else ""
                    chunks.append(f"<th>{_md_cell_to_html(val)}</th>")
                chunks.extend(["</tr>", "</thead>", "<tbody>"])
                for row in rows[1:]:
                    chunks.append("<tr>")
                    for c in range(cols):
                        val = row[c] if c < len(row) else ""
                        chunks.append(f"<td>{_md_cell_to_html(val)}</td>")
                    chunks.append("</tr>")
                chunks.extend(["</tbody>", "</table>", ""])
                out.extend(chunks)
            continue
        out.append(line)
        i += 1
    return "\n".join(out)


def _ensure_md_list_spacing(md_text: str) -> str:
    """有序列表/无序列表前保留空行，避免并入上一段 <p>。"""
    lines = md_text.split("\n")
    out: list[str] = []
    list_re = re.compile(r"^(\d+\.\s+\S|[-*+]\s+\S)")
    for i, line in enumerate(lines):
        if list_re.match(line.strip()) and out and out[-1].strip() and not list_re.match(out[-1].strip()):
            # 上一行不是列表项 → 补空行
            if not out[-1].startswith("#") and not out[-1].strip().startswith("|"):
                out.append("")
        out.append(line)
    return "\n".join(out)


def _ensure_md_table_spacing(md_text: str) -> str:
    """保证 Markdown 表格独立成块：表前/表后至少空一行。"""
    lines = md_text.split("\n")
    out: list[str] = []

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if _is_md_table_row(line):
            if out and out[-1].strip():
                out.append("")
            while i < n and (_is_md_table_row(lines[i]) or not lines[i].strip()):
                if _is_md_table_row(lines[i]):
                    out.append(lines[i])
                i += 1
                if i < n and not _is_md_table_row(lines[i]) and lines[i].strip():
                    break
            # 表后强制双空行，阻断与后续标题进入同一 Markdown 块
            out.append("")
            out.append("")
            continue
        out.append(line)
        i += 1
    return "\n".join(out)


def _strip_opinion_internal_chapters(md_text: str) -> str:
    """去掉舆情简报中的回溯 Step / LLM 报错 / 工具过程等内部内容（轻量，无 LLM 依赖）。"""
    if not md_text:
        return md_text
    text = md_text
    text = re.sub(
        r"(?ms)^(?:#{1,3}\s*)?七、[^\n]*(?:回溯|补充核验|二次验证)[^\n]*\n.*?(?=^(?:#{1,3}\s*)?[一二三四五六七八九十]+、|\Z)",
        "",
        text,
    )
    text = re.sub(
        r"(?ms)^[ \t]*[（(]二[）)]\s*监测方法[^\n]*\n.*?(?=^[ \t]*[（(][三四五六七八九十]+[）)]|^#{1,3}\s*[一二三四五六七八九十]+、|\Z)",
        "",
        text,
    )
    text = re.sub(
        r"(?ms)^[ \t]*[（(]三[）)]\s*采集概况[^\n]*\n.*?(?=^#{1,3}\s*[一二三四五六七八九十]+、|^[ \t]*[（(]|\Z)",
        "",
        text,
    )
    text = re.sub(
        r"(?m)^.*(?:data_inspection_failed|LLM配置错误|LLM 配置错误|因LLM|"
        r"scan_news_feeds|scan_social_signals|merge_opinion_signals|data_mode|"
        r"merged_count|fresh_items|historical_items|live_empty|xhs_mcp).*\n?",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(
        r"(?m)^.*Step\s*\d+\s*[（(]?(?:联网补充|二次正文|二次可信|回溯).*\n?",
        "",
        text,
    )
    text = re.sub(r"\(?\s*official_clarified\s*\)?", "已获官方通报确认", text, flags=re.I)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def markdown_to_farmer_html(md_text: str, title: Optional[str] = None) -> str:
    """将 Markdown 报告转为 Word 可直接打开的 HTML。"""
    md_text = _clean_md_for_word(md_text or "")
    if any(k in (title or md_text[:200]) for k in ("舆情", "监测", "预警")):
        md_text = _strip_opinion_internal_chapters(md_text)
    # 管道表预转为 HTML，避免 tables 扩展吞掉后续 ## / ---
    md_text = _pipe_tables_to_html(md_text)
    report_title = title or _extract_title(md_text)
    body_md = _strip_leading_h1(md_text)

    html_body = markdown.markdown(
        body_md,
        extensions=["fenced_code", "sane_lists", "tables"],
    )
    # 去掉空段落造成的视觉空行
    html_body = re.sub(r"<p>\s*</p>", "", html_body, flags=re.IGNORECASE)
    html_body = re.sub(r"(?:<br\s*/?>\s*){2,}", "<br>", html_body, flags=re.IGNORECASE)

    return f"""<!DOCTYPE html>
<html lang="zh-CN" xmlns:o="urn:schemas-microsoft-com:office:office"
      xmlns:w="urn:schemas-microsoft-com:office:word">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{report_title}</title>
<!--[if gte mso 9]>
<xml>
<w:WordDocument>
<w:View>Print</w:View>
<w:Zoom>100</w:Zoom>
</w:WordDocument>
</xml>
<![endif]-->
<style>{FARMER_REPORT_CSS}</style>
</head>
<body>
<div class="report-header">
  <h1>{report_title}</h1>
</div>
<div class="report-body">
{html_body}
</div>
</body>
</html>"""


def convert_md_file_to_html(md_path: str, html_path: Optional[str] = None) -> str:
    with open(md_path, encoding="utf-8") as f:
        md_text = f.read()
    if not html_path:
        html_path = os.path.splitext(md_path)[0] + ".html"
    html = markdown_to_farmer_html(md_text)
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(html)
    return html_path


def convert_md_file_to_doc(md_path: str, doc_path: Optional[str] = None) -> str:
    """将 Markdown 报告转为 Word 可直接打开的 .doc（Word 友好 HTML）。"""
    with open(md_path, encoding="utf-8") as f:
        md_text = f.read()
    if not doc_path:
        doc_path = os.path.splitext(md_path)[0] + ".doc"
    html = markdown_to_farmer_html(md_text)
    with open(doc_path, "w", encoding="utf-8") as f:
        f.write(html)
    return doc_path


def _docx_set_run_font(run, *, east_asia: str = "宋体", ascii_font: str = "Times New Roman", size_pt: float = 12, bold: bool = False):
    from docx.shared import Pt, RGBColor
    from docx.oxml.ns import qn

    run.bold = bold
    run.font.size = Pt(size_pt)
    run.font.name = ascii_font
    # 主标题/章节/正文统一黑色，避免 Word 主题色把 Heading 渲成蓝
    try:
        run.font.color.rgb = RGBColor(0, 0, 0)
    except Exception:
        pass
    r = run._element
    rPr = r.get_or_add_rPr()
    rFonts = rPr.get_or_add_rFonts()
    rFonts.set(qn("w:eastAsia"), east_asia)


def _docx_add_runs(paragraph, text: str, *, size_pt: float = 12, bold: bool = False):
    """解析简单 **加粗**，其余行内标记去掉，不留在正文。"""
    raw = _strip_inline_md(text)
    parts = re.split(r"(\*\*[^*]+\*\*|__[^_]+__)", raw)
    for part in parts:
        if not part:
            continue
        marked = (
            (part.startswith("**") and part.endswith("**") and len(part) > 4)
            or (part.startswith("__") and part.endswith("__") and len(part) > 4)
        )
        if marked:
            run = paragraph.add_run(part[2:-2])
            _docx_set_run_font(run, size_pt=size_pt, bold=True)
        else:
            plain = re.sub(r"(?<!\*)\*(?!\*)([^*]+)(?<!\*)\*(?!\*)", r"\1", part)
            plain = re.sub(r"(?<!_)_(?!_)([^_]+)(?<!_)_(?!_)", r"\1", plain)
            plain = plain.replace("**", "").replace("__", "")
            run = paragraph.add_run(plain)
            _docx_set_run_font(run, size_pt=size_pt, bold=bold)


def convert_md_to_docx(md_path: str, docx_path: Optional[str] = None) -> str:
    """将 Markdown 转为正式 .docx（标题/表格/列表，可用 Microsoft Word 打开）。"""
    import docx
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt

    with open(md_path, encoding="utf-8") as f:
        md_text = f.read()
    md_text = _clean_md_for_word(md_text)
    if any(k in md_text[:200] for k in ("舆情", "监测", "预警")):
        md_text = _strip_opinion_internal_chapters(md_text)

    if not docx_path:
        docx_path = os.path.splitext(md_path)[0] + ".docx"

    title = _extract_title(md_text)
    body = _strip_leading_h1(md_text)
    document = docx.Document()
    section = document.sections[0]
    section.top_margin = Cm(2.5)
    section.bottom_margin = Cm(2.5)
    section.left_margin = Cm(2.8)
    section.right_margin = Cm(2.8)

    style = document.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(12)
    style.element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")

    # 不用 add_heading：Word 主题色常把 Title/Heading 渲成蓝色
    h = document.add_paragraph()
    h.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = h.add_run(title)
    _docx_set_run_font(run, east_asia="黑体", size_pt=16, bold=True)

    lines = body.split("\n")
    i = 0
    while i < len(lines):
        raw = lines[i]
        line = raw.rstrip()
        stripped = line.strip()
        if not stripped:
            i += 1
            continue

        # 表格块
        if stripped.startswith("|") and stripped.count("|") >= 2:
            rows: list[list[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].count("|") >= 2:
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                # 跳过分隔行
                if all(re.fullmatch(r":?-{3,}:?", c or "") for c in cells):
                    i += 1
                    continue
                rows.append(cells)
                i += 1
            if rows:
                cols = max(len(r) for r in rows)
                table = document.add_table(rows=len(rows), cols=cols)
                table.style = "Table Grid"
                for r_idx, row_cells in enumerate(rows):
                    for c_idx in range(cols):
                        cell = table.rows[r_idx].cells[c_idx]
                        cell.text = ""
                        p = cell.paragraphs[0]
                        val = row_cells[c_idx] if c_idx < len(row_cells) else ""
                        _docx_add_runs(p, val, size_pt=12, bold=(r_idx == 0))
                document.add_paragraph()
            continue

        if stripped.startswith("```"):
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code_line = lines[i].rstrip()
                if code_line.strip():
                    p = document.add_paragraph()
                    _docx_add_runs(p, code_line, size_pt=10.5)
                i += 1
            if i < len(lines) and lines[i].strip().startswith("```"):
                i += 1
            continue

        heading = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if heading:
            level = len(heading.group(1))
            title = _strip_inline_md(heading.group(2).strip())
            title = re.sub(r"\*\*([^*]+)\*\*", r"\1", title).replace("**", "").replace("`", "")
            p = document.add_paragraph()
            size = 16 if level == 1 else (14 if level == 2 else 12)
            east = "黑体" if level <= 2 else "宋体"
            run = p.add_run(title)
            _docx_set_run_font(run, east_asia=east, size_pt=size, bold=True)
            i += 1
            continue
        if stripped.startswith(">"):
            p = document.add_paragraph()
            p.paragraph_format.left_indent = Cm(0.5)
            _docx_add_runs(p, stripped.lstrip("> ").strip(), size_pt=12)
            i += 1
            continue
        if re.match(r"^(?:(?:-\s*){3,}|(?:\*\s*){3,}|(?:_\s*){3,})$", stripped):
            i += 1
            continue
        if re.match(r"^[-*+]\s+", stripped):
            p = document.add_paragraph(style="List Bullet")
            item = re.sub(r"^[-*+]\s+", "", stripped)
            item = re.sub(r"^\[[ xX]\]\s*", "", item)
            _docx_add_runs(p, item, size_pt=12)
            i += 1
            continue
        if re.match(r"^\d+\.\s+", stripped):
            p = document.add_paragraph(style="List Number")
            item = re.sub(r"^\d+\.\s+", "", stripped)
            item = re.sub(r"^\[[ xX]\]\s*", "", item)
            _docx_add_runs(p, item, size_pt=12)
            i += 1
            continue

        p = document.add_paragraph()
        _docx_add_runs(p, stripped, size_pt=12)
        i += 1

    document.save(docx_path)
    return docx_path


def convert_html_file_to_doc(html_path: str, doc_path: Optional[str] = None) -> str:
    """将已有 HTML 报告复制为 Word 可打开的 .doc。"""
    if not doc_path:
        doc_path = os.path.splitext(html_path)[0] + ".doc"
    with open(html_path, encoding="utf-8") as f:
        content = f.read()
    with open(doc_path, "w", encoding="utf-8") as f:
        f.write(content)
    return doc_path


def _html_looks_broken(html_path: str) -> bool:
    """检测旧版转换把表格/标题挤进 <td>/<p> 的残缺产物。"""
    try:
        with open(html_path, encoding="utf-8") as f:
            html = f.read()
    except Exception:
        return True
    if re.search(r"<p>[^<]*\|[-:\s]+\|", html):
        return True
    if re.search(r"<p>[^<]*\|\s*序号\s*\|", html):
        return True
    # Markdown 标题 / 分隔线被吞进单元格
    if re.search(r"<p>[^<]{0,40}#{1,6}\s", html):
        return True
    if re.search(r"<td>\s*#{1,6}\s", html):
        return True
    if re.search(r"<td>\s*#\s+[一二三四五六七八九十\d]", html):
        return True
    if re.search(r"<td>\s*-{3,}\s*</td>", html):
        return True
    if re.search(r"<td>\s*\|[-:\s]+\|", html):
        return True
    # 表头分隔线原文落进单元格
    if re.search(r"<td>\s*-{5,}\s*</td>", html):
        return True
    return False


def convert_workspace_reports(workspace_path: str) -> List[str]:
    """将工作区内所有 .md 报告转为 Word 友好 .html / .doc / .docx。"""
    if not workspace_path or not os.path.isdir(workspace_path):
        return []
    generated: List[str] = []
    for name in sorted(os.listdir(workspace_path)):
        if not name.endswith(".md") or name.startswith("."):
            continue
        md_path = os.path.join(workspace_path, name)
        html_path = os.path.splitext(md_path)[0] + ".html"
        doc_path = os.path.splitext(md_path)[0] + ".doc"
        docx_path = os.path.splitext(md_path)[0] + ".docx"
        try:
            md_mtime = os.path.getmtime(md_path)
            need_html = (
                not os.path.exists(html_path)
                or os.path.getmtime(html_path) < md_mtime
                or _html_looks_broken(html_path)
            )
            if need_html:
                convert_md_file_to_html(md_path, html_path)
            generated.append(html_path)
            if not os.path.exists(doc_path) or os.path.getmtime(doc_path) < md_mtime or need_html:
                convert_md_file_to_doc(md_path, doc_path)
            if not os.path.exists(docx_path) or os.path.getmtime(docx_path) < md_mtime or need_html:
                convert_md_to_docx(md_path, docx_path)
        except Exception:
            continue
    # 仅有 HTML、无对应 MD 的报告也生成 .doc
    for name in sorted(os.listdir(workspace_path)):
        if not name.endswith(".html") or name.startswith("."):
            continue
        html_path = os.path.join(workspace_path, name)
        md_path = os.path.splitext(html_path)[0] + ".md"
        doc_path = os.path.splitext(html_path)[0] + ".doc"
        if os.path.exists(md_path):
            continue
        try:
            html_mtime = os.path.getmtime(html_path)
            if not os.path.exists(doc_path) or os.path.getmtime(doc_path) < html_mtime:
                convert_html_file_to_doc(html_path, doc_path)
        except Exception:
            continue
    return generated


def _html_page(title: str, body_html: str) -> str:
    safe_title = (title or "预览").replace("<", "&lt;").replace(">", "&gt;")
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{safe_title}</title>
<style>{FARMER_REPORT_CSS}
.json-block {{ background:#f7f7f7; border:1px solid #ccc; padding:12px; overflow:auto; font-family:Consolas,monospace; font-size:10.5pt; }}
.opinion-item {{ border-bottom:1px solid #ccc; padding:10px 0; margin:8px 0; background:transparent; }}
.opinion-item h3 {{ margin:0 0 6px; font-family:"SimSun","宋体",serif; font-size:12pt; font-weight:bold; color:#000; }}
.opinion-meta {{ font-size:12pt; color:#333; margin-bottom:6px; }}
pre {{ white-space:pre-wrap; word-break:break-word; font-size:10.5pt; }}
</style>
</head>
<body>
<div class="report-header">
  <h1>{safe_title}</h1>
</div>
<div class="report-body">
{body_html}
</div>
</body>
</html>"""


def _render_json_items(items: list) -> str:
    if not items:
        return "<p>（无列表数据）</p>"
    parts = []
    for it in items[:30]:
        if not isinstance(it, dict):
            continue
        title = str(it.get("title") or it.get("name") or "条目").replace("<", "&lt;")
        summary = str(it.get("summary") or it.get("recommendation") or "").replace("<", "&lt;")
        meta_bits = []
        for key, label in (
            ("trust_label", "来源"), ("heat_score", "热度"), ("risk_level", "风险"),
            ("search_engine", "引擎"), ("channel", "通道"), ("data_mode", "模式"),
        ):
            val = it.get(key)
            if val not in (None, ""):
                meta_bits.append(f"{label}：{val}")
        url = str(it.get("url") or "")
        link = f'<p><a href="{url}" target="_blank" rel="noopener">查看原文</a></p>' if url.startswith("http") else ""
        parts.append(
            f'<div class="opinion-item"><h3>{title}</h3>'
            f'<div class="opinion-meta">{" | ".join(meta_bits)}</div>'
            f'<p>{summary}</p>{link}</div>'
        )
    return "".join(parts) or "<p>（无结构化条目）</p>"


def json_to_preview_html(json_text: str, title: Optional[str] = None) -> str:
    import json as _json
    report_title = title or "数据预览"
    try:
        data = _json.loads(json_text or "{}")
    except Exception:
        escaped = (json_text or "").replace("&", "&amp;").replace("<", "&lt;")
        return _html_page(report_title, f'<pre class="json-block">{escaped}</pre>')

    body_parts = []
    if isinstance(data, dict):
        for key in ("report_md",):
            if isinstance(data.get(key), str) and data[key].strip():
                return markdown_to_farmer_html(data[key], title=report_title)
        for key in ("merged_items", "items", "news_items", "social_items", "gov_items"):
            if isinstance(data.get(key), list) and data[key]:
                body_parts.append(f"<h2>{key}</h2>" + _render_json_items(data[key]))
        for key in ("matched_rules", "hot_topics"):
            val = data.get(key)
            if isinstance(val, list) and val:
                if isinstance(val[0], dict):
                    body_parts.append(f"<h2>{key}</h2>" + _render_json_items(val))
                else:
                    body_parts.append(f"<h2>{key}</h2><p>{'、'.join(str(x) for x in val)}</p>")
        summary_keys = (
            ("risk_level", "综合风险"), ("recommendation", "处置建议"),
            ("verification_status", "核实状态"), ("alert_recommended", "是否预警"),
            ("merged_count", "融合条数"), ("signal_count", "信号数"),
        )
        summary = [f"<strong>{label}</strong>：{data[k]}" for k, label in summary_keys if k in data]
        if summary:
            body_parts.insert(0, "<blockquote>" + "<br>".join(summary) + "</blockquote>")
        if data.get("credibility_breakdown") and isinstance(data["credibility_breakdown"], dict):
            bd = data["credibility_breakdown"]
            body_parts.append("<h2>可信验证</h2><ul>")
            for k, v in bd.items():
                if v:
                    body_parts.append(f"<li><strong>{k}</strong>：{str(v).replace('<', '&lt;')[:500]}</li>")
            body_parts.append("</ul>")

    if not body_parts:
        pretty = _json.dumps(data, ensure_ascii=False, indent=2)
        pretty = pretty.replace("&", "&amp;").replace("<", "&lt;")
        body_parts.append(f'<pre class="json-block">{pretty}</pre>')

    return _html_page(report_title, "".join(body_parts))


def text_to_preview_html(text: str, title: Optional[str] = None) -> str:
    escaped = (text or "").replace("&", "&amp;").replace("<", "&lt;")
    return _html_page(title or "文本预览", f"<pre>{escaped}</pre>")


def file_to_preview_html(file_path: str) -> str:
    path = Path(file_path)
    title = path.stem
    ext = path.suffix.lower()
    text = path.read_text(encoding="utf-8", errors="replace")
    if ext in (".html", ".htm"):
        return text
    if ext == ".md":
        return markdown_to_farmer_html(text, title=title)
    if ext == ".json":
        return json_to_preview_html(text, title=title)
    return text_to_preview_html(text, title=title)
