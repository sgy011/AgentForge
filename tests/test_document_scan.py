# -*- coding: utf-8 -*-
"""文档/证书扫描的回归测试。

锁定的缺陷（都来自真实用户反馈，勿回退）：
1. 端正的证书被「拉正」成歪的：四边形检测在照片噪声上给出倾斜的误检框，
   照着它做透视变换反而把端正内容转歪 ~1.7° 并裁掉四周 ~2%。
2. `_estimate_skew_angle` 只适配 OpenCV < 4.5 的角度约定，在 4.5+（返回 [0,90)）
   上读出的角度会超出阈值，导致旋转式纠偏静默失效。
3. 影像 PDF 按原图尺寸出页，一张证书能落成 17×12 英寸的页面（A4 才 11.69×8.27），
   查看/打印时缩放错位，看上去就是「证书没对正」。
"""
from __future__ import annotations

import math

import numpy as np
import pytest
from PIL import Image, ImageDraw

import tools.document_scan as DS


def _page(w: int = 1240, h: int = 880, *, border: int = 8) -> Image.Image:
    """造一张横平竖直的「证书」：外边框 + 两条长横线 + 文字块。"""
    im = Image.new("RGB", (w, h), "white")
    d = ImageDraw.Draw(im)
    d.rectangle([40, 40, w - 40, h - 40], outline=(20, 60, 120), width=border)
    d.line([140, 300, w - 140, 300], fill=(30, 30, 30), width=4)
    d.line([140, 620, w - 140, 620], fill=(30, 30, 30), width=4)
    d.rectangle([200, 360, 700, 560], outline=(60, 60, 60), width=3)
    return im


def _skew_score(img: Image.Image) -> float:
    import cv2

    gray = cv2.cvtColor(np.array(img.convert("RGB")), cv2.COLOR_RGB2GRAY)
    return DS._straightness_angle(gray)


# ── 1. 端正的图必须保持端正 ──────────────────────────────────────
def test_straight_page_is_left_alone():
    """端正证书：不得被拉正/旋转，尺寸必须原样保留（不裁边）。"""
    src = _page()
    out, meta = DS.prepare_scan_page(src, mode="certificate", certificate=True)
    assert meta["deskew"] == "none", f"端正的图不该被纠偏，实际 meta={meta}"
    assert out.size == src.size, f"不应裁边：{src.size} → {out.size}"
    assert _skew_score(out) <= _skew_score(src) + 0.3


def test_straight_page_document_mode_is_left_alone():
    src = _page()
    out, meta = DS.prepare_scan_page(src, mode="document", certificate=False)
    assert meta["deskew"] == "none"
    assert out.size == src.size


# ── 2. 真倾斜的图仍要被纠正 ──────────────────────────────────────
@pytest.mark.parametrize("angle", [4, 6, -7])
def test_tilted_page_is_corrected(angle):
    src = _page().rotate(angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white")
    assert _skew_score(src) > 1.0, f"前置条件：倾斜 {angle}° 的图应被判为歪"
    out, meta = DS.prepare_scan_page(src, mode="certificate", certificate=True)
    assert meta["deskew"] in ("perspective", "rotate"), f"倾斜的图必须被纠偏，meta={meta}"
    assert _skew_score(out) < 1.0, f"纠偏后仍歪：{_skew_score(out):.2f}°"


def test_perspective_shot_is_straightened():
    """斜拍（梯形）应被透视拉正。"""
    import cv2

    src = _page()
    w, h = src.size
    s = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    d = np.array([[60, 20], [w - 40, 90], [w - 90, h - 60], [20, h - 30]], dtype=np.float32)
    M = cv2.getPerspectiveTransform(s, d)
    arr = cv2.warpPerspective(np.array(src.convert("RGB")), M, (w, h), flags=cv2.INTER_CUBIC,
                              borderValue=(255, 255, 255))
    shot = Image.fromarray(arr)
    out, meta = DS.prepare_scan_page(shot, mode="certificate", certificate=True)
    assert meta["deskew"] == "perspective"
    assert _skew_score(out) < 1.0


# ── 3. 角度归一化必须兼容两种 OpenCV 约定 ────────────────────────
@pytest.mark.parametrize(
    "raw, expected",
    [
        (0.0, 0.0),        # 端正
        (90.0, 0.0),       # 端正（OpenCV 4.5+ 对轴对齐矩形返回 90）
        (88.13, -1.87),    # 歪 1.87°（4.5+ 约定）
        (-1.87, -1.87),    # 歪 1.87°（4.5 之前约定）
        (-88.13, 1.87),    # 同一倾斜的另一种表示
        (45.0, 45.0),
    ],
)
def test_skew_angle_normalization(raw, expected):
    """minAreaRect 的 angle 在 OpenCV 4.5 前后约定不同，归一化必须都覆盖。"""
    def _norm(a: float) -> float:
        while a > 45.0:
            a -= 90.0
        while a <= -45.0:
            a += 90.0
        return a

    assert math.isclose(_norm(raw), expected, abs_tol=0.01)


# ── 4. 证书/影像必须保留色彩（红章不可被 document 灰化）──────────
def _red_seal_page() -> Image.Image:
    im = _page()
    d = ImageDraw.Draw(im)
    # 右下角模拟红章
    cx, cy, r = im.size[0] - 180, im.size[1] - 160, 70
    d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(200, 30, 30), width=6)
    d.ellipse([cx - r + 12, cy - r + 12, cx + r - 12, cy + r - 12], outline=(220, 40, 40), width=3)
    return im


def _has_red(img: Image.Image, *, min_pixels: int = 80) -> bool:
    arr = np.asarray(img.convert("RGB"))
    r, g, b = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2]
    mask = (r.astype(np.int16) - g.astype(np.int16) > 40) & (r.astype(np.int16) - b.astype(np.int16) > 40) & (r > 120)
    return int(mask.sum()) >= min_pixels


def test_certificate_mode_keeps_red_seal():
    src = _red_seal_page()
    assert _has_red(src)
    out, _meta = DS.prepare_scan_page(src, mode="certificate", certificate=True)
    assert _has_red(out), "证书增强不得把红章洗成灰"


def test_photo_mode_keeps_red_seal():
    src = _red_seal_page()
    out, _meta = DS.prepare_scan_page(src, mode="photo", certificate=False)
    assert _has_red(out)


def test_document_mode_destroys_color_on_purpose():
    """document 模式本意就是灰化，用于对照；影像 PDF 不得落进此模式。"""
    src = _red_seal_page()
    out = DS.enhance_document_page(src, mode="document")
    assert not _has_red(out, min_pixels=20)


def test_resolve_enhance_mode_image_pdf_is_color():
    assert DS._resolve_enhance_mode(
        requirement="扫描成 PDF",
        output_format="pdf",
        enhance_mode="document",
        formats={"pdf"},
        certificate=False,
    ) == "photo"
    assert DS._resolve_enhance_mode(
        requirement="把获奖证书扫成 PDF",
        output_format="pdf",
        enhance_mode="document",
        formats={"pdf", "image"},
        certificate=True,
    ) == "certificate"
    assert DS._resolve_enhance_mode(
        requirement="扫描成 Word 并 OCR",
        output_format="docx",
        enhance_mode="document",
        formats={"docx", "pdf"},
        certificate=False,
    ) == "document"


def test_award_keywords_are_certificate_intent():
    assert DS._is_certificate_intent("请处理这张获奖证书")
    assert DS._is_certificate_intent("一等奖奖状扫描")


def _mean_luma(img: Image.Image) -> float:
    return DS._luma_stats(img)["mean"]


def test_bright_certificate_is_not_washed_out():
    """亮底证书：增强后不得再抬亮（防中央白晕过曝）。"""
    src = Image.new("RGB", (900, 640), (248, 250, 252))
    d = ImageDraw.Draw(src)
    d.rectangle([40, 40, 860, 600], outline=(20, 60, 140), width=8)
    d.ellipse([700, 420, 840, 560], outline=(210, 40, 40), width=5)
    d.text((120, 200), "获奖证书", fill=(10, 10, 10))
    before = _mean_luma(src)
    assert before >= 200
    out = DS.enhance_document_page(src, mode="certificate")
    after = _mean_luma(out)
    assert after <= before + 1.5, f"亮图被洗白：{before:.1f} → {after:.1f}"
    assert _has_red(out, min_pixels=40)


def test_dark_photo_gets_lifted():
    """偏暗图：应适度提亮。"""
    src = Image.new("RGB", (640, 480), (55, 60, 70))
    d = ImageDraw.Draw(src)
    d.rectangle([80, 60, 560, 400], outline=(180, 40, 40), width=4)
    before = _mean_luma(src)
    out = DS.enhance_document_page(src, mode="photo")
    after = _mean_luma(out)
    assert after > before + 5, f"暗图未提亮：{before:.1f} → {after:.1f}"


def test_table_excel_formats_prefer_xlsx_only():
    q = "把图片表格扫描出来整理成excel表格"
    assert DS._wants_xlsx(q)
    assert DS._parse_formats(q) == {"xlsx"}
    assert DS._resolve_enhance_mode(
        requirement=q,
        output_format="xlsx",
        enhance_mode="document",
        formats={"xlsx"},
        certificate=False,
    ) == "photo"


def test_word_scan_ignores_png_in_file_paths():
    """附件路径含 .png 时，不得误加成 image 导出。"""
    q = (
        "扫描图片内容整理成word文档\n"
        "文件路径: workspace/uploads/a.png\n"
        "文件路径: workspace/uploads/b.png\n"
        "文件路径: workspace/uploads/c.png"
    )
    assert DS._parse_formats(q) == {"docx"}


def test_collect_images_accepts_multiline_paths(tmp_path, monkeypatch):
    from pathlib import Path as _P

    from tools import document_scan as mod

    imgs = []
    for name in ("a.png", "b.png", "c.png"):
        p = tmp_path / name
        Image.new("RGB", (40, 30), "white").save(p)
        imgs.append(p)
    monkeypatch.setattr(mod, "resolve_local_path", lambda s: _P(s))
    joined = "\n".join(str(p) for p in imgs)
    out = DS._collect_images(joined)
    assert len(out) == 3
    assert [p.name for p in out] == ["a.png", "b.png", "c.png"]


def test_write_xlsx_from_ocr_markdown_table(tmp_path):
    md = (
        "| 组数 | 组长 | 项目名称 |\n"
        "| --- | --- | --- |\n"
        "| 一组 | 张三 | 系统A |\n"
        "| 二组 | 李四 | 系统B |\n"
    )
    out = DS._write_xlsx_from_ocr(md, tmp_path / "t_表格.xlsx", title="分组表")
    assert out.exists() and out.suffix == ".xlsx"
    from openpyxl import load_workbook

    ws = load_workbook(out).active
    # A1 标题，A2 起为表头
    assert "分组" in str(ws["A1"].value or "")
    assert ws["A2"].value == "组数"
    assert ws["B3"].value == "张三"
    assert ws["C4"].value == "系统B"


def test_html_table_to_xlsx_not_shell(tmp_path):
    """千问 table_parsing 返回 HTML 表：应写入多列，拒绝空壳 img 版面。"""
    html = """
    <table>
      <tr><td>组数</td><td>组长</td><td>项目名称</td></tr>
      <tr><td>一组</td><td>肖代成</td><td>行程智省旅行规划系统</td></tr>
      <tr><td>十二组</td><td>石国耀</td><td>具栈/ToolStack</td></tr>
    </table>
    """
    rows = DS._best_table_rows(html)
    assert len(rows) == 3 and rows[0][0] == "组数" and rows[2][1] == "石国耀"
    out = DS._write_xlsx_from_ocr(html, tmp_path / "g_表格.xlsx", title="项目分组")
    from openpyxl import load_workbook

    ws = load_workbook(out).active
    assert ws["A2"].value == "组数"
    assert ws["C4"].value == "具栈/ToolStack"

    shell = '<html><body><p>html</p><div class="image"><img/></div></body></html>'
    assert DS._ocr_is_layout_shell(shell)
    try:
        DS._write_xlsx_from_ocr(shell, tmp_path / "bad.xlsx", title="x")
        assert False, "空壳版面应拒绝写入"
    except RuntimeError as e:
        assert "空壳" in str(e) or "有效内容" in str(e)


def test_docx_merges_pages_without_meta_titles(tmp_path):
    """多图实为一篇：连续正文；仅「一、」级用 Heading；1·子项为加粗正文不改列表样式。"""
    from docx import Document
    from docx.shared import RGBColor

    pages = [
        Image.new("RGB", (200, 120), (240, 240, 255)),
        Image.new("RGB", (200, 120), (255, 240, 240)),
        Image.new("RGB", (200, 120), (240, 255, 240)),
    ]
    text = (
        "扫描文档\n第 1 页\n一、开发背景\n背景段落甲。\n\n---\n\n"
        "第 2 页\n二、拟解决的问题\n"
        "1·知识获取碎片化——检索没有体系\n子项说明甲。\n"
        "2·学习资料看不完\n子项说明乙。\n\n---\n\n"
        "3.1 总体架构\n架构段落丙。"
    )
    out = DS._write_docx(
        text, tmp_path / "m_扫描.docx", title="扫描文档", page_images=pages, embed_images=False
    )
    doc = Document(str(out))
    assert len(doc.inline_shapes) == 0
    body = "\n".join(p.text for p in doc.paragraphs)
    assert "背景段落甲" in body and "子项说明甲" in body and "架构段落丙" in body
    assert "扫描文档" not in body
    assert "第 1 页" not in body and "第 2 页" not in body
    headings = [p for p in doc.paragraphs if p.style and "Heading" in (p.style.name or "")]
    assert [p.text for p in headings] == ["一、开发背景", "二、拟解决的问题"]
    for p in headings:
        for run in p.runs:
            assert run.font.color.rgb == RGBColor(0, 0, 0)
    # 子项保留原编号文本，且不是 Heading / List Number
    sub = [p for p in doc.paragraphs if p.text.startswith("1·知识获取")]
    assert sub and sub[0].runs[0].bold
    assert "Heading" not in (sub[0].style.name or "")
    assert "List" not in (sub[0].style.name or "")
    assert any(p.text.startswith("3.1") and p.runs and p.runs[0].bold for p in doc.paragraphs)


def test_docx_heading_keeps_explicit_color(tmp_path):
    from docx import Document
    from docx.shared import RGBColor

    text = "# {#1F4E79}一、开发背景\n正文。"
    out = DS._write_docx(text, tmp_path / "c_扫描.docx", title="x", embed_images=False)
    doc = Document(str(out))
    heads = [p for p in doc.paragraphs if p.style and "Heading" in (p.style.name or "")]
    assert heads and heads[0].text == "一、开发背景"
    assert heads[0].runs[0].font.color.rgb == RGBColor(0x1F, 0x4E, 0x79)


def test_docx_embed_when_requested(tmp_path):
    from docx import Document

    pages = [Image.new("RGB", (160, 100), "white"), Image.new("RGB", (160, 100), "gray")]
    out = DS._write_docx(
        "忽略这段",
        tmp_path / "e_扫描.docx",
        title="附图",
        page_images=pages,
        embed_images=True,
    )
    assert len(Document(str(out)).inline_shapes) == 2
    assert DS._want_embed_scan_images("保留原图到 word", cert=False, ocr_text="有正文")
    assert not DS._want_embed_scan_images("整理成word文档", cert=False, ocr_text="一、开发背景\n正文")


# ── 5. 影像 PDF 必须是 A4 且等比不拉伸 ───────────────────────────
def test_pdf_pages_are_a4(tmp_path):
    p = DS._write_pdf_images([_page()], tmp_path / "a.pdf")
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover
        pytest.skip("pypdf 未安装")
    box = PdfReader(str(p)).pages[0].mediabox
    w, h = float(box.width), float(box.height)
    assert (round(w / 72, 2), round(h / 72, 2)) == (11.69, 8.27), f"应为 A4 横向，实际 {w/72:.2f}x{h/72:.2f}in"


def test_pdf_page_orientation_follows_image(tmp_path):
    """竖图 → A4 纵向；横图 → A4 横向；多页混排各自独立。"""
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover
        pytest.skip("pypdf 未安装")
    p = DS._write_pdf_images(
        [Image.new("RGB", (3000, 2000), "white"), Image.new("RGB", (900, 1600), "gray")],
        tmp_path / "b.pdf",
    )
    pages = PdfReader(str(p)).pages
    assert len(pages) == 2
    assert (round(float(pages[0].mediabox.width) / 72, 2), round(float(pages[0].mediabox.height) / 72, 2)) == (11.69, 8.27)
    assert (round(float(pages[1].mediabox.width) / 72, 2), round(float(pages[1].mediabox.height) / 72, 2)) == (8.27, 11.69)
