#!/usr/bin/env python
# coding=utf-8
"""将 docs/智城通技术方案与创新总结.md 导出为带流程图插图的 Word。"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from docx.text.paragraph import Paragraph

ROOT = Path(__file__).resolve().parent.parent
MD = ROOT / "docs" / "智城通技术方案与创新总结.md"
DOCX = MD.with_suffix(".docx")
DOCX_ALT = MD.parent / (MD.stem + "_新.docx")
IMG_RE = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$")


def _set_run_font(run, *, east_asia: str = "宋体", size_pt: float = 12, bold: bool = False) -> None:
    run.bold = bold
    run.font.size = Pt(size_pt)
    run.font.name = "Times New Roman"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), east_asia)


def _add_caption_after(paragraph: Paragraph, text: str) -> Paragraph:
    new_p = OxmlElement("w:p")
    paragraph._p.addnext(new_p)
    np = Paragraph(new_p, paragraph._parent)
    np.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = np.add_run(text)
    _set_run_font(run, size_pt=10.5)
    return np


def _fix_footer(doc: Document) -> None:
    if not doc.paragraphs:
        return
    last = doc.paragraphs[-1]
    if "仅供参考" in (last.text or "") and "政府部门" in (last.text or ""):
        last.clear()
        last.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = last.add_run("（本文为智城通技术方案与创新总结，供评审与推广交流使用。）")
        _set_run_font(run, size_pt=10.5)


def _embed_images(doc: Document, base: Path) -> int:
    replaced = 0
    for p in list(doc.paragraphs):
        m = IMG_RE.match((p.text or "").strip())
        if not m:
            continue
        alt, rel = m.group(1).strip(), m.group(2).strip().replace("\\", "/")
        img_path = (base / rel).resolve()
        if not img_path.is_file():
            print(f"MISSING image: {img_path}")
            continue
        p.clear()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run()
        run.add_picture(str(img_path), width=Cm(14))
        _add_caption_after(p, alt if alt else img_path.stem)
        replaced += 1
        print(f"embedded: {img_path.name}")
    return replaced


def main() -> None:
    sys.path.insert(0, str(ROOT))
    from farmer_report_formatter import convert_md_to_docx

    if not MD.is_file():
        raise SystemExit(f"missing {MD}")

    tmp = MD.parent / "_tech_summary_export_tmp.docx"
    convert_md_to_docx(str(MD), str(tmp))
    doc = Document(str(tmp))
    replaced = _embed_images(doc, MD.parent)
    _fix_footer(doc)

    out = DOCX
    try:
        doc.save(str(out))
    except PermissionError:
        out = DOCX_ALT
        doc.save(str(out))
        print(f"WARN: {DOCX.name} locked, wrote {out.name}")

    try:
        tmp.unlink(missing_ok=True)
    except Exception:
        pass
    print(f"saved {out} ({replaced} figures)")


if __name__ == "__main__":
    main()
