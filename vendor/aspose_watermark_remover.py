"""
移除 Aspose.Words 评估版水印。

重要：评估版在 ``Document()`` 加载与 ``save()`` 时都会重新注入水印，
「Aspose 里删完再 save」无效。对外清理必须走 OOXML（zip+xml）路径，
绝不再经 Aspose 写回。
"""

from __future__ import annotations

import io
import logging
import re
import zipfile
from pathlib import Path
from typing import Any, List, Optional, Set

logger = logging.getLogger(__name__)

# 正文/页眉页脚中评估提示常见片段（小写比较）
_EVAL_MARKERS = (
    "evaluation only",
    "created with aspose",
    "created with an evaluation copy",
    "aspose pty ltd",
    "evaluation version",
    "temporary license",
    "free temporary license",
    "products.aspose.com",
)

_WATERMARK_RE = re.compile(
    r"(?is)"
    r"(created\s+with\s+an\s+evaluation\s+copy\s+of\s+aspose\.words.*?temporary-license/?)"
    r"|"
    r"(evaluation\s+only\.\s*created\s+with\s+aspose\.words\..*?aspose\s+pty\s+ltd\.?)"
    r"|"
    r"(created\s+with\s+aspose(?:\.words)?\.)"
    r"|"
    r"(evaluation\s+only)"
    r"|"
    r"(aspose\s+pty\s+ltd\.?)"
    r"|"
    r"(products\.aspose\.com/words/temporary-license/?)+"
)


def _para_has_images(aw: Any, para: Any) -> bool:
    """段落内是否包含图片/形状，若有则不要整段删除。"""
    try:
        # ShapeType.IMAGE 的枚举在 aw.drawing.ShapeType
        shapes = para.get_child_nodes(aw.NodeType.SHAPE, True)
        if shapes and shapes.count > 0:
            return True
    except Exception:
        pass
    return False


def _strip_watermark_text_in_paragraph(aw: Any, para: Any) -> bool:
    """
    仅删除段落中匹配水印的文本（Run），保留图片等其它节点。
    返回：是否做过修改
    """
    changed = False
    try:
        runs = getattr(para, "runs", None)
        if runs is None:
            return False
        for i in range(runs.count - 1, -1, -1):
            r = runs[i]
            try:
                txt = r.text or ""
            except Exception:
                continue
            if not txt:
                continue
            new_txt = _WATERMARK_RE.sub("", txt)
            if new_txt != txt:
                changed = True
                r.text = new_txt
                # 若 Run 被清空且段落有图片，保留空 Run 也无妨；否则可移除
                if not new_txt.strip() and not _para_has_images(aw, para):
                    try:
                        r.remove()
                    except Exception:
                        pass
    except Exception as e:
        logger.debug("Run 水印清理失败: %s", e)
    return changed


def _text_looks_like_aspose_watermark(text: str) -> bool:
    """是否像 Aspose 评估水印文案（页眉/页脚/正文统一规则）。"""
    t = (text or "").lower()
    if not t.strip():
        return False
    if "aspose" in t or "evaluation" in t:
        return True
    if "temporary license" in t or "temporary-license" in t:
        return True
    if "products.aspose.com" in t:
        return True
    if "hyperlink" in t and ("aspose" in t or "temporary" in t):
        return True
    if any(m in t for m in _EVAL_MARKERS):
        return True
    # 正则命中（覆盖你提供的完整长句）
    return bool(_WATERMARK_RE.search(text or ""))


def _remove_fields_with_keywords(para: Any, keywords: tuple[str, ...]) -> bool:
    """若段落内字段代码含关键词则移除整段，返回是否移除。"""
    try:
        rng = para.range
        fields = getattr(rng, "fields", None)
        if fields is None:
            return False
        for field in fields:
            try:
                code = field.get_field_code().lower()
            except Exception:
                code = ""
            if any(k in code for k in keywords):
                try:
                    para.remove()
                except Exception:
                    pass
                return True
    except Exception as e:
        logger.debug("字段扫描跳过: %s", e)
    return False


def _strip_watermarks_in_document(doc: Any, aw: Any) -> None:
    """
    就地处理 doc：删除页眉/页脚/正文（含表格单元格、文本框等子层）
    中「文本或字段」含 Aspose / evaluation 等评估提示的段落。
    """
    kw_fields = ("aspose", "temporary-license", "products.aspose")
    paras = list(doc.get_child_nodes(aw.NodeType.PARAGRAPH, True))
    for para in reversed(paras):
        try:
            txt = para.get_text()
            if _text_looks_like_aspose_watermark(txt):
                # 段落里有图片/形状：只删除水印文本，不删段落
                if _para_has_images(aw, para):
                    _strip_watermark_text_in_paragraph(aw, para)
                else:
                    # 先尝试只删文本（更安全），若删完为空再删段落
                    changed = _strip_watermark_text_in_paragraph(aw, para)
                    new_txt = (para.get_text() or "").strip()
                    if not new_txt or (not changed and _text_looks_like_aspose_watermark(new_txt)):
                        para.remove()
                continue
            _remove_fields_with_keywords(para, kw_fields)
        except Exception as e:
            logger.debug("水印段落处理跳过: %s", e)


_WM_TEXT_RE = re.compile(
    r"(?is)(evaluation\s+only|created\s+with\s+(an\s+)?aspose|"
    r"aspose\s+pty|temporary[- ]license|products\.aspose\.com|"
    r"your\s+file\s+format\s+apis)"
)
_PARA_RE = re.compile(r"<w:p[\s>][\s\S]*?</w:p>")
_HYPER_REL_RE = re.compile(
    r'<Relationship\b[^>]*Target="https?://products\.aspose\.com/[^"]*"[^>]*/>',
    re.I,
)
_COMMENT_ASPOSE_RE = re.compile(r"<!--\s*Generated by Aspose\.Words[^>]*-->", re.I)
_DRAWING_RE = re.compile(r"<w:drawing>[\s\S]*?</w:drawing>")
_BLIP_EMBED_RE = re.compile(r'r:embed="(rId\d+)"')
_REL_TARGET_RE = re.compile(
    r'<Relationship\b[^>]*Id="(rId\d+)"[^>]*Target="([^"]+)"[^>]*/>',
    re.I,
)


def _xml_plain_text(xml: str) -> str:
    return re.sub(r"<[^>]+>", "", xml or "")


def _meaningful_plain(xml: str) -> str:
    """去掉标签后，再丢掉 drawingml 对齐残留（center/left…）。

    注意：两个 ``<wp:align>center</wp:align>`` 去标签后会粘成 ``centercenter``，
    不能用 ``\\b`` 词界。
    """
    plain = _xml_plain_text(xml)
    plain = re.sub(
        r"(?is)(?:center|left|right|top|bottom|both)+",
        " ",
        plain,
    )
    return re.sub(r"\s+", " ", plain).strip()


def _is_aspose_logo_drawing_para(chunk: str) -> bool:
    """页眉评估 logo：behindDoc 大图 + 半透明 lum，几乎无真实文字。"""
    if "<w:drawing>" not in chunk:
        return False
    if not ('behindDoc="1"' in chunk or "a:lum" in chunk):
        return False
    return not _meaningful_plain(chunk)


def _strip_watermark_paragraphs(xml: str) -> str:
    """删掉正文/页眉/页脚里像评估水印的整段 ``w:p``。"""

    def _repl(m: re.Match[str]) -> str:
        chunk = m.group(0)
        plain = _xml_plain_text(chunk)
        if _WM_TEXT_RE.search(plain):
            return ""
        # 页眉里常见：无正文、只有一张半透明居中大图（评估 logo）
        if _is_aspose_logo_drawing_para(chunk):
            return ""
        return chunk

    return _PARA_RE.sub(_repl, xml)


def _collect_orphan_media(header_xml: str, header_rels: str) -> Set[str]:
    """页眉水印图：被删掉的 drawing 所引用的 media 路径。"""
    if not header_xml or not header_rels:
        return set()
    # 若页眉已无 drawing，把原 rel 指向的 image 标为可删
    if "<w:drawing>" in header_xml:
        return set()
    orphans: Set[str] = set()
    for m in _REL_TARGET_RE.finditer(header_rels):
        target = (m.group(2) or "").replace("\\", "/")
        if "media/" in target:
            # Target 相对 header 所在目录：media/image5.png → word/media/image5.png
            orphans.add("word/" + target.lstrip("/"))
            orphans.add(target if target.startswith("word/") else f"word/{target}")
    return orphans


def strip_aspose_eval_watermark_ooxml(docx_bytes: bytes) -> bytes:
    """纯 OOXML 剥离评估水印（正文红字 / 页脚文案 / 页眉 logo 图 / 外链）。

    不打开 Aspose，避免 save 时再次注入。
    """
    if not docx_bytes or len(docx_bytes) < 64:
        return docx_bytes
    try:
        zin = zipfile.ZipFile(io.BytesIO(docx_bytes))
    except zipfile.BadZipFile:
        return docx_bytes

    parts: dict[str, bytes] = {}
    for info in zin.infolist():
        parts[info.filename] = zin.read(info.filename)
    zin.close()

    drop_media: Set[str] = set()
    changed = False

    # document.xml：删水印段 + Aspose 注释
    doc_name = "word/document.xml"
    if doc_name in parts:
        raw = parts[doc_name].decode("utf-8", "ignore")
        new = _COMMENT_ASPOSE_RE.sub("", raw)
        new = _strip_watermark_paragraphs(new)
        if new != raw:
            parts[doc_name] = new.encode("utf-8")
            changed = True

    # document.xml.rels：删 aspose 临时许可外链
    rels_name = "word/_rels/document.xml.rels"
    if rels_name in parts:
        raw = parts[rels_name].decode("utf-8", "ignore")
        new = _HYPER_REL_RE.sub("", raw)
        if new != raw:
            parts[rels_name] = new.encode("utf-8")
            changed = True

    # header / footer
    for name, blob in list(parts.items()):
        if not (
            name.startswith("word/header") or name.startswith("word/footer")
        ):
            continue
        if not name.endswith(".xml"):
            continue
        raw = blob.decode("utf-8", "ignore")
        new = _strip_watermark_paragraphs(raw)
        # 页眉若只剩评估 logo drawing，再清一次
        if name.startswith("word/header") and "<w:drawing>" in new:
            meaningful = _meaningful_plain(new)
            if (not meaningful) or _WM_TEXT_RE.search(meaningful) or (
                'behindDoc="1"' in new and "a:lum" in new and len(meaningful) < 8
            ):
                new2 = _DRAWING_RE.sub("", new)
                rel_path = name.replace("word/", "word/_rels/") + ".rels"
                if rel_path in parts:
                    drop_media |= _collect_orphan_media(
                        new2, parts[rel_path].decode("utf-8", "ignore")
                    )
                new = new2
        if new != raw:
            parts[name] = new.encode("utf-8")
            changed = True
            if name.startswith("word/header"):
                rel_path = name.replace("word/", "word/_rels/") + ".rels"
                if rel_path in parts:
                    drop_media |= _collect_orphan_media(
                        new, parts[rel_path].decode("utf-8", "ignore")
                    )

    # 删掉仅被水印页眉引用的 media，并清 header rels
    for name in list(parts.keys()):
        if name.startswith("word/_rels/header") and name.endswith(".rels"):
            raw = parts[name].decode("utf-8", "ignore")
            new = raw
            for m in list(_REL_TARGET_RE.finditer(raw)):
                rid, target = m.group(1), m.group(2).replace("\\", "/")
                media_key = (
                    target
                    if target.startswith("word/")
                    else f"word/{target.lstrip('./')}"
                )
                # header 相对路径 media/x.png → word/media/x.png
                if not media_key.startswith("word/"):
                    media_key = "word/" + media_key
                alt = "word/media/" + Path(target).name
                if media_key in drop_media or alt in drop_media or target in drop_media:
                    new = new.replace(m.group(0), "")
                    drop_media.add(media_key)
                    drop_media.add(alt)
            if new != raw:
                parts[name] = new.encode("utf-8")
                changed = True

    for media in list(drop_media):
        # 规范化
        key = media
        if key in parts and "media/" in key:
            # 仅当 document 正文不再引用同名文件时删除
            doc_xml = parts.get("word/document.xml", b"").decode("utf-8", "ignore")
            base = Path(key).name
            if base and base in doc_xml:
                continue
            # header/footer 也不再引用
            still = False
            for n, b in parts.items():
                if n.startswith("word/_rels/") and base in b.decode("utf-8", "ignore"):
                    # document rels 里的证件照要留
                    if "document.xml.rels" in n:
                        still = True
                        break
            if still:
                continue
            del parts[key]
            changed = True

    if not changed:
        return docx_bytes

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name, blob in parts.items():
            zout.writestr(name, blob)
    logger.info("OOXML stripped Aspose evaluation watermark")
    return out.getvalue()


def remove_evaluation_watermark(docx_path: str, output_path: Optional[str] = None) -> str:
    """移除 Aspose 评估水印（OOXML，不经 Aspose save）。

    :param docx_path: 输入 .docx 路径
    :param output_path: 输出路径；默认在同目录生成 ``*_clean.docx``
    """
    docx_path_p = Path(docx_path)
    if output_path is None:
        output_path = str(docx_path_p.with_name(docx_path_p.stem + "_clean.docx"))
    else:
        output_path = str(Path(output_path))

    cleaned = strip_aspose_eval_watermark_ooxml(docx_path_p.read_bytes())
    Path(output_path).write_bytes(cleaned)
    logger.info("水印清理已保存: %s", output_path)
    return output_path


def remove_evaluation_watermark_bytes(docx_bytes: bytes) -> bytes:
    """内存中处理 .docx，返回清理后的字节（OOXML，不经 Aspose save）。"""
    return strip_aspose_eval_watermark_ooxml(docx_bytes)


def insert_rebuilt_table(builder: Any, table_lines: List[str]) -> None:
    """使用 DocumentBuilder 在光标处插入由管道行解析出的表格。"""
    if not table_lines:
        return
    first_line = table_lines[0]
    cols = len([c for c in first_line.split("|") if c.strip()])
    if cols == 0:
        return

    builder.start_table()
    for line in table_lines:
        cells = [c.strip() for c in line.split("|") if c.strip()]
        while len(cells) < cols:
            cells.append("")
        cells = cells[:cols]
        for cell_text in cells:
            builder.insert_cell()
            builder.write(cell_text)
        builder.end_row()
    builder.end_table()
    builder.writeln()


def clean_and_rebuild_tables(docx_path: str, output_path: str) -> str:
    """
    先按 :func:`remove_evaluation_watermark` 清理水印，再尝试将「管道状」连续段落重建为表格。

    表格检测规则较启发式（含 ``|``、分隔线或特定关键词），可能误匹配；请按需调用。
    """
    from vendor.aspose_docx_processor import ensure_aspose_installed

    ensure_aspose_installed()
    import aspose.words as aw  # type: ignore

    docx_path = str(Path(docx_path))
    output_path = str(Path(output_path))

    clean_path = remove_evaluation_watermark(docx_path)
    doc = aw.Document(clean_path)
    builder = aw.DocumentBuilder(doc)

    paragraphs = list(doc.get_child_nodes(aw.NodeType.PARAGRAPH, True))
    i = 0
    while i < len(paragraphs):
        para = paragraphs[i]
        text = para.get_text().strip()
        looks_table = "|" in text and (
            "---" in text or "文档 ID" in text or "目标网站" in text
        )
        if not looks_table:
            i += 1
            continue

        j = i
        table_lines: List[str] = []
        while j < len(paragraphs) and "|" in paragraphs[j].get_text():
            line_text = paragraphs[j].get_text().strip()
            if "---" not in line_text:
                table_lines.append(line_text)
            j += 1

        if len(table_lines) < 2:
            i += 1
            continue

        nodes = [paragraphs[k] for k in range(i, j)]
        builder.move_to(nodes[0])
        insert_rebuilt_table(builder, table_lines)
        for node in reversed(nodes):
            node.remove()

        paragraphs = list(doc.get_child_nodes(aw.NodeType.PARAGRAPH, True))
        i = 0
        continue

    doc.save(output_path)
    # Aspose save 会再注水印 → 再走一遍 OOXML
    try:
        Path(output_path).write_bytes(
            strip_aspose_eval_watermark_ooxml(Path(output_path).read_bytes())
        )
    except Exception:
        pass
    logger.info("表格重建已保存: %s", output_path)
    return output_path
