# -*- coding: utf-8 -*-
"""简历优化：有 Word 原件时不得因误传 PDF 而丢掉版式。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture()
def uploads(tmp_path, monkeypatch):
    import config

    up = tmp_path / "uploads"
    up.mkdir()
    monkeypatch.setattr(config, "UPLOAD_DIR", up)
    return up


def test_pick_prefers_resume_docx_over_manual(uploads):
    from tools.research import _pick_resume_docx_for_format

    manual = uploads / "ToolStack用户使用手册.docx"
    resume = uploads / "个人简历_4cddc9.docx"
    manual.write_bytes(b"x")
    resume.write_bytes(b"y")
    # 手册更新更晚也不该压过简历
    import time

    time.sleep(0.02)
    manual.write_bytes(b"xx")
    picked = _pick_resume_docx_for_format(uploads / "简历.pdf")
    assert picked is not None
    assert picked.name == "个人简历_4cddc9.docx"


def test_resolve_pdf_falls_back_to_docx(uploads, tmp_path, monkeypatch):
    from tools import research as R

    pdf = uploads / "简历.pdf"
    docx = uploads / "个人简历_4cddc9.docx"
    pdf.write_bytes(b"%PDF")
    docx.write_bytes(b"PK")
    monkeypatch.setattr(R, "resolve_local_path", lambda p: Path(p))
    # 模拟转换器不可用（非串栏），应回退到名字像简历的 Word
    monkeypatch.setattr(
        R, "_convert_resume_pdf_to_docx", lambda _p: (_ for _ in ()).throw(RuntimeError("no aspose"))
    )
    got = R._resolve_resume_inplace_source(str(pdf))
    assert got is not None
    assert got.name.endswith(".docx")
    assert "简历" in got.name


def test_resolve_pdf_uses_converted_layout_even_if_imperfect(uploads, tmp_path, monkeypatch):
    """双栏 PDF 转 Word 即使串栏，仍应用转出版式稿做原位改写（勿直接抽字重排）。"""
    from tools import research as R

    pdf = uploads / "简历.pdf"
    other = uploads / "个人简历_old.docx"
    converted = tmp_path / "简历_版式.docx"
    pdf.write_bytes(b"%PDF-1.4")
    other.write_bytes(b"PK")
    converted.write_bytes(b"PK converted")
    monkeypatch.setattr(R, "resolve_local_path", lambda p: Path(p))
    monkeypatch.setattr(R, "_convert_resume_pdf_to_docx", lambda _p: converted)
    monkeypatch.setattr(R, "_find_cached_pdf_layout_docx", lambda _p: None)
    got = R._resolve_resume_inplace_source(str(pdf))
    assert got == converted


def test_resolve_pdf_prefers_cached_layout(uploads, tmp_path, monkeypatch):
    from tools import research as R

    pdf = uploads / "简历.pdf"
    cached = tmp_path / "简历_版式_3.docx"
    pdf.write_bytes(b"%PDF-1.4")
    cached.write_bytes(b"PK cached")
    monkeypatch.setattr(R, "resolve_local_path", lambda p: Path(p))
    monkeypatch.setattr(R, "_find_cached_pdf_layout_docx", lambda _p: cached)

    def _boom(_p):
        raise AssertionError("有缓存时不应再转 PDF")

    monkeypatch.setattr(R, "_convert_resume_pdf_to_docx", _boom)
    assert R._resolve_resume_inplace_source(str(pdf)) == cached


def test_cached_layout_ignores_rewrite_named_files(tmp_path, monkeypatch):
    """绝不能把 简历_版式_2_优化.docx（重排残片）当成版式缓存。"""
    from tools import research as R

    dl = tmp_path / "downloads"
    dl.mkdir()
    monkeypatch.setattr(R, "DOWNLOAD_DIR", dl)

    polluted = dl / "简历_版式_2_优化_2.docx"
    polluted.write_bytes(b"PK" + b"x" * 40_000)  # ~40KB 重排体积
    pure = dl / "简历_版式_3.docx"
    pure.write_bytes(b"PK" + b"y" * 120_000)  # ~120KB 真转版

    assert R._is_pure_pdf_layout_docx_name(polluted.name) is False
    assert R._is_pure_pdf_layout_docx_name(pure.name) is True
    assert R._resume_output_stem("简历_版式_2_优化_2") == "简历"
    assert R._resume_output_stem("简历_版式_3") == "简历"

    pdf = tmp_path / "简历.pdf"
    pdf.write_bytes(b"%PDF")
    got = R._find_cached_pdf_layout_docx(pdf)
    assert got is not None
    assert got.name == "简历_版式_3.docx"


def test_resolve_docx_keeps_given(uploads, monkeypatch):
    from tools import research as R

    docx = uploads / "我的简历.docx"
    docx.write_bytes(b"PK")
    monkeypatch.setattr(R, "resolve_local_path", lambda p: Path(p))
    got = R._resolve_resume_inplace_source(str(docx))
    assert got == docx


def test_name_score_hint_and_penalty():
    from tools.research import _resume_docx_name_score

    assert _resume_docx_name_score("个人简历_4cddc9", "简历") > _resume_docx_name_score(
        "ToolStack用户使用手册", "简历"
    )
    assert _resume_docx_name_score("合同模板", "简历") < 0
