# -*- coding: utf-8 -*-
"""智能体 Word：主标题 / 章节 / 正文统一黑色。"""
from __future__ import annotations

from docx.shared import RGBColor


def test_word_style_runs_are_black():
    from tools.word_style import (
        add_body_para,
        add_doc_title,
        add_section_heading,
        setup_document,
    )

    doc = setup_document()
    add_doc_title(doc, "文件主标题")
    add_section_heading(doc, "一、章节标题", level=1)
    add_body_para(doc, "这是正文内容。")

    blacks = []
    for p in doc.paragraphs:
        for run in p.runs:
            if not (run.text or "").strip():
                continue
            blacks.append(run.font.color.rgb)
    assert blacks, "expected styled runs"
    assert all(c == RGBColor(0, 0, 0) for c in blacks)


def test_cosight_md_to_docx_title_not_theme_heading(tmp_path):
    from vendor.cosight.cosight_app.cosight.tool.md_report_formatter import (
        convert_md_to_docx,
    )

    md = tmp_path / "r.md"
    md.write_text("# 报告标题\n\n## 一、概述\n\n正文一段。\n", encoding="utf-8")
    out = convert_md_to_docx(str(md), str(tmp_path / "r.docx"))

    from docx import Document

    doc = Document(out)
    # 首段应为普通段落+黑字，而非 Heading/Title 主题样式
    first = doc.paragraphs[0]
    assert "Heading" not in (first.style.name or "")
    assert "Title" not in (first.style.name or "")
    assert first.runs
    assert first.runs[0].font.color.rgb == RGBColor(0, 0, 0)
    # 章节与正文也是黑
    for p in doc.paragraphs[1:]:
        for run in p.runs:
            if (run.text or "").strip():
                assert run.font.color.rgb == RGBColor(0, 0, 0)
