# -*- coding: utf-8 -*-
"""文件命名：禁止 .docx.docx 等重复扩展名。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_strip_known_suffixes_double_docx():
    from tools.file_utils import strip_known_suffixes

    assert strip_known_suffixes("TripAgent_项目分析报告.docx.docx") == "TripAgent_项目分析报告"
    assert strip_known_suffixes("TripAgent_项目分析报告.docx") == "TripAgent_项目分析报告"
    assert strip_known_suffixes("报告.docx.md") == "报告"
    assert strip_known_suffixes("plain") == "plain"


def test_safe_stem_no_ext_residue():
    from tools.file_utils import safe_stem

    assert safe_stem("TripAgent_项目分析报告.docx.docx") == "TripAgent_项目分析报告"
    assert safe_stem("TripAgent_项目分析报告.docx") == "TripAgent_项目分析报告"
    assert f"{safe_stem('TripAgent_项目分析报告.docx')}.docx" == "TripAgent_项目分析报告.docx"


def test_ensure_filename_ext_replaces_wrong_ext():
    from tools.file_utils import ensure_filename_ext

    assert ensure_filename_ext("报告.docx", ".docx") == "报告.docx"
    assert ensure_filename_ext("报告.docx.docx", ".docx") == "报告.docx"
    assert ensure_filename_ext("报告.docx", ".md") == "报告.md"


def test_ensure_unique_normalizes_double_ext(tmp_path):
    from tools.file_utils import ensure_unique

    p = tmp_path / "TripAgent_项目分析报告.docx.docx"
    out = ensure_unique(p)
    assert out.name == "TripAgent_项目分析报告.docx"
    assert not out.name.endswith(".docx.docx")


def test_ensure_unique_normalizes_double_png(tmp_path):
    """扫描图落盘不得变成 .png.png（图片后缀须纳入 strip_known_suffixes）。"""
    from tools.file_utils import ensure_unique, strip_known_suffixes

    assert strip_known_suffixes("paste_扫描图.png") == "paste_扫描图"
    out = ensure_unique(tmp_path / "paste_扫描图.png")
    assert out.name == "paste_扫描图.png"
    assert not out.name.endswith(".png.png")


def test_markdown_toolkit_strips_docx_from_output_name(tmp_path):
    from vendor.cosight.cosight_app.cosight.tool.markdown_word_toolkit import (
        MarkdownWordToolkit,
    )

    tk = MarkdownWordToolkit(work_space_path=str(tmp_path))
    path = tk._resolve_md_path(
        None, "# hi", output_name="TripAgent_项目分析报告.docx"
    )
    assert path is not None
    assert path.endswith(".md")
    assert ".docx.md" not in path
    assert Path(path).name == "TripAgent_项目分析报告.md"
