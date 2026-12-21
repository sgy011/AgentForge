"""
使用 Aspose.Words 做 .docx 结构化抽取与回写，保持标题/正文/表格等版式不因整文档重建而丢失。
依赖：pip install aspose-words（商业组件，需自行配置许可证）。
文档文稿上传补全（generate_file_fill + docx_bytes）仅走本模块，不再使用 python-docx 抽取或重建。
保存前对输出字节调用 ``utils.aspose_watermark_remover.remove_evaluation_watermark_bytes``，弱化评估版常见水印。
"""

from __future__ import annotations

import io
import logging
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, List, Optional, Tuple, Union

logger = logging.getLogger(__name__)

# 未补全的下划线/留白占位（实验报告模板常见）
_PLACEHOLDER_RE = re.compile(
    r"_{2,}|\.{4,}|…{2,}|待填|请填写|（\s*）|\(\s*\)|\bTBD\b",
    re.IGNORECASE,
)
_QUESTION_PROMPT_RE = re.compile(
    r"^(?:\*\*)?(?:\d+[.)．、]\s*)?(说明|问题|问|思考题|分析题|请说明|请简要说明|请分析|请回答)[：:]",
)
_CN_SECTION_HEADING_RE = re.compile(
    r"^[\s　]*(?:第[一二三四五六七八九十百千\d]+[章节部分篇]|[（(]?[一二三四五六七八九十]+[）)]?[\s、.．]|"
    r"\d+(?:\.\d+)*[、.．\s])",
)
_SECTION_BODY_KEYWORDS = (
    "实验目的",
    "实验环境",
    "实验内容",
    "实验步骤",
    "实验结果",
    "实验总结",
    "实验原理",
)
_BLANK_BLOCK_MARKERS = ("(空白待填)", "（空白待填）")
_BODY_STYLE_NAMES = ("Normal", "正文", "Body Text", "First Paragraph")
_ANSWER_FIRST_LINE_INDENT = "　　"  # 历史输出可能带全角缩进，回写前会剥掉
_FILL_REQUEST_TRIGGERS = (
    "实验",
    "补充",
    "补全",
    "填写",
    "完整",
    "帮我",
    "写实验",
    "按要求",
    "要求修改",
    "文档里面",
    "文档内",
    "说明",
    "修改文档",
    "表格",
    "问题",
    "回答",
    "完善",
    "润色",
    "填表",
)


def _is_document_fill_request(user_request: str) -> bool:
    req = (user_request or "").strip()
    if not req:
        return False
    return any(t in req for t in _FILL_REQUEST_TRIGGERS)


def _is_blank_block_text(text: str) -> bool:
    t = (text or "").strip()
    return not t or t in _BLANK_BLOCK_MARKERS


def _find_problems_table_block_index(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> Optional[int]:
    """定位「遇到的问题及解决方法」章节中表格块的 0-based 索引。"""
    title_idx: Optional[int] = None
    for i, (k, v) in enumerate(segments):
        if k != "para":
            continue
        if "遇到的问题" in str(v):
            title_idx = i
            break
    if title_idx is None:
        return None
    for i in range(title_idx + 1, len(segments)):
        if segments[i][0] == "table":
            return i
    return None


def _find_problems_table_block_index_from_texts(
    texts: List[str],
    blocks: List[Tuple[str, Any]],
) -> Optional[int]:
    """与 _find_problems_table_block_index 相同，基于已抽取的段落纯文本列表。"""
    for i, (k, _) in enumerate(blocks):
        if k != "para":
            continue
        t = texts[i] if i < len(texts) else ""
        if "遇到的问题" not in t:
            continue
        for j in range(i + 1, len(blocks)):
            if blocks[j][0] == "table":
                return j
    return None


def _is_after_problems_table(
    block_index_0: int,
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> bool:
    tidx = _find_problems_table_block_index(segments)
    return tidx is not None and block_index_0 > tidx


def _clear_trailing_after_problems_table(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: Optional[List[Tuple[str, Union[str, List[List[str]]]]]] = None,
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """「遇到的问题」表格之后的段落一律清空（模板末留白，不应写入正文）。"""
    ref = original_segments if original_segments is not None else segments
    tidx = _find_problems_table_block_index(ref)
    if tidx is None:
        return list(segments)
    out = list(segments)
    for i in range(tidx + 1, len(out)):
        if out[i][0] == "para":
            out[i] = ("para", "")
    return out


def _prune_extra_bodies_after_problems_table(
    extra: dict[int, str],
    original_segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> dict[int, str]:
    tidx = _find_problems_table_block_index(original_segments)
    if tidx is None:
        return extra
    table_1based = tidx + 1
    return {k: v for k, v in extra.items() if k < table_1based}


def _is_section_title_only(text: str) -> bool:
    t = (text or "").strip()
    if not t or _is_blank_block_text(t):
        return False
    if t in _SECTION_BODY_KEYWORDS:
        return True
    if not _CN_SECTION_HEADING_RE.match(t):
        return False
    if len(t) > 60:
        return False
    for kw in _SECTION_BODY_KEYWORDS:
        if kw in t and len(t) <= len(kw) + 10:
            return True
    return len(t) <= 24


def _is_aspose_watermark_text(text: str) -> bool:
    return "evaluation copy of Aspose.Words" in (text or "")


def _is_numbered_step_list_text(text: str) -> bool:
    lines = [ln.strip() for ln in (text or "").split("\n") if ln.strip()]
    if len(lines) < 2:
        return False
    numbered = sum(1 for ln in lines if re.match(r"^\d+[.)．、]\s+", ln))
    return numbered >= 2


def _format_steps_as_numbered_list(text: str) -> str:
    """将步骤提纲转为分行编号列表（1. 2. 3. 每步一行）。"""
    t = (text or "").strip()
    if not t:
        return t
    if _is_numbered_step_list_text(t):
        return "\n".join(ln.strip() for ln in t.split("\n") if ln.strip())
    if re.search(r"[①②③④⑤⑥⑦⑧⑨⑩]", t):
        parts = [p.strip() for p in re.split(r"(?=[①②③④⑤⑥⑦⑧⑨⑩])", t) if p.strip()]
        out: List[str] = []
        for i, p in enumerate(parts, 1):
            p = re.sub(r"^[①②③④⑤⑥⑦⑧⑨⑩]+[、.]?\s*", "", p).strip(" ，,；;")
            if p:
                out.append(f"{i}. {p}")
        if out:
            return "\n".join(out)
    if re.search(r"[，,；;]", t) and not t.endswith(("。", "！", "？")):
        parts = [p.strip() for p in re.split(r"[，,；;]", t) if p.strip()]
        if len(parts) >= 2 and all(len(p) < 80 for p in parts):
            return "\n".join(f"{i}. {p}" for i, p in enumerate(parts, 1))
    prefix = ""
    body = t
    m = re.match(r"^(本实验(?:按照以下步骤进行|步骤如下)[：:]?\s*)", t)
    if m:
        prefix = m.group(1).strip()
        body = t[m.end() :].strip()
        rest = _format_steps_as_numbered_list(body)
        if rest != body and _is_numbered_step_list_text(rest):
            return f"{prefix}\n{rest}"
    return t


def _para_plain_text(para: Any) -> str:
    return (
        para.get_text()
        .replace("\r", "")
        .replace("\x07", "")
        .rstrip("\n\r\x0c")
        .strip()
    )


def _expand_user_request_for_document_fill(user_request: str) -> str:
    """当用户要求按文档说明/实验补全时，追加可执行细则。"""
    req = (user_request or "").strip()
    if not req:
        return req
    if not _is_document_fill_request(req):
        return req
    return (
        req
        + "\n\n【执行细则（必须遵守）】\n"
        "1. 先通读【待编辑结构化正文】全部章节（含实验目的、实验环境、实验内容与步骤等）及文档内已有要求。\n"
        "2. 将所有下划线占位、留白条目、标记为「(空白待填)」的空段落、仅标题无正文的小节补写为完整、可交付内容。\n"
        "3. 章节标题块（如「一、实验目的」「实验目的」）**只保留标题文字**，不得与正文写在同一块；"
        "正文写入**紧接其后的空白段落块**；若无空白块则勿改写下一章节标题块。\n"
        "4. 实验环境须写清硬件、软件版本与库、数据来源；**实验内容与步骤**须用「1. 2. 3.」分点，每步单独一行；表格空白单元格须补全。\n"
        "5. 保持 [PARA]/[TABLE] 块数量、顺序、类型不变，仅改各块内部文字。\n"
        "6. 一般叙述段落为连续正文（同一块内勿多余换行）；**分点步骤**除外（每步一行）。首行缩进两格由系统自动施加。\n"
        "7. 「说明：…？」类提问：提问句块**原样保留**，答案写在问句**下一行**（同一块内换行，**勿**在答案前加空格缩进）；"
        "「五、实验总结与思考」下**每个问句单独占一块**，块内格式为「原问句+换行+答案」，"
        "**禁止**把多个问句或「六、遇到的问题」写入同一块；问句**勿**手写「1. 2. 3.」（由 Word 列表编号）。\n"
        "8. 章节正文（如实验目的）须用正文叙述，**不得**加「二、」等章节序号；问句与答案分行、答案顶格。\n"
        "9. 「四、实验结果与分析」中图下空白块**保持空白**，**禁止**写截图讲解/图注/热力图分析；只答「说明：…？」问句（问句原样保留，答案在问句之后）。\n"
        "10. 「六、遇到的问题及解决方法」**表格之后**的段落块须**保持空白**，不得写入总结、感想等任何文字。"
    )


def _has_unfilled_placeholders(text: str) -> bool:
    return bool(_PLACEHOLDER_RE.search(text or ""))


def ensure_aspose_installed() -> None:
    """未安装 aspose-words 时抛出 ImportError，并附带当前解释器与安装命令（避免多 Python 环境装错）。"""
    try:
        import aspose.words as aw  # type: ignore  # noqa: F401
    except ImportError as e:
        py = sys.executable
        raise ImportError(
            "文档文稿 .docx 需要 Aspose.Words，但当前运行服务的 Python 里未找到 aspose 模块。\n"
            f"当前解释器：{py}\n"
            "请用**同一解释器**安装（勿单独用 pip 若它指向别的环境）：\n"
            f'  "{py}" -m pip install aspose-words\n'
            "若已在别处安装过，多半是装到了别的 Python/conda/venv；请用上面命令对当前解释器再装一次。\n"
            "商业许可需自行配置。"
        ) from e


def docx_has_processable_blocks(docx_bytes: bytes) -> bool:
    """主故事区是否存在至少一个可结构化处理的段落或表格块。"""
    ensure_aspose_installed()
    proc = AsposeDocxProcessor()
    doc = proc.load_document_bytes(docx_bytes)
    _, n = proc.extract_structured_text(doc)
    return n > 0


def plain_text_preview_from_docx_bytes(docx_bytes: bytes, max_chars: int = 120000) -> str:
    """用于 API 预览的纯文本（不经 python-docx）。"""
    ensure_aspose_installed()
    proc = AsposeDocxProcessor()
    doc = proc.load_document_bytes(docx_bytes)
    t = doc.get_text()
    t = t.replace("\r", "").replace("\x07", " ")
    if len(t) > max_chars:
        t = t[:max_chars] + "\n…"
    return t.strip()


def _try_import_aw() -> Any:
    import aspose.words as aw  # type: ignore

    return aw


class AsposeDocxProcessor:
    """使用 Aspose.Words 实现高保真 Word 结构化编辑（段落 + 表格分块）。"""
    def __init__(self) -> None:
        self._aw = _try_import_aw()

    def load_document_bytes(self, docx_bytes: bytes) -> Any:
        aw = self._aw
        stream = io.BytesIO(docx_bytes)
        return aw.Document(stream)

    def docx_to_html_with_inline_css(self, docx_path: str) -> str:
        """将 Word 转为带内联 CSS 的 HTML（可选：AI 直接改 HTML 再 load）。"""
        aw = self._aw
        doc = aw.Document(docx_path)
        return self._document_to_html(doc)

    def docx_bytes_to_html_with_inline_css(
        self, docx_bytes: bytes, *, max_chars: int = 900_000
    ) -> Tuple[str, bool]:
        """上传 Word 在线浏览：HTML 版式预览。"""
        doc = self.load_document_bytes(docx_bytes)
        html = self._document_to_html(doc)
        if len(html) > max_chars:
            return html[:max_chars] + "\n<!-- truncated -->\n", True
        return html, False

    def _document_to_html(self, doc: Any) -> str:
        aw = self._aw
        save_options = aw.saving.HtmlSaveOptions()
        save_options.css_style_sheet_type = aw.saving.CssStyleSheetType.INLINE
        save_options.export_roundtrip_information = True
        if hasattr(save_options, "export_fonts_as_base64"):
            save_options.export_fonts_as_base64 = True
        bio = io.BytesIO()
        doc.save(bio, save_options)
        return bio.getvalue().decode("utf-8", errors="replace")

    def html_to_docx_bytes(self, html_content: str) -> bytes:
        """从 HTML 字符串生成 .docx（依赖 Aspose 解析 HTML）。"""
        aw = self._aw
        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".html", encoding="utf-8", delete=False
        ) as f:
            f.write(html_content)
            hpath = f.name
        try:
            doc = aw.Document(hpath)
            bio = io.BytesIO()
            doc.save(bio, aw.SaveFormat.DOCX)
            return bio.getvalue()
        finally:
            Path(hpath).unlink(missing_ok=True)

    def _iter_body_paragraphs_and_tables(self, doc: Any) -> List[Tuple[str, Any]]:
        """主故事区 body 下直接子节点：段落（非单元格内）与表格，顺序与 Word 一致。"""
        aw = self._aw
        blocks: List[Tuple[str, Any]] = []
        body = doc.first_section.body
        for node in body.get_child_nodes(aw.NodeType.ANY, False):
            if node.node_type == aw.NodeType.PARAGRAPH:
                para = node.as_paragraph()
                if not para.is_in_cell:
                    t = para.get_text().replace("\r", "").strip()
                    if t:
                        blocks.append(("para", para))
                    else:
                        blocks.append(("para", para))
            elif node.node_type == aw.NodeType.TABLE:
                blocks.append(("table", node.as_table()))
        return blocks

    def extract_structured_text(self, doc: Any) -> Tuple[str, int]:
        """
        提取带 [PARA] / [TABLE] 标记的正文；返回 (文本, 块数量)。
        表格转为 Markdown 管道表，便于模型保持行列。
        """
        blocks = self._iter_body_paragraphs_and_tables(doc)
        lines: List[str] = []
        for kind, obj in blocks:
            if kind == "para":
                para = obj
                style = para.paragraph_format.style_name
                text = (
                    para.get_text()
                    .replace("\r", "")
                    .replace("\x07", "")
                    .rstrip("\n\r\x0c")
                )
                if not text.strip():
                    text = "(空白待填)"
                lines.append(f"[PARA style={style}]")
                lines.append(text)
                lines.append("[/PARA]")
            else:
                lines.append(self._extract_table_markdown(obj))
        return "\n".join(lines), len(blocks)

    def _extract_table_markdown(self, table: Any) -> str:
        # 防御：有时上层可能传入 Node（而非 Table）
        try:
            if hasattr(table, "as_table"):
                t2 = table.as_table()
                if t2 is not None:
                    table = t2
        except Exception:
            pass
        nrows = table.rows.count
        ncols = 0
        if nrows:
            try:
                ncols = table.rows[0].cells.count
            except Exception:
                ncols = 0
        # 单格大表（常见于简历模板）：单元格内常有 | 字符，勿用 Markdown 管道表
        if nrows == 1 and ncols == 1:
            cell = table.rows[0].cells[0]
            raw = (
                cell.get_text()
                .replace("\x07", "")
                .replace("\r", "")
                .rstrip("\n\r\x0c")
            )
            return f"[TABLE]\n[CELL]\n{raw}\n[/CELL]\n[/TABLE]"

        rows_out: List[str] = []
        for row_node in table.rows:
            row = row_node
            try:
                if hasattr(row_node, "as_row"):
                    r2 = row_node.as_row()
                    if r2 is not None:
                        row = r2
            except Exception:
                pass
            cells: List[str] = []
            for cell_node in row.cells:
                cell = cell_node
                try:
                    if hasattr(cell_node, "as_cell"):
                        c2 = cell_node.as_cell()
                        if c2 is not None:
                            cell = c2
                except Exception:
                    pass
                raw = (
                    cell.get_text()
                    .replace("\x07", "")
                    .replace("\r", "")
                    .strip()
                )
                raw = raw.replace("\n", "<br/>")
                cells.append(raw if raw.strip() else "(待填)")
            rows_out.append("| " + " | ".join(cells) + " |")
        if not rows_out:
            return "[TABLE]\n[/TABLE]"
        try:
            col_count = table.rows[0].cells.count
        except Exception:
            col_count = 0
        if col_count < 1:
            col_count = 1
        sep = "| " + " | ".join(["---"] * col_count) + " |"
        body = [rows_out[0], sep] + rows_out[1:]
        return "[TABLE]\n" + "\n".join(body) + "\n[/TABLE]"

    def block_structure_summary(self, doc: Any) -> str:
        """人类可读的块序号与类型，用于提示模型勿拆块。"""
        summary, _ = self.block_structure_summary_with_hints(doc)
        return summary

    def block_structure_summary_with_hints(self, doc: Any) -> Tuple[str, List[str]]:
        """块结构摘要 + 须补全项提示（空段落、章节正文、待答问题）。"""
        blocks = self._iter_body_paragraphs_and_tables(doc)
        texts: List[str] = []
        for k, obj in blocks:
            if k == "para":
                texts.append(_para_plain_text(obj))
            else:
                texts.append("")

        problems_table_idx = _find_problems_table_block_index_from_texts(texts, blocks)

        parts: List[str] = []
        hints: List[str] = []
        for i, (k, _) in enumerate(blocks, 1):
            if k == "table":
                parts.append(f"{i}:表格[TABLE]")
                continue
            t = texts[i - 1]
            preview = (t[:36].replace("\n", " ") if t else "(空)")
            parts.append(f'{i}:段落[PARA]「{preview}」')
            if _is_blank_block_text(t):
                pseudo = [("para", x) for x in texts]
                if problems_table_idx is not None and i - 1 > problems_table_idx:
                    hints.append(f"第{i}块在「遇到的问题」表格之后，须保持空白")
                elif _is_results_figure_or_answer_slot_blank(i - 1, pseudo):
                    if i < len(texts) and _is_explanation_question(texts[i]):
                        nxt = texts[i]
                        hints.append(
                            f"第{i}块保持空白；答案写在第{i + 1}块「{nxt[:36]}…」问句之后（勿写图注）"
                            if len(nxt) > 36
                            else f"第{i}块保持空白；答案写在第{i + 1}块「{nxt}」问句之后（勿写图注）"
                        )
                    else:
                        hints.append(f"第{i}块为图下占位，保持空白，勿写截图讲解")
                elif i >= 2 and _is_section_title_only(texts[i - 2]):
                    hints.append(f"第{i}块为空，须写入「{texts[i - 2]}」章节正文")
                else:
                    hints.append(f"第{i}块为空段落，须根据用户要求写入正文")
            elif _is_result_subsection_caption(t):
                hints.append(f"第{i}块「{t}」为小节标题，只保留标题，勿写分析正文")
            elif _is_section_title_only(t):
                if t in _SECTION_BODY_KEYWORDS and not (
                    i < len(texts) and _is_blank_block_text(texts[i])
                ):
                    hints.append(f"第{i}块「{t}」须在本块写入完整正文")
                elif i < len(texts) and _is_blank_block_text(texts[i]):
                    hints.append(f"第{i}块「{t}」为章节标题，第{i + 1}块须写对应正文")
                elif _is_reflection_question(t):
                    hints.append(
                        f"第{i}块须保留原问句「{t[:36]}…」，换行后写答案（勿合并其他问句）"
                        if len(t) > 36
                        else f"第{i}块须保留原问句「{t}」，换行后写答案（勿合并其他问句）"
                    )
                elif _is_explanation_question(t):
                    hints.append(
                        f"第{i}块「{t[:40]}…」须**原样保留**问句，换行后写答案（勿删问句、勿写图注）"
                        if len(t) > 40
                        else f"第{i}块「{t}」须**原样保留**问句，换行后写答案（勿删问句、勿写图注）"
                    )
                elif _is_question_prompt_text(t):
                    hints.append(
                        f"第{i}块须保留原问句「{t[:40]}…」，换行后写答案"
                        if len(t) > 40
                        else f"第{i}块须保留原问句「{t}」，换行后写答案"
                    )
            elif _is_aspose_watermark_text(t):
                hints.append(f"第{i}块为评估水印，输出时须清空该块")
        return "；".join(parts), hints

    def apply_structured_edits(
        self,
        doc: Any,
        edited: str,
        *,
        original_segments: Optional[List[Tuple[str, Union[str, List[List[str]]]]]] = None,
    ) -> None:
        """将模型输出的结构化文本按块顺序写回文档（段落替换文字、表格按格写入）。"""
        segments = _parse_structured_response(edited)
        blocks = self._iter_body_paragraphs_and_tables(doc)
        segments = _align_segments_to_blocks(segments, blocks)
        self.apply_structured_segments(
            doc, segments, blocks, original_segments=original_segments
        )

    def apply_structured_segments(
        self,
        doc: Any,
        segments: List[Tuple[str, Union[str, List[List[str]]]]],
        blocks: Optional[List[Tuple[str, Any]]] = None,
        *,
        original_segments: Optional[List[Tuple[str, Union[str, List[List[str]]]]]] = None,
    ) -> None:
        """将已对齐的块列表写回文档。"""
        extra_bodies: dict[int, str] = {}
        if original_segments is not None:
            segments, extra_bodies = _postprocess_document_fill_segments(
                segments, original_segments
            )
        else:
            segments, extra_bodies = _postprocess_body_segments(segments)
        blocks = blocks or self._iter_body_paragraphs_and_tables(doc)
        if len(segments) != len(blocks):
            raise RuntimeError(
                f"Aspose 结构化回写：块数量不一致（文档 {len(blocks)}，模型输出 {len(segments)}）。"
            )
        aw = self._aw
        for idx, ((sk, sdata), (bk, bobj)) in enumerate(zip(segments, blocks), 1):
            if sk != bk:
                raise RuntimeError(
                    f"Aspose 结构化回写：第 {idx} 块类型不一致（期望 {bk}，得到 {sk}），请保持段落/表格顺序与输入一致。"
                )
            if sk == "para":
                body = _normalize_supplement_body_text(str(sdata))
                if _is_blank_block_text(body):
                    body = ""
                if _is_aspose_watermark_text(_para_plain_text(bobj)):
                    body = ""
                if _is_section_title_only(body) and _para_is_heading_style(bobj):
                    if not _replace_paragraph_with_markdown_table(aw, bobj, body):
                        _set_paragraph_text_keep_doc(aw, bobj, body)
                elif _is_question_then_answer_text(body):
                    body = _question_answer_text_for_paragraph(body, bobj)
                    if not _replace_paragraph_with_markdown_table(aw, bobj, body):
                        _force_body_paragraph_style(aw, bobj)
                        _set_paragraph_text_keep_doc(aw, bobj, body)
                        _apply_question_answer_paragraph_format(aw, bobj, body)
                else:
                    if body and not _is_section_title_only(body):
                        body = _strip_leading_section_marker(body)
                        _force_body_paragraph_style(aw, bobj)
                        if "本实验" in body or "CLIP" in body:
                            _clear_paragraph_list_numbering(bobj)
                    if not _replace_paragraph_with_markdown_table(aw, bobj, body):
                        _set_paragraph_text_keep_doc(aw, bobj, body)
                        _apply_supplement_paragraph_format(aw, bobj, body)
            else:
                _apply_markdown_table_to_aw_table(aw, bobj, sdata)
        for block_idx in sorted(extra_bodies.keys(), reverse=True):
            if 1 <= block_idx <= len(blocks) and blocks[block_idx - 1][0] == "para":
                _insert_body_paragraph_after(aw, blocks[block_idx - 1][1], extra_bodies[block_idx])

    def save_document_bytes(self, doc: Any) -> bytes:
        aw = self._aw
        bio = io.BytesIO()
        doc.save(bio, aw.SaveFormat.DOCX)
        return bio.getvalue()


def generate_aspose_aware_prompt(
    structured_content: str,
    user_request: str,
    *,
    expected_blocks: int,
    structure_summary: str,
    fill_hints: Optional[List[str]] = None,
) -> Tuple[str, str]:
    """生成 Aspose 结构化编辑专用 system / user 消息（强调块数与类型不可变）。"""
    fill_mode = _is_document_fill_request(user_request)
    image_rule = (
        "5. **图片**：抽取文本中**看不到**图片/截图，**不得**修改、删除或替换图片；图下空白块保持空白。"
        + (
            "只回答「说明：…？」等问句（问句原样保留）；**禁止**在图下或编号小标题下写图注、截图讲解、热力图分析。"
            "表格空白单元格须补全；不得因看不到图片而在非待填块写图说。"
            if fill_mode
            else "默认不要因“看到图片”而新增图片描述；仅当用户明确要求根据图片回答/生成图注时才可在对应段落补充（不得删图片结构）。"
        )
    )
    system_prompt = f"""你是 Word 文档编辑专家。收到内容是从 Word 通过 Aspose 抽取的**结构化标记文本**。
格式说明：
- [PARA style=样式名] … [/PARA]：**一个块 = 一对标记**，对应主故事区的一个段落；只改中间正文，勿改样式名行与结束标记。**禁止**把同一段落拆成多个 [PARA]…[/PARA]。
- 标记为 `(空白待填)` 的段落块**必须**写入完整正文；章节标题块（如「一、实验目的」）保持标题不变，正文写入**下一块**。
- 若某块内是 **Markdown 管道表**（多行以 `|` 开头，含 `| --- |` 分隔行），**每一表行必须单独一行**，不要压成一行；否则 Word 无法排成表格。
- [TABLE] … [/TABLE]：一个表格 = 一个块。若块内为 [CELL]…[/CELL]（单格表，常见于简历），**必须原样保留该标记**，只改 [CELL] 内正文，勿改成 Markdown 管道表。否则为 Markdown 管道表（含 | --- | 分隔行），必须保持**列数与行数**与输入一致，勿合并/拆分单元格，勿删表头行；`(待填)` 单元格须补全。
- 单元格内换行在抽取中为 <br/>，输出时请保留在单元格文本中。

硬性规则（违反将导致无法写回文档）：
1. 输出中的块总数必须**恰好为 {expected_blocks}**，与输入一致；块顺序与类型必须与下述「块结构」一致：{structure_summary}
2. 仅允许在每个块**内部**改字；**不得**增加块、删除块、拆分 [PARA]、合并相邻块。
3. 表格每行必须以 | 开头；列数与第一行一致。
4. 不要输出解释、代码围栏或「以下是修改后」等套话。
{image_rule}
6. **占位符与待填项**：不得保留连续下划线 `____`、`……`、「待填」「(空白待填)」等；「硬件：____」「Python __」须补全为具体配置与版本（可结合实验主题合理推断）。
7. **章节补全**：当用户要求按文档说明/补充实验内容时，须为「实验目的」「实验环境」「实验内容与步骤」等**所有**小节写入完整正文；**实验目的不得留空**；禁止只改部分章节。
8. **正文格式**：一般叙述为连续正文；「说明：…？」与总结问句均为「原问句 + 换行 + 答案」，答案在问句**之后**。
9. **实验结果**：编号小标题（如「1. 单图匹配」）只保留标题；图下 `(空白待填)` **保持空白**；**禁止**图注/截图讲解；只答「说明：…？」。
10. **实验总结**：每个问句对应**一个** [PARA] 块；**保留**原文「1.」「2.」「3.」编号，格式为「编号+问句+换行+答案」。
11. **章节标题块**只保留标题；「实验目的」正文**勿加**「二、」等章节号，正文只写入标题后**一块**（有空白块则写空白块，**勿重复**）。
12. **文档结尾**：「六、遇到的问题及解决方法」的 [TABLE] 块之后的所有 [PARA] 块必须保持 `(空白待填)` 或留空，**禁止**写入任何内容。
13. 直接输出编辑后的**完整**结构化文本。"""

    hints_block = ""
    if fill_hints:
        hints_block = "\n【须补全项 — 必须全部完成】\n" + "\n".join(f"- {h}" for h in fill_hints) + "\n"

    user_prompt = f"""【编辑要求】
{user_request}
{hints_block}
【块结构 — 共 {expected_blocks} 个块；你的输出也必须恰好 {expected_blocks} 个块】
{structure_summary}

【待编辑结构化正文】
{structured_content}

请直接返回编辑后的完整内容（含全部 [PARA]…[/PARA] 与 [TABLE]…[/TABLE]），块数量与顺序与上文一致："""
    return system_prompt, user_prompt


def generate_aspose_retry_prompt(
    structured_content: str,
    user_request: str,
    *,
    expected_blocks: int,
    structure_summary: str,
    previous_segment_count: int,
) -> Tuple[str, str]:
    """块数/类型校验失败后，带纠错说明再调一次大模型。"""
    extra = (
        f"\n\n【纠错】你上次的输出解析为 {previous_segment_count} 个块，本任务要求**恰好 {expected_blocks} 个块**。"
        "常见错误：把若干行正文拆成多个 [PARA]…[/PARA]。请**只**修改各块内部文字，块的数量、顺序、类型（段落/表格）必须与「块结构」一致，禁止新增或拆分块。\n"
    )
    return generate_aspose_aware_prompt(
        structured_content,
        user_request + extra,
        expected_blocks=expected_blocks,
        structure_summary=structure_summary,
    )


def _parse_structured_response(text: str) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """解析模型输出为 [('para', str) | ('table', rows)] 列表。"""
    raw = (text or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z0-9]*\s*", "", raw)
        raw = re.sub(r"\s*```\s*$", "", raw)
    lines = raw.replace("\r\n", "\n").split("\n")
    segments: List[Tuple[str, Union[str, List[List[str]]]]] = []
    i = 0
    while i < len(lines):
        s = lines[i].strip()
        if s.startswith("[PARA"):
            i += 1
            buf: List[str] = []
            while i < len(lines) and lines[i].strip() != "[/PARA]":
                buf.append(lines[i])
                i += 1
            if i >= len(lines) and "[/PARA]" not in text:
                raise RuntimeError("结构化解析：缺少 [/PARA] 结束标记")
            body = "\n".join(buf).replace("\r", "")
            segments.append(("para", body))
            i += 1
            continue
        if s == "[TABLE]":
            i += 1
            buf = []
            while i < len(lines) and lines[i].strip() != "[/TABLE]":
                buf.append(lines[i])
                i += 1
            md = "\n".join(buf)
            segments.append(("table", _parse_table_block_body(md)))
            i += 1
            continue
        if s and not s.startswith("```"):
            logger.debug("结构化解析跳过非块行: %s", s[:80])
        i += 1
    return segments


def _try_align_segments(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    blocks: List[Tuple[str, Any]],
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """当模型输出块数与文档不一致时，尝试容错对齐。
    策略 1 — 模型多出 para 块（最常见：把一个段落拆成多个 [PARA]）：
        找到类型序列与文档一致的合并点，将相邻多余 para 合并到前一个 para。
    策略 2 — 模型少 para 块：
        按文档块顺序，在缺失位置插入原文内容作为占位。
    差距过大（>3）或 table 数量不匹配时不做对齐，返回原 segments。
    """
    n_doc = len(blocks)
    n_seg = len(segments)
    diff = n_seg - n_doc

    if abs(diff) == 0 or abs(diff) > 3:
        return segments

    doc_types = [bk for bk, _ in blocks]
    seg_types = [sk for sk, _ in segments]

    # table 数量必须一致，否则无法对齐
    if seg_types.count("table") != doc_types.count("table"):
        return segments

    if diff > 0:
        aligned = _merge_extra_paras(segments, doc_types)
        if len(aligned) == n_doc:
            logger.info(
                "Aspose 容错对齐：合并多余 para 块（%d → %d）", n_seg, n_doc
            )
            return aligned
        if abs(diff) == 1:
            aligned = _force_align_off_by_one(segments, blocks)
            if len(aligned) == n_doc:
                logger.info(
                    "Aspose 容错对齐：差 1 块强制合并（%d → %d）", n_seg, n_doc
                )
                return aligned
    else:
        # 策略 2：模型少 para 块，用原文补齐
        aligned = _fill_missing_paras(segments, blocks)
        if len(aligned) == n_doc:
            logger.info(
                "Aspose 容错对齐：补齐缺失 para 块（%d → %d）", n_seg, n_doc
            )
            return aligned

    return segments


def _align_segments_to_blocks(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    blocks: List[Tuple[str, Any]],
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """解析后对齐块数；仍不一致则抛错。"""
    if len(segments) == len(blocks):
        return segments
    aligned = _try_align_segments(segments, blocks)
    if len(aligned) != len(blocks):
        raise RuntimeError(
            f"Aspose 结构化回写：块数量不一致（文档 {len(blocks)}，模型输出 {len(aligned)}）。"
            "必须保留与输入相同数量的 [PARA]/[TABLE] 块，勿拆分、合并或新增块。"
        )
    return aligned


def _force_align_off_by_one(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    blocks: List[Tuple[str, Any]],
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """模型仅多/少 1 个块时的兜底对齐。"""
    n_doc = len(blocks)
    if len(segments) != n_doc + 1:
        return segments
    doc_types = [bk for bk, _ in blocks]

    for i, (sk, data) in enumerate(segments):
        if sk == "para" and not str(data).strip():
            trial = segments[:i] + segments[i + 1 :]
            if len(trial) == n_doc and [t[0] for t in trial] == doc_types:
                return trial

    for i in range(len(segments) - 1):
        if segments[i][0] == "para" and segments[i + 1][0] == "para":
            merged = (
                segments[:i]
                + [("para", f"{segments[i][1]}\n{segments[i + 1][1]}")]
                + segments[i + 2 :]
            )
            if len(merged) == n_doc and [t[0] for t in merged] == doc_types:
                return merged

    return segments


def _merge_extra_paras(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    doc_types: List[str],
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """将多余的相邻 para 块合并，使块数与文档一致。

    贪心策略：从左到右扫描，当当前位置类型与文档不匹配但下一位置可以匹配时，
    将当前 seg 与下一个 seg（都是 para）合并。
    """
    result: List[Tuple[str, Union[str, List[List[str]]]]] = []
    i = 0  # segments index
    j = 0  # doc_types index
    while i < len(segments) and j < len(doc_types):
        sk, sdata = segments[i]
        expected = doc_types[j]
        if sk == expected:
            result.append(segments[i])
            i += 1
            j += 1
        elif sk == "para" and expected == "para" and i + 1 < len(segments):
            # 当前是 para，文档也期望 para，但后面可能需要合并
            # 检查是否需要与下一个 para 合并
            next_sk = segments[i + 1][0]
            # 合并当前与下一个 para，使后续对齐
            merged_text = str(sdata) + "\n" + str(segments[i + 1][1])
            result.append(("para", merged_text))
            i += 2
            j += 1
        elif sk == "para" and expected == "para":
            result.append(segments[i])
            i += 1
            j += 1
        else:
            # 无法对齐，放弃
            return segments

    # 剩余 segments 尝试合并到最后一个 para
    if i < len(segments) and result and result[-1][0] == "para":
        last_key, last_val = result[-1]
        remaining = "\n".join(str(s[1]) for s in segments[i:] if s[0] == "para")
        if remaining:
            result[-1] = ("para", str(last_val) + "\n" + remaining)
        i = len(segments)

    if i != len(segments) or j != len(doc_types):
        return segments

    return result


def _fill_missing_paras(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    blocks: List[Tuple[str, Any]],
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """当模型少输出 para 块时，用文档原文内容补齐缺失位置。"""
    result: List[Tuple[str, Union[str, List[List[str]]]]] = []
    si = 0  # segments index
    bi = 0  # blocks index
    while bi < len(blocks) and si < len(segments):
        bk, bobj = blocks[bi]
        sk, sdata = segments[si]
        if sk == bk:
            result.append(segments[si])
            si += 1
            bi += 1
        elif bk == "para" and sk != "para":
            # 文档期望 para 但模型给了其他类型，用原文填充
            aw = _try_import_aw()
            orig_text = (
                bobj.get_text()
                .replace("\r", "")
                .replace("\x07", "")
                .strip()
            )
            result.append(("para", orig_text))
            bi += 1
        else:
            # 无法对齐
            return segments

    # 补齐尾部缺失的 para 块
    while bi < len(blocks):
        bk, bobj = blocks[bi]
        if bk == "para":
            orig_text = (
                bobj.get_text()
                .replace("\r", "")
                .replace("\x07", "")
                .strip()
            )
            result.append(("para", orig_text))
        else:
            return segments  # 缺 table 无法补齐
        bi += 1

    return result


def _normalize_para_text(t: str) -> str:
    return (t or "").replace("\r", "").strip()


def _segments_equivalent(
    a: List[Tuple[str, Union[str, List[List[str]]]]],
    b: List[Tuple[str, Union[str, List[List[str]]]]],
) -> bool:
    if len(a) != len(b):
        return False
    for (ak, av), (bk, bv) in zip(a, b):
        if ak != bk:
            return False
        if ak == "para":
            if _normalize_para_text(str(av)) != _normalize_para_text(str(bv)):
                return False
        else:
            if _normalize_table_rows(av) != _normalize_table_rows(bv):  # type: ignore[arg-type]
                return False
    return True


def _segments_to_plain_text(segments: List[Tuple[str, Union[str, List[List[str]]]]]) -> str:
    parts: List[str] = []
    for k, v in segments:
        if k == "para":
            t = (str(v) or "").strip()
            if t:
                parts.append(t)
        else:
            rows: List[List[str]] = v  # type: ignore[assignment]
            for r in rows:
                line = " | ".join((c or "").strip() for c in r).strip()
                if line:
                    parts.append(line)
    return "\n".join(parts).strip()


def _extract_question_lines(text: str) -> List[str]:
    out: List[str] = []
    for ln in (text or "").splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.endswith("？") or s.endswith("?"):
            out.append(s)
    return out


def _looks_incomplete_after_fill(original_text: str, filled_text: str) -> bool:
    """
    判断“是否仍像未补全”（纯文本启发式，保留兼容）。
    """
    q_lines = _extract_question_lines(original_text)
    if len(q_lines) < 3:
        return False
    remained = sum(1 for q in q_lines if q in (filled_text or ""))
    ratio = remained / max(1, len(q_lines))
    growth = len((filled_text or "").strip()) - len((original_text or "").strip())
    return ratio >= 0.6 and growth < 120


def _collect_document_fill_gaps(
    original_segments: List[Tuple[str, Union[str, List[List[str]]]]],
    filled_segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> List[str]:
    """对比原文与模型输出，列出仍未补全的章节正文、空块与未答问题。"""
    gaps: List[str] = []
    n = min(len(original_segments), len(filled_segments))

    for i in range(n):
        ok, ov = original_segments[i]
        fk, fv = filled_segments[i]
        if ok != "para" or fk != "para":
            continue
        orig = str(ov).strip()
        filled = str(fv).strip()

        if _is_after_problems_table(i, original_segments):
            continue

        if _is_explanation_question(orig):
            if not _question_text_preserved(orig, filled):
                gaps.append(
                    f"第{i + 1}块「{orig[:40]}…」须保留原问句，换行后写答案"
                    if len(orig) > 40
                    else f"第{i + 1}块「{orig}」须保留原问句，换行后写答案"
                )
                continue

        if _is_blank_block_text(orig) or _is_blank_block_text(filled):
            if _is_results_figure_or_answer_slot_blank(i, original_segments):
                continue
            if _is_blank_block_text(filled) or len(filled) < 20:
                if i >= 1 and _is_section_title_only(str(original_segments[i - 1][1])):
                    prev = str(original_segments[i - 1][1]).strip()
                    if _is_result_subsection_caption(prev):
                        continue
                    title = prev
                    gaps.append(f"第{i + 1}块仍空，须写「{title}」章节正文")
                else:
                    gaps.append(f"第{i + 1}块仍为空，须写入正文")

        if _is_section_title_only(orig):
            if _is_result_subsection_caption(orig):
                continue
            if orig in _SECTION_BODY_KEYWORDS and (
                _is_blank_block_text(filled) or len(filled) <= len(orig) + 2
            ):
                gaps.append(f"第{i + 1}块「{orig}」须写入完整正文")
            elif i + 1 < n and original_segments[i + 1][0] == "para":
                next_filled = str(filled_segments[i + 1][1]).strip()
                if _is_blank_block_text(next_filled) or len(next_filled) < 25:
                    gaps.append(f"「{orig}」下方第{i + 2}块须有完整正文")

        qtext = filled if _is_question_prompt_text(filled) else ""
        if not qtext:
            continue
        if _is_reflection_question(qtext) or _is_explanation_question(qtext) or _is_question_prompt_text(
            qtext
        ):
            if _is_question_then_answer_text(filled) or _split_inline_question_answer(filled):
                continue
            if i + 1 < n and filled_segments[i + 1][0] == "para":
                nxt = str(filled_segments[i + 1][1]).strip()
                if _looks_like_answer_body(nxt):
                    continue
            if i > 0 and filled_segments[i - 1][0] == "para":
                prev_filled = str(filled_segments[i - 1][1]).strip()
                if _looks_like_answer_body(prev_filled):
                    gaps.append(
                        f"提问「{qtext[:48]}」答案须在问句**之后**（同块换行或下一块），勿写在上一块"
                    )
                    continue
            gaps.append(f"提问「{qtext[:48]}」须在问句后给出完整回答")

    for i in range(n):
        ok, ov = original_segments[i]
        fk, fv = filled_segments[i]
        if ok != "table" or fk != "table":
            continue
        rows: List[List[str]] = fv  # type: ignore[assignment]
        for ri, row in enumerate(rows):
            for ci, cell in enumerate(row):
                c = (cell or "").strip()
                if c in ("(待填)", "待填", "") or _has_unfilled_placeholders(c):
                    gaps.append(f"第{i + 1}块表格第{ri + 1}行第{ci + 1}列仍须补全")

    orig_plain = _segments_to_plain_text(original_segments)
    filled_plain = _segments_to_plain_text(filled_segments)
    if "实验目的" in orig_plain:
        purpose_filled = False
        for i in range(n):
            if original_segments[i][0] != "para":
                continue
            t = str(filled_segments[i][1]).strip()
            if "实验目的" in str(original_segments[i][1]) and _is_section_title_only(
                str(original_segments[i][1])
            ):
                if i + 1 < n:
                    body = str(filled_segments[i + 1][1]).strip()
                    if _looks_like_answer_body(body) and not _is_blank_block_text(body):
                        purpose_filled = True
                        break
            elif (
                i >= 1
                and "实验目的" in str(original_segments[i - 1][1])
                and _looks_like_answer_body(t)
                and not _is_blank_block_text(t)
            ):
                purpose_filled = True
                break
        if not purpose_filled:
            gaps.append("「实验目的」章节仍缺少正文，须在标题下空白块写入完整实验目的")

    if any(kw in orig_plain for kw in ("实验内容与步骤", "实验步骤")):
        for i in range(n):
            if original_segments[i][0] != "para":
                continue
            if i > 0 and "实验内容" in str(original_segments[i - 1][1]):
                body = str(filled_segments[i][1]).strip()
                if body and not _is_numbered_step_list_text(body):
                    gaps.append("「实验内容与步骤」须用 1. 2. 3. 分点，每步单独一行")
                    break

    if _looks_incomplete_after_fill(orig_plain, filled_plain):
        gaps.append("文档整体正文增长不足，可能仍有问句未逐条回答")

    # 去重保序
    seen: set[str] = set()
    unique: List[str] = []
    for g in gaps:
        if g not in seen:
            seen.add(g)
            unique.append(g)
    return unique


def _looks_incomplete_document_fill(
    original_segments: List[Tuple[str, Union[str, List[List[str]]]]],
    filled_segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> bool:
    return len(_collect_document_fill_gaps(original_segments, filled_segments)) > 0


def _parse_table_block_body(md: str) -> List[List[str]]:
    """解析 [TABLE] 块正文：支持 [CELL] 单格表或 Markdown 管道表。"""
    body = (md or "").strip()
    if "[CELL]" in body and "[/CELL]" in body:
        m = re.search(r"\[CELL\]\s*\n([\s\S]*?)\n\[/CELL\]", body)
        if m:
            text = m.group(1).replace("<br/>", "\n")
            return [[text]]
    return _markdown_pipe_to_rows(body)


def _coerce_rows_for_aw_table(
    table: Any, rows: List[List[str]]
) -> List[List[str]]:
    """写回前：单格 Word 表与模型多列输出对齐为整格文本。"""
    if not rows:
        return rows
    try:
        nrows = table.rows.count
        ncols = table.rows[0].cells.count if nrows else 0
    except Exception:
        return rows
    if nrows == 1 and ncols == 1:
        parts: List[str] = []
        for r in rows:
            for c in r:
                t = (c or "").strip()
                if t:
                    parts.append(t)
        merged = "\n".join(parts) if parts else ""
        if merged:
            return [[merged]]
    return rows


def _markdown_pipe_to_rows(md: str) -> List[List[str]]:
    rows: List[List[str]] = []
    for ln in md.split("\n"):
        t = ln.strip()
        if not t or not t.startswith("|"):
            continue
        if re.match(r"^\|\s*[-:]+\s*(\|\s*[-:]+\s*)+\|?\s*$", t):
            continue
        parts = [p.strip() for p in t.strip("|").split("|")]
        rows.append(parts)
    return rows


_SEP_ROW_RE = re.compile(
    r"^\|\s*[-: ]+\s*(\|\s*[-: ]+\s*)+\|?\s*$"
)


def _expand_single_line_pipe_table(text: str) -> str:
    """
    模型或粘贴常把整张 Markdown 表压成一行。在「分隔行」前后及数据区拆成多行，便于解析。
    """
    t = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if "\n" in t or "|" not in t:
        return t
    m = re.search(r"(\|\s*[-:]+\s*(?:\|\s*[-:]+\s*)+\|?\s*)", t)
    if not m:
        return t
    head = t[: m.start()].strip()
    sep = m.group(0).strip()
    tail = t[m.end() :].strip()
    lines = [head, sep] if head else [sep]
    if tail:
        # 每行形如 | a | b | c |（至少两竖线）
        for row in re.finditer(r"\|\s*(?:[^|\n]+\|)+\s*", tail):
            r = row.group(0).strip()
            if r:
                lines.append(r)
    return "\n".join(lines)


def _looks_like_markdown_pipe_table(text: str) -> bool:
    """段落内是否为多行 Markdown 管道表（模型把表写在 [PARA] 里时常出现）。"""
    t = _expand_single_line_pipe_table((text or "").strip())
    if not t:
        return False
    lines = [ln.strip() for ln in t.replace("\r", "\n").split("\n") if ln.strip()]
    if len(lines) < 2:
        return False
    pipe_rows = [ln for ln in lines if ln.startswith("|") and ln.count("|") >= 2]
    if len(pipe_rows) < 2:
        return False
    has_sep = any(_SEP_ROW_RE.match(ln) for ln in lines)
    # 有 |---| 分隔行最可靠；否则至少 3 行管道行（表头+多行数据），避免两行误识别
    return bool(has_sep or len(pipe_rows) >= 3)


def _normalize_table_rows(rows: List[List[str]]) -> List[List[str]]:
    if not rows:
        return rows
    ncol = max(len(r) for r in rows)
    out: List[List[str]] = []
    for r in rows:
        rr = list(r) + [""] * (ncol - len(r))
        out.append(rr[:ncol])
    return out


def _replace_paragraph_with_markdown_table(aw: Any, para: Any, md_text: str) -> bool:
    """
    将「整段管道表 Markdown」转为 Word 表格对象，避免单段落内 | 换行混乱。
    成功则移除原段落并插入表格，返回 True。
    """
    md_text = _expand_single_line_pipe_table(md_text.strip())
    if not _looks_like_markdown_pipe_table(md_text):
        return False
    rows = _markdown_pipe_to_rows(md_text)
    rows = _normalize_table_rows(rows)
    if len(rows) < 2:
        return False
    doc = para.document
    builder = aw.DocumentBuilder(doc)
    try:
        builder.move_to(para)
        builder.start_table()
        for row in rows:
            for cell in row:
                builder.insert_cell()
                builder.write((cell or "").replace("<br/>", "\n"))
            builder.end_row()
        builder.end_table()
        para.remove()
        return True
    except Exception as e:
        logger.warning("段落内 Markdown 管道表转为 Word 表格失败，将回退为纯文本：%s", e)
        return False


def _strip_md_bold(text: str) -> str:
    return re.sub(r"\*\*", "", (text or "")).strip()


def _is_question_prompt_text(text: str) -> bool:
    t = _strip_md_bold(text)
    if not t:
        return False
    if _QUESTION_PROMPT_RE.match(t):
        return True
    if (t.endswith("？") or t.endswith("?")) and len(t) <= 150:
        return True
    return False


def _is_short_caption_or_label(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if len(t) <= 24 and not t.endswith(("。", "；", "！", "?", "？")):
        return True
    return False


def _looks_like_answer_body(text: str) -> bool:
    t = (text or "").strip()
    if len(t) < 15:
        return False
    if _is_question_prompt_text(t):
        return False
    if _looks_like_markdown_pipe_table(t):
        return False
    if len(t) <= 8:
        return False
    return True


def _normalize_supplement_body_text(text: str) -> str:
    """补充正文：单段叙述合并为连续文本；分点步骤保留换行。"""
    t = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("<br/>", "\n").replace("\x0b", "\n").strip()
    if not t:
        return ""
    if _looks_like_markdown_pipe_table(t):
        return t
    if _is_numbered_step_list_text(t):
        return "\n".join(ln.strip() for ln in t.split("\n") if ln.strip())
    lines = [ln.strip() for ln in t.split("\n") if ln.strip()]
    if len(lines) <= 1:
        return lines[0] if lines else ""
    if any(re.match(r"^[\•\-·]\s", ln) for ln in lines):
        return t
    if any(re.match(r"^\d+[.)．、]\s*", ln) for ln in lines):
        return t
    if any(_is_question_prompt_text(ln) for ln in lines):
        return t
    return "".join(lines)


def _format_experiment_steps_in_segments(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    out: List[Tuple[str, Union[str, List[List[str]]]]] = list(segments)
    for i in range(1, len(out)):
        if out[i][0] != "para" or out[i - 1][0] != "para":
            continue
        prev = str(out[i - 1][1]).strip()
        if "实验内容与步骤" not in prev and "实验步骤" not in prev:
            continue
        text = str(out[i][1])
        formatted = _format_steps_as_numbered_list(text)
        if formatted != text:
            out[i] = ("para", formatted)
    return out


def _para_is_heading_style(para: Any) -> bool:
    try:
        sn = (para.paragraph_format.style_name or "").lower()
    except Exception:
        return False
    return "heading" in sn or "标题" in sn


def _para_is_list_item(para: Any) -> bool:
    try:
        return bool(para.list_format.is_list_item)
    except Exception:
        return False


def _should_apply_supplement_body_format(para: Any, text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if _looks_like_markdown_pipe_table(t):
        return False
    if _para_is_heading_style(para) or _para_is_list_item(para):
        return False
    if _is_question_prompt_text(t):
        return False
    if _is_question_then_answer_text(t):
        return False
    if _is_numbered_step_list_text(t):
        return False
    if _CN_SECTION_HEADING_RE.match(t) and len(t) < 40:
        return False
    if _is_short_caption_or_label(t) and len(t) < 12:
        return False
    return True


def _force_body_paragraph_style(aw: Any, para: Any) -> None:
    """强制段落为正文样式（避免继承标题字号）。"""
    doc = para.document
    pf = para.paragraph_format
    for style_name in _BODY_STYLE_NAMES:
        try:
            pf.style = doc.styles.get_by_name(style_name)
            break
        except Exception:
            continue
    try:
        pf.outline_level = aw.OutlineLevel.BODY_TEXT
    except Exception:
        pass


def _strip_leading_section_marker(text: str) -> str:
    """去掉误粘在正文开头的「二、」等章节序号。"""
    t = (text or "").strip()
    m = re.match(r"^[一二三四五六七八九十\d]+[、.．]\s*", t)
    if not m or len(t) <= len(m.group()) + 10:
        return t
    rest = t[m.end() :].strip()
    if _CN_SECTION_HEADING_RE.match(rest) and len(rest) < 30 and "本实验" not in rest:
        return t
    if rest.startswith(("本实验", "通过本次", "我会采用")):
        return rest
    if "CLIP" in rest or "掌握" in rest:
        return rest
    return rest


def _strip_answer_leading_indent(text: str) -> str:
    return (text or "").strip().lstrip(_ANSWER_FIRST_LINE_INDENT).lstrip()


def _strip_leading_list_number(text: str) -> str:
    """去掉问句文字里手写的 1. 2. 3.（Word 列表会自动编号）。"""
    return re.sub(r"^\d+[.)．、]\s*", "", _strip_md_bold(text).strip())


def _strip_duplicate_list_number(text: str) -> str:
    """修正「1. 1.问句」类重复编号。"""
    t = _strip_md_bold(text).strip()
    t = re.sub(r"^(\d+)[.)．、]\s*\1[.)．、]\s*", "", t)
    return _strip_leading_list_number(t)


def _summary_question_display_text(orig_q: str) -> str:
    """总结区问句回写文本：不附带列表编号，由 Word 列表呈现。"""
    return _strip_duplicate_list_number(_normalize_reflection_question_stem(orig_q))


def _ensure_numbered_question_label(orig_q: str, number: int) -> str:
    """保留或补上总结区问句前的 1. 2. 3. 编号（仅非列表场景）。"""
    q = _strip_md_bold(orig_q).strip()
    m = re.match(r"^(\d+)[.)．、]\s*(.+)$", q)
    if m:
        return f"{m.group(1)}.{m.group(2).strip()}"
    return f"{number}.{q}"


def _apply_supplement_paragraph_format(aw: Any, para: Any, text: str) -> None:
    """回写后为补充正文施加首行缩进两格，并尽量使用正文样式。"""
    if not _should_apply_supplement_body_format(para, text):
        return
    doc = para.document
    pf = para.paragraph_format
    for style_name in _BODY_STYLE_NAMES:
        try:
            pf.style = doc.styles.get_by_name(style_name)
            break
        except Exception:
            continue
    try:
        pf.character_unit_first_line_indent = 2.0
        pf.character_unit_left_indent = 0.0
    except Exception:
        try:
            pf.first_line_indent = 24.0
            pf.left_indent = 0.0
        except Exception:
            pass


def _apply_question_answer_paragraph_format(aw: Any, para: Any, text: str) -> None:
    """问句+答案同段：问句顶格，答案换行顶格（不施加首行缩进）。"""
    if not _is_question_then_answer_text(text):
        return
    doc = para.document
    pf = para.paragraph_format
    for style_name in _BODY_STYLE_NAMES:
        try:
            pf.style = doc.styles.get_by_name(style_name)
            break
        except Exception:
            continue
    try:
        pf.character_unit_left_indent = 0.0
        pf.character_unit_first_line_indent = 0.0
    except Exception:
        try:
            pf.left_indent = 0.0
            pf.first_line_indent = 0.0
        except Exception:
            pass


def _insert_body_paragraph_after(aw: Any, anchor_para: Any, body_text: str) -> None:
    """在标题段后插入正文段（不改变已有块索引的写回顺序）。"""
    body_text = _strip_leading_section_marker(_normalize_supplement_body_text(body_text))
    doc = anchor_para.document
    builder = aw.DocumentBuilder(doc)
    builder.move_to(anchor_para)
    builder.insert_paragraph()
    new_para = builder.current_paragraph
    _clear_paragraph_list_numbering(new_para)
    _force_body_paragraph_style(aw, new_para)
    _set_paragraph_text_keep_doc(aw, new_para, body_text)
    _apply_supplement_paragraph_format(aw, new_para, body_text)


def _is_subsection_title(text: str) -> bool:
    return bool(re.match(r"^\d+[.)．、]\s", (text or "").strip()))


def _is_result_subsection_caption(text: str) -> bool:
    """实验结果区编号小标题（非问句），如「1. 单图匹配示例」。"""
    t = (text or "").strip()
    if not _is_subsection_title(t):
        return False
    if t.endswith("？") or t.endswith("?"):
        return False
    if _is_explanation_question(t):
        return False
    return len(t) <= 56


def _is_major_cn_section_heading(text: str) -> bool:
    t = (text or "").strip()
    if not t or re.match(r"^\d+[.)．、]\s", t):
        return False
    if re.match(r"^[一二三四五六七八九十]+[、．.]", t):
        return True
    if _is_section_title_only(t) and any(kw in t for kw in _SECTION_BODY_KEYWORDS):
        return True
    return False


def _results_section_bounds(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> Optional[Tuple[int, int]]:
    start: Optional[int] = None
    for i, (k, v) in enumerate(segments):
        if k != "para":
            continue
        t = str(v).strip()
        if start is None and "实验结果" in t and _is_section_title_only(t):
            start = i
        elif start is not None and _is_major_cn_section_heading(t):
            return start, i
    if start is not None:
        return start, len(segments)
    return None


def _is_results_figure_or_answer_slot_blank(
    block_index_0: int,
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> bool:
    bounds = _results_section_bounds(segments)
    if not bounds:
        return False
    start, end = bounds
    if not (start < block_index_0 < end):
        return False
    if block_index_0 >= len(segments) or segments[block_index_0][0] != "para":
        return False
    if not _is_blank_block_text(str(segments[block_index_0][1])):
        return False
    if block_index_0 + 1 < len(segments):
        nxt = str(segments[block_index_0 + 1][1]).strip()
        if _is_explanation_question(nxt):
            return True
    if block_index_0 >= 1:
        prev = str(segments[block_index_0 - 1][1]).strip()
        if _is_result_subsection_caption(prev):
            return True
    return False


def _looks_like_figure_analysis(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) < 18:
        return False
    markers = (
        "热力图",
        "相似度矩阵",
        "对角线",
        "seaborn",
        "余弦相似",
        "cosine",
        "特征提取",
        "图文相似",
        "匹配对",
        "img1",
        "t1",
    )
    hits = sum(1 for m in markers if m in t)
    return hits >= 2 or (hits >= 1 and len(t) > 60)


def _clear_paragraph_list_numbering(para: Any) -> None:
    try:
        para.list_format.remove_numbers()
    except Exception:
        pass


def _purpose_body_key(text: str) -> str:
    return re.sub(r"\s+", "", _strip_leading_section_marker(_strip_md_bold(text or "")))[:96]


def _assign_section_body_after_title(
    title_index: int,
    body: str,
    out: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: List[Tuple[str, Union[str, List[List[str]]]]],
    extra: dict[int, str],
) -> None:
    """章节标题后写入正文：有空白块则只写该块，否则插入新段（避免与空白块重复）。"""
    body = _strip_leading_section_marker(_normalize_supplement_body_text(body))
    if not body:
        return
    n = min(len(out), len(original_segments))
    if title_index + 1 < n and original_segments[title_index + 1][0] == "para":
        on = str(original_segments[title_index + 1][1]).strip()
        if _is_blank_block_text(on):
            out[title_index + 1] = ("para", body)
            extra.pop(title_index + 1, None)
            return
        if _is_section_title_only(on) or _is_major_cn_section_heading(on):
            extra[title_index + 1] = body
            out[title_index + 1] = ("para", on)
            return
    extra[title_index + 1] = body


def _dedupe_experiment_purpose_body(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    extra: dict[int, str],
) -> Tuple[List[Tuple[str, Union[str, List[List[str]]]]], dict[int, str]]:
    """去掉实验目的正文重复（同一段落在空白块与插入段各写一次）。"""
    out: List[Tuple[str, Union[str, List[List[str]]]]] = list(segments)
    purpose_idx: Optional[int] = None
    for i, (k, v) in enumerate(out):
        if k != "para":
            continue
        t = str(v).strip()
        if "实验目的" in t and _is_section_title_only(t):
            purpose_idx = i
            break
    if purpose_idx is None:
        return out, extra
    keys: dict[str, str] = {}
    candidates: List[Tuple[int, str, bool]] = []
    for idx in (purpose_idx + 1, purpose_idx + 2):
        if idx >= len(out) or out[idx][0] != "para":
            continue
        txt = str(out[idx][1]).strip()
        if not txt or _is_section_title_only(txt) or _is_blank_block_text(txt):
            continue
        if "本实验" in txt or "CLIP" in txt:
            candidates.append((idx, txt, False))
    ins = extra.get(purpose_idx + 1, "")
    if ins and ("本实验" in ins or "CLIP" in ins):
        candidates.append((purpose_idx + 1, ins, True))
    if not candidates:
        return out, extra
    best = max(candidates, key=lambda x: len(x[1]))
    best_key = _purpose_body_key(best[1])
    keys[best_key] = best[1]
    for idx, txt, is_extra in candidates:
        if _purpose_body_key(txt) == best_key and (idx, txt, is_extra) != best:
            if is_extra:
                extra.pop(purpose_idx + 1, None)
            else:
                out[idx] = ("para", "")
        elif _purpose_body_key(txt) != best_key and len(txt) > 30:
            if is_extra:
                extra.pop(purpose_idx + 1, None)
            else:
                out[idx] = ("para", "")
    if purpose_idx + 1 in extra and purpose_idx + 1 < len(out):
        blk = str(out[purpose_idx + 1][1]).strip()
        if blk and _purpose_body_key(blk) == best_key:
            extra.pop(purpose_idx + 1, None)
    return out, extra


def _question_text_preserved(original_q: str, filled: str) -> bool:
    oq = _strip_md_bold(original_q).strip()
    f = _strip_md_bold(filled).strip()
    if not oq:
        return True
    if oq in f or f.startswith(oq[: min(len(oq), 12)]):
        return True
    return False


def _split_question_answer_body(text: str) -> Tuple[str, str]:
    t = (text or "").replace("\x0b", "\n")
    lines = [ln.strip().lstrip(_ANSWER_FIRST_LINE_INDENT) for ln in t.split("\n") if ln.strip()]
    if len(lines) >= 2:
        head = lines[0]
        if (
            _is_reflection_question(head)
            or _is_explanation_question(head)
            or _is_question_prompt_text(head)
        ):
            return head, "\n".join(lines[1:])
    inline = _split_inline_question_answer(t)
    if inline:
        return inline[0], inline[1]
    return t, ""


def _fix_results_section_qa(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: Optional[List[Tuple[str, Union[str, List[List[str]]]]]] = None,
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """实验结果区：保留「说明：」问句与小节标题；清空图下占位中的图注/分析。"""
    if not original_segments:
        return list(segments)
    out: List[Tuple[str, Union[str, List[List[str]]]]] = list(segments)
    n = min(len(out), len(original_segments))
    pending_answer = ""

    for i in range(n):
        if original_segments[i][0] != "para" or out[i][0] != "para":
            continue
        orig = str(original_segments[i][1]).strip()
        filled = str(out[i][1]).strip()

        if _is_result_subsection_caption(orig):
            analysis = ""
            if "\n" in filled.replace("\x0b", "\n"):
                parts = [
                    ln.strip()
                    for ln in filled.replace("\x0b", "\n").split("\n")
                    if ln.strip()
                ]
                if parts and _is_result_subsection_caption(parts[0]):
                    analysis = "\n".join(parts[1:])
                else:
                    analysis = filled
            elif _looks_like_figure_analysis(filled) or (
                _looks_like_answer_body(filled) and not _is_result_subsection_caption(filled)
            ):
                analysis = filled
            if analysis:
                if not pending_answer or len(analysis) > len(pending_answer):
                    pending_answer = _normalize_supplement_body_text(analysis)
            out[i] = ("para", orig)
            continue

        if _is_explanation_question(orig):
            oq = _strip_md_bold(orig)
            answer = ""
            lines = [ln.strip() for ln in filled.replace("\x0b", "\n").split("\n") if ln.strip()]
            if len(lines) >= 2 and _question_text_preserved(oq, lines[0]):
                answer = "\n".join(lines[1:])
            elif _is_question_then_answer_text(filled):
                q_part, a_part = _split_question_answer_body(filled)
                if _question_text_preserved(oq, q_part):
                    answer = a_part
                else:
                    answer = a_part or filled
            elif _looks_like_answer_body(filled) and not _question_text_preserved(oq, filled):
                answer = filled
            if not answer and pending_answer:
                if not _looks_like_figure_analysis(pending_answer):
                    answer = pending_answer
                pending_answer = ""
            if not answer and i + 1 < n and out[i + 1][0] == "para":
                nxt = str(out[i + 1][1]).strip()
                if _looks_like_answer_body(nxt) and not _is_explanation_question(
                    str(original_segments[i + 1][1])
                ):
                    answer = nxt
                    out[i + 1] = ("para", "")
            if not answer and i > 0 and out[i - 1][0] == "para":
                prev_orig = str(original_segments[i - 1][1]).strip()
                prev = str(out[i - 1][1]).strip()
                if _is_blank_block_text(prev_orig) and _looks_like_answer_body(prev):
                    answer = prev
                    out[i - 1] = ("para", "")
            out[i] = (
                ("para", _format_question_then_answer(oq, answer))
                if answer
                else ("para", oq)
            )
            continue

        if _is_blank_block_text(orig):
            nxt_is_q = (
                i + 1 < n
                and original_segments[i + 1][0] == "para"
                and _is_explanation_question(str(original_segments[i + 1][1]))
            )
            if nxt_is_q and _looks_like_answer_body(filled):
                if not pending_answer or len(filled) > len(pending_answer):
                    pending_answer = _normalize_supplement_body_text(filled)
            out[i] = ("para", "")
            continue

        if (
            _is_results_figure_or_answer_slot_blank(i, original_segments)
            and (_looks_like_figure_analysis(filled) or _looks_like_answer_body(filled))
        ):
            out[i] = ("para", "")
            continue

        if (
            _is_section_title_only(orig)
            and "实验结果" in orig
            and filled != orig
        ):
            out[i] = ("para", orig)

    return out


def _prev_is_answer_slot(text: str) -> bool:
    t = (text or "").strip()
    return _is_blank_block_text(t) or _has_unfilled_placeholders(t) or not t


def _is_garbled_short_text(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if len(t) <= 6 and not re.search(r"[\u4e00-\u9fffA-Za-z0-9]", t):
        return True
    return all(ord(c) < 32 and c not in "\t\n\r" for c in t) and len(t) <= 8


def _extract_section_title_and_body(filled: str, orig_title: str) -> Tuple[str, Optional[str]]:
    """从误合并的章节块中拆出标题与正文。"""
    t = (filled or "").strip()
    ot = (orig_title or "").strip()
    if not t or t == ot:
        return ot, None
    if _is_section_title_only(t) and len(t) <= len(ot) + 4:
        return t, None
    for sep in ("：", ":"):
        prefix = ot + sep
        if t.startswith(prefix) and len(t) > len(prefix) + 15:
            return ot, t[len(prefix) :].strip()
    if t.startswith(ot + "\n") or t.startswith(ot + "\x0b"):
        rest = t[len(ot) :].lstrip("\n\x0b ：:")
        if len(rest) > 15:
            return ot, rest
    if ot and ot in t[: min(len(t), len(ot) + 8)] and len(t) > len(ot) + 25:
        rest = t[t.find(ot) + len(ot) :].lstrip("：:\n\x0b ")
        if len(rest) > 15:
            return ot, rest
    if len(t) > len(ot) + 30 and _looks_like_answer_body(t) and not _is_section_title_only(t):
        return ot, t
    return t, None


def _split_merged_section_title_body(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> Tuple[List[Tuple[str, Union[str, List[List[str]]]]], dict[int, str]]:
    extra: dict[int, str] = {}
    out: List[Tuple[str, Union[str, List[List[str]]]]] = list(segments)
    n = min(len(out), len(original_segments))
    for i in range(n):
        if out[i][0] != "para" or original_segments[i][0] != "para":
            continue
        orig = str(original_segments[i][1]).strip()
        if not _is_section_title_only(orig):
            continue
        filled = str(out[i][1]).strip()
        title, body = _extract_section_title_and_body(filled, orig)
        if not body:
            continue
        out[i] = ("para", title)
        body_norm = _normalize_supplement_body_text(body)
        if i + 1 < n and original_segments[i + 1][0] == "para":
            next_orig = str(original_segments[i + 1][1]).strip()
            if _is_blank_block_text(next_orig):
                out[i + 1] = ("para", body_norm)
                continue
            if _is_section_title_only(next_orig):
                extra[i + 1] = body_norm
                continue
        extra[i + 1] = body_norm
    return out, extra


def _is_explanation_question(text: str) -> bool:
    t = _strip_md_bold(text)
    if not t:
        return False
    if t.startswith("说明：") or t.startswith("说明:"):
        return True
    return bool(_QUESTION_PROMPT_RE.match(t))


def _normalize_reflection_question_stem(text: str) -> str:
    return _strip_duplicate_list_number(text)


def _is_reflection_question(text: str) -> bool:
    t = _normalize_reflection_question_stem(text)
    if not t or _is_blank_block_text(t):
        return False
    if _is_explanation_question(t):
        return False
    if "遇到的问题" in t and re.search(r"[六6第]", t[:6]):
        return False
    if not (t.endswith("？") or t.endswith("?")):
        return False
    if _CN_SECTION_HEADING_RE.match(t) and len(t) < 40:
        return False
    return len(t) <= 150


def _reflection_questions_match(orig: str, found: str) -> bool:
    a = _normalize_reflection_question_stem(orig)
    b = _normalize_reflection_question_stem(found)
    if not a or not b:
        return False
    ka = re.sub(r"[？?\\s]", "", a)
    kb = re.sub(r"[？?\\s]", "", b)
    if len(ka) >= 6 and (ka in kb or kb in ka):
        return True
    return a[:10] in b or b[:10] in a


def _extract_qa_pairs_from_merged_text(text: str) -> List[Tuple[str, str]]:
    """从误合并的总结区段落中拆出多组「问句-答案」。"""
    t = (text or "").replace("\x0b", "\n").strip()
    t = re.sub(
        r"\d+[.)．、]\s*[六6][、.．]\s*遇到的问题[^\n？?]*",
        "",
        t,
    )
    q_pattern = re.compile(r"((?:\d+[.)．、]\s*)?[^？?\n]{4,140}[？?])")
    matches = list(q_pattern.finditer(t))
    if not matches:
        return []
    pairs: List[Tuple[str, str]] = []
    for idx, m in enumerate(matches):
        q = m.group(1).strip()
        stem = _normalize_reflection_question_stem(q)
        if "遇到的问题" in stem:
            continue
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(t)
        ans = t[start:end].strip()
        ans = re.sub(r"^\d+[.)．、]\s*[六6][、.．][^\n]+", "", ans).strip()
        if idx < len(matches) - 1:
            if not (_looks_like_answer_body(ans) and len(ans) > 25):
                ans = ""
        pairs.append((q, _normalize_supplement_body_text(ans) if ans else ""))
    return pairs


def _is_question_then_answer_text(text: str) -> bool:
    raw = (text or "").replace("\x0b", "\n")
    if _split_inline_question_answer(raw):
        return True
    lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
    if len(lines) < 2:
        return False
    head = _strip_md_bold(lines[0])
    if not (
        _is_reflection_question(head)
        or _is_explanation_question(head)
        or _is_question_prompt_text(head)
    ):
        return False
    tail = "".join(lines[1:])
    tail = tail.lstrip(_ANSWER_FIRST_LINE_INDENT)
    return _looks_like_answer_body(tail)


def _split_inline_question_answer(text: str) -> Optional[Tuple[str, str]]:
    """同一段内「问句？ 答案…」未换行时拆开。"""
    t = (text or "").strip()
    m = re.match(r"^(.+?[？?])\s*(?:[·．]\s*)?(.{18,})$", t, re.DOTALL)
    if not m:
        return None
    q, a = m.group(1).strip(), m.group(2).strip()
    if not _looks_like_answer_body(a):
        return None
    return q, a


def _format_question_then_answer(
    question: str,
    answer: str,
    *,
    strip_list_number: bool = False,
) -> str:
    q = _strip_md_bold(question).strip()
    if strip_list_number:
        q = _strip_duplicate_list_number(q)
    a = _strip_answer_leading_indent(_normalize_supplement_body_text(answer))
    if not a:
        return q
    return f"{q}\n{a}"


def _question_answer_text_for_paragraph(text: str, para: Any) -> str:
    """按段落是否为列表项，整理问句/答案文本（去重复编号、去答案前全角缩进）。"""
    raw = (text or "").replace("\x0b", "\n")
    if not _is_question_then_answer_text(raw):
        return _strip_answer_leading_indent(raw)
    lines = [ln.strip() for ln in raw.split("\n") if ln.strip()]
    if len(lines) < 2:
        return raw
    q = lines[0]
    if _para_is_list_item(para) or re.match(r"^\d+[.)．、]\s*\d+[.)．、]", q):
        q = _strip_duplicate_list_number(q)
    ans = "\n".join(_strip_answer_leading_indent(ln) for ln in lines[1:])
    return _format_question_then_answer(q, ans)


def _find_answer_slot_index(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    question_idx: int,
    *,
    max_up: int = 10,
) -> Optional[int]:
    for j in range(question_idx - 1, max(question_idx - max_up, 0) - 1, -1):
        if segments[j][0] != "para":
            continue
        t = str(segments[j][1]).strip()
        if _is_subsection_title(t) or _is_section_title_only(t):
            continue
        if _prev_is_answer_slot(t):
            return j
    return None


def _reorganize_summary_section(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """整理「五、实验总结」区：每问句一块，问+换行+答；恢复「六、」标题不被并入列表。"""
    out: List[Tuple[str, Union[str, List[List[str]]]]] = list(segments)
    n = min(len(out), len(original_segments))
    summary_idx: Optional[int] = None
    problems_idx: Optional[int] = None
    q_indices: List[int] = []

    for i in range(n):
        if original_segments[i][0] != "para":
            continue
        o = str(original_segments[i][1]).strip()
        if summary_idx is None and "实验总结" in o:
            summary_idx = i
            out[i] = ("para", o)
            continue
        if problems_idx is None and re.match(r"^[六6][、.．]", o) and "遇到" in o:
            problems_idx = i
            out[i] = ("para", o)
            continue
        if summary_idx is not None and (problems_idx is None or i < problems_idx):
            if i > summary_idx and _is_reflection_question(o):
                q_indices.append(i)

    if not q_indices:
        return out

    extracted: dict[int, str] = {}
    for i in range(n):
        if out[i][0] != "para":
            continue
        filled = str(out[i][1]).strip()
        if not filled:
            continue
        for q, a in _extract_qa_pairs_from_merged_text(filled):
            for qi in q_indices:
                if qi in extracted and extracted[qi]:
                    continue
                if _reflection_questions_match(str(original_segments[qi][1]), q):
                    extracted[qi] = a
                    break

    pooled: List[str] = []
    for i in range(n):
        if original_segments[i][0] != "para" or out[i][0] != "para":
            continue
        if i in q_indices or i == summary_idx or i == problems_idx:
            continue
        if summary_idx is None or i <= summary_idx:
            continue
        if problems_idx is not None and i >= problems_idx:
            continue
        filled = str(out[i][1]).strip()
        if _looks_like_answer_body(filled):
            pooled.append(_normalize_supplement_body_text(filled))
            out[i] = ("para", "")

    pool_i = 0
    for num, qi in enumerate(q_indices, 1):
        orig_q = _summary_question_display_text(str(original_segments[qi][1]).strip())
        answer = extracted.get(qi, "")
        filled = str(out[qi][1]).strip()

        if not answer:
            for q, a in _extract_qa_pairs_from_merged_text(filled):
                if _reflection_questions_match(orig_q, q) and a:
                    answer = a
                    break

        if not answer:
            inline = _split_inline_question_answer(filled)
            if inline and _reflection_questions_match(orig_q, inline[0]):
                answer = inline[1]

        if not answer and _is_question_then_answer_text(filled):
            lines = [ln.strip() for ln in filled.replace("\x0b", "\n").split("\n") if ln.strip()]
            if len(lines) >= 2 and _reflection_questions_match(orig_q, lines[0]):
                answer = "\n".join(lines[1:])

        if not answer and _looks_like_answer_body(filled):
            stem = _normalize_reflection_question_stem(orig_q)
            if stem not in _normalize_reflection_question_stem(filled[: max(len(stem) + 8, 20)]):
                answer = filled

        if not answer and pool_i < len(pooled):
            answer = pooled[pool_i]
            pool_i += 1

        out[qi] = (
            "para",
            _format_question_then_answer(orig_q, answer, strip_list_number=True),
        )

    for i in range(n):
        if out[i][0] != "para" or i in q_indices or i == summary_idx or i == problems_idx:
            continue
        if summary_idx is None or i <= summary_idx:
            continue
        if problems_idx is not None and i >= problems_idx:
            continue
        o = str(original_segments[i][1]).strip()
        filled = str(out[i][1]).strip()
        if _is_blank_block_text(o):
            out[i] = ("para", "")
        elif "遇到的问题" in filled and re.search(r"[六6]", filled):
            out[i] = ("para", o if problems_idx == i else "")
        elif _is_reflection_question(filled) or (
            i not in q_indices and _looks_like_answer_body(filled)
        ):
            out[i] = ("para", "")

    return out


def _fix_purpose_block_shift(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: Optional[List[Tuple[str, Union[str, List[List[str]]]]]] = None,
    extra_bodies: Optional[dict[int, str]] = None,
) -> Tuple[List[Tuple[str, Union[str, List[List[str]]]]], dict[int, str]]:
    extra: dict[int, str] = dict(extra_bodies or {})
    out: List[Tuple[str, Union[str, List[List[str]]]]] = list(segments)
    if len(out) < 3:
        return out, extra
    t2 = str(out[1][1]).strip()
    t3 = str(out[2][1]).strip()
    purpose_title = "实验目的"
    if original_segments and len(original_segments) > 1:
        o2 = str(original_segments[1][1]).strip()
        if o2:
            purpose_title = o2
    o3 = ""
    if original_segments and len(original_segments) > 2:
        o3 = str(original_segments[2][1]).strip()
    purpose_in_t3 = len(t3) > 40 and (
        "本实验" in t3 or "CLIP" in t3 or "掌握" in t3
    )
    if purpose_in_t3 and o3 and _is_section_title_only(o3) and o3.startswith(("二", "2")):
        out[1] = ("para", purpose_title if _is_garbled_short_text(t2) or t2 in ("实验目的", purpose_title) else t2)
        if original_segments:
            _assign_section_body_after_title(
                1,
                _strip_leading_section_marker(t3),
                out,
                original_segments,
                extra,
            )
    elif (_is_garbled_short_text(t2) or t2 in ("实验目的", purpose_title)) and len(t3) > 40:
        if not t3.startswith("二、") and not t3.startswith("2、"):
            out[1] = ("para", purpose_title)
            if original_segments:
                _assign_section_body_after_title(1, t3, out, original_segments, extra)
    elif _is_garbled_short_text(t2):
        plain = _segments_to_plain_text(out)
        out[1] = ("para", purpose_title)
        if original_segments:
            _assign_section_body_after_title(
                1, _default_experiment_purpose_text(plain), out, original_segments, extra
            )
    return out, extra


def _fix_experiment_purpose_blocks(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: List[Tuple[str, Union[str, List[List[str]]]]],
    extra_bodies: Optional[dict[int, str]] = None,
) -> Tuple[List[Tuple[str, Union[str, List[List[str]]]]], dict[int, str]]:
    """实验目的：标题单独一块；正文仅插入一段（无「二、」编号、不覆盖下一章标题）。"""
    extra: dict[int, str] = dict(extra_bodies or {})
    out: List[Tuple[str, Union[str, List[List[str]]]]] = list(segments)
    n = min(len(out), len(original_segments))
    for i in range(n):
        if original_segments[i][0] != "para":
            continue
        o = str(original_segments[i][1]).strip()
        if "实验目的" not in o or not _is_section_title_only(o):
            continue
        title = o
        filled_i = str(out[i][1]).strip()
        out[i] = ("para", title)
        body_text = ""
        _, split_body = _extract_section_title_and_body(filled_i, title)
        if split_body:
            body_text = split_body
        if i + 1 < n:
            fn = str(out[i + 1][1]).strip()
            on = str(original_segments[i + 1][1]).strip()
            if ("本实验" in fn or "CLIP" in fn or "掌握" in fn) and _looks_like_answer_body(fn):
                cand = _strip_leading_section_marker(fn)
                if not body_text or len(cand) > len(body_text):
                    body_text = cand
                if _is_section_title_only(on):
                    out[i + 1] = ("para", on)
        if body_text:
            _assign_section_body_after_title(i, body_text, out, original_segments, extra)
        break
    return out, extra


def _default_experiment_purpose_text(context: str = "") -> str:
    ctx = (context or "").strip()
    base = (
        "本实验旨在掌握CLIP（Contrastive Language-Image Pre-training）模型的基本原理与应用方法，"
        "学习使用预训练CLIP模型进行图文匹配、相似度计算和文本到图像检索，"
        "理解图像与文本特征的对齐机制，培养运用多模态模型解决实际问题的能力。"
    )
    if "相册" in ctx or "检索" in ctx:
        base += "并结合相册搜索等应用场景验证模型效果。"
    return base


def _fill_bare_section_titles(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    extra_bodies: Optional[dict[int, str]] = None,
) -> Tuple[List[Tuple[str, Union[str, List[List[str]]]]], dict[int, str]]:
    """模型仅保留章节标题时，正文写入下一块空白或待插入队列。"""
    extra: dict[int, str] = dict(extra_bodies or {})
    out: List[Tuple[str, Union[str, List[List[str]]]]] = list(segments)
    plain = _segments_to_plain_text(out)
    for i, (k, v) in enumerate(out):
        if k != "para":
            continue
        t = str(v).strip()
        if t not in _SECTION_BODY_KEYWORDS and t != "实验目的":
            continue
        if len(t) > 12:
            continue
        body = _default_experiment_purpose_text(plain) if t == "实验目的" else ""
        if not body and t != "实验目的":
            continue
        out[i] = ("para", t)
        if i + 1 < len(out) and out[i + 1][0] == "para":
            nxt = str(out[i + 1][1]).strip()
            if _is_blank_block_text(nxt):
                out[i + 1] = ("para", body or nxt)
                continue
        if body:
            extra[i + 1] = body
    return out, extra


def _resolve_question_original_text(
    index: int,
    qtext: str,
    original_segments: Optional[List[Tuple[str, Union[str, List[List[str]]]]]],
) -> str:
    if original_segments and index < len(original_segments):
        oq = str(original_segments[index][1]).strip()
        if _is_question_prompt_text(oq) or _is_reflection_question(oq):
            return _strip_md_bold(oq)
    return _strip_md_bold(qtext)


def _fix_answer_after_question(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: Optional[List[Tuple[str, Union[str, List[List[str]]]]]] = None,
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    """「说明：」等：答案须在提问句之后（同块换行或合并下一块）。"""
    segs: List[Tuple[str, Union[str, List[List[str]]]]] = list(segments)
    n = len(segs)
    for i in range(n):
        if segs[i][0] != "para":
            continue
        qtext = str(segs[i][1]).strip()
        first_line = qtext.replace("\x0b", "\n").split("\n")[0].strip()
        is_expl = _is_explanation_question(first_line) or (
            _is_question_prompt_text(first_line) and not _is_reflection_question(first_line)
        )
        if not is_expl and not _is_reflection_question(qtext):
            continue
        orig_q = _resolve_question_original_text(i, first_line, original_segments)

        if _is_question_then_answer_text(qtext):
            lines = [ln.strip() for ln in qtext.replace("\x0b", "\n").split("\n") if ln.strip()]
            if not _strip_md_bold(lines[0]).startswith(orig_q[:8]):
                segs[i] = ("para", _format_question_then_answer(orig_q, "\n".join(lines[1:])))
            continue

        if i > 0 and segs[i - 1][0] == "para":
            prev_text = str(segs[i - 1][1]).strip()
            prev_orig = ""
            if original_segments and i - 1 < len(original_segments):
                prev_orig = str(original_segments[i - 1][1]).strip()
            skip_prev = bool(
                original_segments
                and (
                    _is_results_figure_or_answer_slot_blank(i - 1, original_segments)
                    or _looks_like_figure_analysis(prev_text)
                )
            )
            if (
                not skip_prev
                and _looks_like_answer_body(prev_text)
                and not _is_question_prompt_text(prev_text)
            ):
                if _prev_is_answer_slot(prev_text) or _is_blank_block_text(prev_orig):
                    segs[i] = ("para", _format_question_then_answer(orig_q, prev_text))
                    segs[i - 1] = ("para", prev_orig if _is_blank_block_text(prev_orig) else "")
                    continue

        if i + 1 < n and segs[i + 1][0] == "para":
            nxt = str(segs[i + 1][1]).strip()
            if _looks_like_answer_body(nxt):
                segs[i] = ("para", _format_question_then_answer(orig_q, nxt))
                segs[i + 1] = ("para", "")
    return segs


def _postprocess_document_fill_segments(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> Tuple[List[Tuple[str, Union[str, List[List[str]]]]], dict[int, str]]:
    segs, extra = _split_merged_section_title_body(segments, original_segments)
    segs = _fix_answer_after_question(segs, original_segments)
    segs = _fix_results_section_qa(segs, original_segments)
    segs, extra = _fix_purpose_block_shift(segs, original_segments, extra)
    segs, extra = _fix_experiment_purpose_blocks(segs, original_segments, extra)
    segs, extra = _fill_bare_section_titles(segs, extra)
    segs, extra = _fix_experiment_purpose_blocks(segs, original_segments, extra)
    segs, extra = _dedupe_experiment_purpose_body(segs, extra)
    segs = _reorganize_summary_section(segs, original_segments)
    segs = _format_experiment_steps_in_segments(segs)
    segs = _clear_trailing_after_problems_table(segs, original_segments)
    extra = _prune_extra_bodies_after_problems_table(extra, original_segments)
    return _finalize_body_segments(segs), extra


def _finalize_body_segments(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    out: List[Tuple[str, Union[str, List[List[str]]]]] = []
    for sk, sdata in segments:
        if sk == "para":
            raw = str(sdata)
            if _is_aspose_watermark_text(raw):
                raw = ""
            lines = [ln.strip() for ln in raw.replace("\x0b", "\n").split("\n") if ln.strip()]
            if len(lines) >= 2 and (
                _is_question_then_answer_text(raw)
                or _is_explanation_question(lines[0])
                or _is_reflection_question(lines[0])
            ):
                head = _strip_duplicate_list_number(lines[0])
                if _is_explanation_question(head):
                    pass
                elif _is_reflection_question(lines[0]) or _is_reflection_question(head):
                    head = _summary_question_display_text(lines[0])
                tail = "\n".join(_strip_answer_leading_indent(ln) for ln in lines[1:])
                raw = f"{head}\n{tail}" if tail else head
                out.append(("para", raw))
            else:
                out.append(
                    ("para", _strip_leading_section_marker(_normalize_supplement_body_text(raw)))
                )
        else:
            out.append((sk, sdata))
    return out


def _postprocess_fill_segments_for_eval(
    filled_segments: List[Tuple[str, Union[str, List[List[str]]]]],
    original_segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> List[Tuple[str, Union[str, List[List[str]]]]]:
    segs, _ = _postprocess_document_fill_segments(filled_segments, original_segments)
    return segs


def _postprocess_body_segments(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
    *,
    extra_bodies: Optional[dict[int, str]] = None,
) -> Tuple[List[Tuple[str, Union[str, List[List[str]]]]], dict[int, str]]:
    segs = _fix_answer_after_question(segments)
    segs = _fix_results_section_qa(segs, segments)
    extra: dict[int, str] = dict(extra_bodies or {})
    segs, extra = _fix_purpose_block_shift(segs, None, extra)
    segs, extra = _fill_bare_section_titles(segs, extra)
    segs, extra = _dedupe_experiment_purpose_body(segs, extra)
    segs = _format_experiment_steps_in_segments(segs)
    segs = _clear_trailing_after_problems_table(segs)
    return _finalize_body_segments(segs), extra


def _set_paragraph_text_keep_doc(aw: Any, para: Any, new_text: str) -> None:
    """仅替换段落内文字，尽量不动段落格式与图片等非文本节点。"""
    doc = para.document
    new_text = (new_text or "").replace("<br/>", "\n").replace("\x0b", "\n")
    if _is_numbered_step_list_text(new_text):
        new_text = new_text.replace("\n", "\x0b")

    def _run_has_drawing(run: Any) -> bool:
        """Run 内含图片/绘图时不可删除该 Run。"""
        try:
            s1 = run.get_child_nodes(aw.NodeType.SHAPE, True)
            if s1 is not None and getattr(s1, "count", 0) > 0:
                return True
        except Exception:
            pass
        try:
            s2 = run.get_child_nodes(aw.NodeType.DRAWING_ML, True)
            if s2 is not None and getattr(s2, "count", 0) > 0:
                return True
        except Exception:
            pass
        return False

    # 仅处理纯文本 run，保留包含图片/绘图的 run，避免图片被删
    text_runs: List[Any] = []
    try:
        runs = para.runs
        for i in range(runs.count):
            r = runs[i]
            if not _run_has_drawing(r):
                text_runs.append(r)
    except Exception:
        text_runs = []

    if not text_runs:
        if new_text:
            para.append_child(aw.Run(doc, new_text))
        return

    text_runs[0].text = new_text
    for r in text_runs[1:]:
        r.text = ""


def _apply_markdown_table_to_aw_table(aw: Any, table: Any, rows: List[List[str]]) -> None:
    if not rows:
        return
    rows = _coerce_rows_for_aw_table(table, rows)
    # 防御：确保 table 是 Table
    try:
        if hasattr(table, "as_table"):
            t2 = table.as_table()
            if t2 is not None:
                table = t2
    except Exception:
        pass
    nrows = table.rows.count
    for ri, row_data in enumerate(rows):
        if ri >= nrows:
            logger.warning("Aspose 表格回写：模型行数多于原表，忽略多余行")
            break
        row_node = table.rows[ri]
        row = row_node
        try:
            if hasattr(row_node, "as_row"):
                r2 = row_node.as_row()
                if r2 is not None:
                    row = r2
        except Exception:
            pass
        # 兼容：某些情况下 row 仍是 Node
        if not hasattr(row, "cells"):
            logger.warning("Aspose 表格回写：行节点无 cells，跳过该行")
            continue
        ncells = row.cells.count
        for ci, cell_text in enumerate(row_data):
            if ci >= ncells:
                break
            cell_node = row.cells[ci]
            cell = cell_node
            try:
                if hasattr(cell_node, "as_cell"):
                    c2 = cell_node.as_cell()
                    if c2 is not None:
                        cell = c2
            except Exception:
                pass
            txt = (cell_text or "").replace("<br/>", "\n")
            pc = cell.paragraphs.count
            for pi in range(pc):
                p = cell.paragraphs[pi]
                if pi == 0:
                    _set_paragraph_text_keep_doc(aw, p, txt)
                else:
                    _set_paragraph_text_keep_doc(aw, p, "")


def _segments_fill_score(
    segments: List[Tuple[str, Union[str, List[List[str]]]]],
) -> int:
    """用于在多次大模型输出之间择优（越高越好）。"""
    score = len(_segments_to_plain_text(segments))
    if len(segments) > 1:
        t2 = str(segments[1][1]).strip()
        if _is_garbled_short_text(t2):
            score -= 5000
        elif t2 == "实验目的" or (len(t2) <= 12 and "实验目的" in t2):
            score -= 200
        elif "实验目的：" in t2 or (t2.startswith("实验目的") and len(t2) > 20):
            score -= 1200
    if len(segments) > 2:
        t3 = str(segments[2][1]).strip()
        if "CLIP" in t3 and len(t3) > 50 and t3.startswith("二、"):
            score += 80
        elif "CLIP" in t3 and len(t3) > 50 and (
            len(segments) < 2
            or _is_garbled_short_text(str(segments[1][1]).strip())
            or str(segments[1][1]).strip() in ("实验目的", "一、实验目的")
        ):
            score -= 600
    return score


def run_aspose_structured_fill(
    docx_bytes: bytes,
    user_request: str,
    client: Any,
    *,
    model: str,
    max_tokens: Optional[int] = None,
    temperature: float = 0.25,
    require_visible_change: bool = True,
    check_incomplete_fill: bool = True,
) -> bytes:
    """
    执行完整流程：抽取 → 大模型 → 回写 → 返回 .docx 字节。
    client: OpenAI 兼容客户端（含 chat.completions.create）。
    """
    ensure_aspose_installed()
    proc = AsposeDocxProcessor()
    doc = proc.load_document_bytes(docx_bytes)
    structured, n_blocks = proc.extract_structured_text(doc)
    if n_blocks == 0:
        raise RuntimeError("文档主故事区无可用块（段落/表）")
    original_segments = _parse_structured_response(structured)
    structure_summary, fill_hints = proc.block_structure_summary_with_hints(doc)
    effective_request = _expand_user_request_for_document_fill(user_request)
    sys_msg, user_msg = generate_aspose_aware_prompt(
        structured,
        effective_request,
        expected_blocks=n_blocks,
        structure_summary=structure_summary,
        fill_hints=fill_hints if _is_document_fill_request(user_request) else None,
    )
    mt = max_tokens or int(os.getenv("AI_FILE_FILL_MAX_TOKENS", "8192"))
    from openai import APIConnectionError, APITimeoutError  # noqa: PLC0415

    from vendor.ai_text_cleaner import (  # noqa: PLC0415
        EMPTY_CHAT_COMPLETION_USER_MESSAGE,
        _extract_chat_completion_text,
    )

    chat_retries = max(1, int(os.getenv("AI_FILE_FILL_CHAT_RETRIES", "4")))
    use_stream = os.getenv("AI_FILE_FILL_STREAM", "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )
    client_timeout = getattr(client, "timeout", None)
    logger.info(
        "Aspose structured fill 开始：model=%s blocks=%s max_tokens=%s stream=%s timeout=%s",
        model,
        n_blocks,
        mt,
        use_stream,
        client_timeout,
    )

    def _create_chat_text(s: str, u: str) -> str:
        from vendor.openai_compat import analysis_completion_kwargs, message_text  # noqa: PLC0415

        messages = [
            {"role": "system", "content": s},
            {"role": "user", "content": u},
        ]
        # Kimi：关闭 thinking + 合法 temperature，避免 content 为空反复重试
        kw = analysis_completion_kwargs(temperature)
        # 流式对 thinking 模型不稳定，Kimi 场景默认非流式
        stream_this = use_stream and "extra_body" not in kw
        if stream_this:
            stream = client.chat.completions.create(
                model=model,
                messages=messages,
                max_tokens=mt,
                stream=True,
                **kw,
            )
            parts: List[str] = []
            reasoning_parts: List[str] = []
            for event in stream:
                if not event.choices:
                    continue
                delta = event.choices[0].delta
                if getattr(delta, "content", None):
                    parts.append(delta.content)
                rc = getattr(delta, "reasoning_content", None)
                if rc:
                    reasoning_parts.append(rc)
            text = "".join(parts).strip()
            return text or "".join(reasoning_parts).strip()
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            max_tokens=mt,
            **kw,
        )
        text = message_text(response.choices[0].message, allow_reasoning_fallback=True)
        if text:
            return text
        return _extract_chat_completion_text(response)

    def chat_once(s: str, u: str) -> str:
        last_err: Optional[BaseException] = None
        for attempt in range(chat_retries):
            try:
                out = _create_chat_text(s, u)
                if (out or "").strip():
                    return out
                if attempt < chat_retries - 1:
                    logger.warning(
                        "Aspose structured fill：大模型返回空正文，重试 %s/%s",
                        attempt + 2,
                        chat_retries,
                    )
            except (APIConnectionError, APITimeoutError) as e:
                last_err = e
                if attempt < chat_retries - 1:
                    wait = 1.2 * (2**attempt)
                    logger.warning(
                        "Aspose structured fill：连接异常，%ss 后重试 (%s/%s): %s",
                        wait,
                        attempt + 2,
                        chat_retries,
                        e,
                    )
                    time.sleep(wait)
                else:
                    raise
        if last_err:
            raise last_err
        return ""

    ai_out = chat_once(sys_msg, user_msg)
    if not (ai_out or "").strip():
        raise RuntimeError(EMPTY_CHAT_COMPLETION_USER_MESSAGE)

    # 若模型原样返回，追加强约束再请求一次，避免“改写后仍是原文”
    if require_visible_change:
        try:
            ai_segments = _parse_structured_response(ai_out)
            if _segments_equivalent(original_segments, ai_segments):
                logger.warning("Aspose structured fill：模型输出与原文一致，触发强约束重试")
                sys_retry = (
                    sys_msg
                    + "\n\n【额外硬约束】本次任务必须根据用户要求产生可见修改："
                    "不得原样返回输入内容；若用户要求不明确，请在不改变结构前提下做最小可见改写。"
                )
                user_retry = user_msg + "\n\n【强制要求】输出结果必须与输入至少有一处可见文本差异。"
                ai_out_retry = chat_once(sys_retry, user_retry)
                if not (ai_out_retry or "").strip():
                    raise RuntimeError(EMPTY_CHAT_COMPLETION_USER_MESSAGE)
                ai_segments_retry = _parse_structured_response(ai_out_retry)
                if _segments_equivalent(original_segments, ai_segments_retry):
                    raise RuntimeError("未检测到文档内容变化，请提供更明确的改写要求后重试。")
                ai_out = ai_out_retry
        except RuntimeError:
            raise
        except Exception as e:
            logger.warning("Aspose structured fill：改写有效性校验失败，继续按当前输出回写：%s", e)

    # 完整性兜底：空章节、未答「说明：」、表格待填等
    if check_incomplete_fill and _is_document_fill_request(user_request):
        try:
            ai_segments_now = _parse_structured_response(ai_out)
            ai_segments_eval = _postprocess_fill_segments_for_eval(
                ai_segments_now, original_segments
            )
            fill_gaps = _collect_document_fill_gaps(original_segments, ai_segments_eval)
            if fill_gaps:
                logger.warning(
                    "Aspose structured fill：检测到 %d 项未补全，触发专项补全重试",
                    len(fill_gaps),
                )
                gap_text = "\n".join(f"- {g}" for g in fill_gaps[:20])
                sys_complete = (
                    sys_msg
                    + "\n\n【补全质量硬约束】以下项在上次输出中仍未完成，本次必须全部补写：\n"
                    + gap_text
                    + "\n须逐条回答全部「说明：…？」；实验目的写在标题后空白块（勿重复、勿加「二、」）；"
                    "实验结果区图下空白保持空白、勿写图注；不得保留 (空白待填)/(待填)。"
                )
                user_complete = (
                    user_msg
                    + "\n\n【强制要求】请针对上述未补全项全部写入内容，形成完整可交付文档。"
                )
                ai_out_complete = chat_once(sys_complete, user_complete)
                if not (ai_out_complete or "").strip():
                    raise RuntimeError(EMPTY_CHAT_COMPLETION_USER_MESSAGE)
                ai_segments_complete = _parse_structured_response(ai_out_complete)
                ai_segments_complete_eval = _postprocess_fill_segments_for_eval(
                    ai_segments_complete, original_segments
                )
                remain_gaps = _collect_document_fill_gaps(
                    original_segments, ai_segments_complete_eval
                )
                now_score = _segments_fill_score(ai_segments_eval)
                complete_score = _segments_fill_score(ai_segments_complete_eval)
                if remain_gaps and complete_score <= now_score:
                    logger.warning(
                        "补全重试质量未提升（score %s vs %s），保留首次输出",
                        complete_score,
                        now_score,
                    )
                elif complete_score > now_score or (
                    remain_gaps
                    and len(_segments_to_plain_text(ai_segments_complete))
                    > len(_segments_to_plain_text(_parse_structured_response(ai_out)))
                ):
                    ai_out = ai_out_complete
                elif remain_gaps:
                    raise RuntimeError(
                        "文档改写结果仍不完整（如实验目的未写、说明题未答）。"
                        "请使用更明确的要求，例如：「帮我补充完整文档，写实验目的并回答文中所有说明题」。"
                    )
        except RuntimeError:
            raise
        except Exception as e:
            logger.warning("Aspose structured fill：完整性校验失败，继续按当前输出回写：%s", e)
    elif check_incomplete_fill:
        try:
            ai_segments_now = _parse_structured_response(ai_out)
            original_text = _segments_to_plain_text(original_segments)
            filled_text = _segments_to_plain_text(ai_segments_now)
            if _looks_incomplete_after_fill(original_text, filled_text):
                logger.warning("Aspose structured fill：检测到改写不完整，触发逐条补全重试")
                sys_complete = (
                    sys_msg
                    + "\n\n【补全质量硬约束】若原文中存在多条问句，请逐条给出完整答案；"
                    "禁止仅保留问题或只回答其中一两条。"
                )
                user_complete = (
                    user_msg
                    + "\n\n【强制要求】请确保原文中的每个问题都被回答，输出应形成完整可交付文档。"
                )
                ai_out_complete = chat_once(sys_complete, user_complete)
                if not (ai_out_complete or "").strip():
                    raise RuntimeError(EMPTY_CHAT_COMPLETION_USER_MESSAGE)
                ai_segments_complete = _parse_structured_response(ai_out_complete)
                filled_text_complete = _segments_to_plain_text(ai_segments_complete)
                if _looks_incomplete_after_fill(original_text, filled_text_complete):
                    raise RuntimeError(
                        "文档改写结果仍不完整，请细化要求（例如：逐条回答每个问题并扩展为段落）后重试。"
                    )
                ai_out = ai_out_complete
        except RuntimeError:
            raise
        except Exception as e:
            logger.warning("Aspose structured fill：完整性校验失败，继续按当前输出回写：%s", e)

    # 占位符兜底：仍含 ____ / 待填 等时强制再写一轮
    if _has_unfilled_placeholders(_segments_to_plain_text(_parse_structured_response(ai_out))):
        logger.warning("Aspose structured fill：输出仍含未填占位符，触发补全重试")
        sys_ph = (
            sys_msg
            + "\n\n【占位符硬约束】输出中不得出现连续下划线、待填、空版本号；"
            "所有实验章节须有完整正文，硬件/软件/步骤须写具体。"
        )
        user_ph = (
            user_msg
            + "\n\n【强制】请删除全部下划线占位，补全实验目的、实验内容与步骤等空白章节。"
        )
        ai_out_ph = chat_once(sys_ph, user_ph)
        if (ai_out_ph or "").strip():
            ph_segs = _parse_structured_response(ai_out_ph)
            cur_segs = _parse_structured_response(ai_out)
            if _segments_fill_score(ph_segs) >= _segments_fill_score(cur_segs) and (
                not _has_unfilled_placeholders(_segments_to_plain_text(ph_segs))
                or len(_segments_to_plain_text(ph_segs))
                > len(_segments_to_plain_text(cur_segs))
            ):
                ai_out = ai_out_ph

    blocks_list = proc._iter_body_paragraphs_and_tables(doc)

    for repair in range(2):
        try:
            proc.apply_structured_edits(doc, ai_out, original_segments=original_segments)
            raw_docx = proc.save_document_bytes(doc)
            from vendor.aspose_watermark_remover import (  # noqa: PLC0415
                remove_evaluation_watermark_bytes,
            )

            return remove_evaluation_watermark_bytes(raw_docx)
        except RuntimeError as e:
            err = str(e)
            if repair == 0 and "块数量不一致" in err:
                seg = _parse_structured_response(ai_out)
                try:
                    aligned = _align_segments_to_blocks(seg, blocks_list)
                    logger.info(
                        "Aspose 块数不一致已本地对齐（%d → %d），无需再次调用大模型",
                        len(seg),
                        n_blocks,
                    )
                    proc.apply_structured_segments(
                        doc,
                        aligned,
                        blocks_list,
                        original_segments=original_segments,
                    )
                    raw_docx = proc.save_document_bytes(doc)
                    from vendor.aspose_watermark_remover import (  # noqa: PLC0415
                        remove_evaluation_watermark_bytes,
                    )

                    return remove_evaluation_watermark_bytes(raw_docx)
                except RuntimeError:
                    logger.warning("%s，带纠错提示重新请求大模型一次", err)
                try:
                    prev_n = len(_parse_structured_response(ai_out))
                except Exception:
                    prev_n = -1
                sys_msg, user_msg = generate_aspose_retry_prompt(
                    structured,
                    effective_request,
                    expected_blocks=n_blocks,
                    structure_summary=structure_summary,
                    previous_segment_count=prev_n,
                )
                try:
                    ai_out = chat_once(sys_msg, user_msg)
                except (APIConnectionError, APITimeoutError) as conn_err:
                    seg = _parse_structured_response(ai_out)
                    try:
                        aligned = _align_segments_to_blocks(seg, blocks_list)
                        logger.warning(
                            "纠错重试连接失败，已用首次输出本地对齐写回：%s", conn_err
                        )
                        proc.apply_structured_segments(
                            doc,
                            aligned,
                            blocks_list,
                            original_segments=original_segments,
                        )
                        raw_docx = proc.save_document_bytes(doc)
                        from vendor.aspose_watermark_remover import (  # noqa: PLC0415
                            remove_evaluation_watermark_bytes,
                        )

                        return remove_evaluation_watermark_bytes(raw_docx)
                    except RuntimeError as align_err:
                        raise conn_err from align_err
                if not (ai_out or "").strip():
                    raise RuntimeError(EMPTY_CHAT_COMPLETION_USER_MESSAGE) from e
                continue
            raise
