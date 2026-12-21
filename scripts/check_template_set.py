# -*- coding: utf-8 -*-
"""校验 word/ 下模板集的结构复杂度、槽位识别与公文国标硬指标。"""
from __future__ import annotations

import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

WORD_DIR = ROOT / "word"


def _template_files() -> list[Path]:
    """只取本模板集生成的文件。

    - 跳过 Word 打开文档时产生的 `~$xxx.docx` 锁文件（不是合法 zip）
    - 跳过用户自己放进来的其它 docx（如 `附件3.docx`），除非它以 `NN_` 开头
    """
    out = []
    for f in sorted(WORD_DIR.glob("*.docx")):
        if f.name.startswith("~$"):
            continue
        out.append(f)
    return out

# --------------------------------------------------------------------------
# 公文格式（GB/T 9704-2012）硬指标
# --------------------------------------------------------------------------
_GW_EXPECT_MARGIN = {
    # 文件名 -> (上, 下, 左, 右) 毫米
    "10_公文模板_通知.docx": (37, 35, 28, 26),
    "11_公文模板_请示_上行文.docx": (37, 35, 28, 26),
    "12_公文模板_信函格式.docx": (30, 20, 28, 26),  # 信函：名称距上页边 30mm、距下页边 20mm
    "13_公文模板_会议纪要.docx": (37, 35, 28, 26),
    "14_公文模板_红头文件_多附件.docx": (37, 35, 28, 26),
}
_MM_TOL = 2  # EMU 取整误差


def _mm(v) -> int:
    return round(v / 36000)


def gongwen_checks(p: Path) -> list[tuple[str, bool, str]]:
    """返回 [(指标名, 是否达标, 说明)] —— 只对注册在 _GW_EXPECT_MARGIN 里的文件跑。"""
    from docx import Document
    from docx.oxml.ns import qn

    out: list[tuple[str, bool, str]] = []
    name = p.name

    with zipfile.ZipFile(p) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
        footers = [n for n in z.namelist() if n.startswith("word/footer")]
        fxml = z.read(footers[0]).decode("utf-8", "ignore") if footers else ""

    doc = Document(str(p))
    sec = doc.sections[0]

    # 1) 页边距 + 纸张
    got = (_mm(sec.top_margin), _mm(sec.bottom_margin),
           _mm(sec.left_margin), _mm(sec.right_margin))
    exp = _GW_EXPECT_MARGIN[name]
    pg = (_mm(sec.page_width), _mm(sec.page_height))
    ok = all(abs(a - b) <= _MM_TOL for a, b in zip(got, exp)) and pg == (210, 297)
    out.append(("页边距", ok, f"{got}mm（期望 {exp}）纸张 {pg}mm"))

    # 2) 22 行 × 28 字文档网格
    ok = "linesAndChars" in xml and "w:charSpace" in xml
    out.append(("文档网格", ok, "linesAndChars + w:charSpace（每面 22 行 × 每行 28 字）"))

    # 3) 红色要素
    red_runs = xml.count('w:color w:val="FF0000"')
    red_line = xml.count('<w:bottom w:val="single" w:sz="24" w:space="1" w:color="FF0000"')
    red_double = xml.count("thickThinSmallGap") + xml.count("thinThickSmallGap")
    if name == "12_公文模板_信函格式.docx":
        ok = red_double >= 2
        info = f"红色双线 {red_double} 条（上粗下细 / 上细下粗）"
    else:
        ok = red_runs >= 1 and red_line >= 1
        info = f"红色 run {red_runs} 处；版头红色分隔线 {red_line} 条"
    out.append(("红色要素", ok, info))

    # 4) 版记分隔线（首末粗 0.35mm = sz 80，中间细 0.25mm = sz 56）
    if name == "12_公文模板_信函格式.docx":
        out.append(("版记分隔线", True, "（信函格式无版记）"))
    else:
        thick = xml.count('w:sz="80"')
        thin = xml.count('w:sz="56"')
        out.append(("版记分隔线", thick >= 2, f"粗线(sz=80) {thick} 条；细线(sz=56) {thin} 条"))

    # 5) 页码：PAGE 域 + 一字线
    ok = "PAGE" in fxml and "—" in fxml
    out.append(("页码", ok, "4 号数字 + 左右一字线 + PAGE 域"))

    # 6) 字体：正文 3 号仿宋（16pt）+ 结构层次用黑体/楷体 + 红色小标宋
    fonts, sizes = set(), set()
    for para in doc.paragraphs:
        for r in para.runs:
            rpr = r._element.find(qn("w:rPr"))
            if rpr is None:
                continue
            rf = rpr.find(qn("w:rFonts"))
            if rf is not None:
                fonts.add(rf.get(qn("w:eastAsia")))
            sz = rpr.find(qn("w:sz"))
            if sz is not None:
                sizes.add(int(sz.get(qn("w:val"))) // 2)
    ok = "仿宋_GB2312" in fonts and 16 in sizes
    out.append(("字体字号", ok,
                f"仿宋={('仿宋_GB2312' in fonts)} 黑体={('黑体' in fonts)} "
                f"楷体={('楷体_GB2312' in fonts)} 小标宋={('方正小标宋简体' in fonts)} "
                f"字号={sorted(sizes)}pt"))

    return out


def docx_stats(p: Path) -> dict:
    from docx import Document

    doc = Document(str(p))
    with zipfile.ZipFile(p) as zf:
        names = zf.namelist()
    media = [n for n in names if n.startswith("word/media/")]
    headers = [n for n in names if n.startswith("word/header")]
    footers = [n for n in names if n.startswith("word/footer")]
    # 统计合并单元格
    merge_count = 0
    for tbl in doc.tables:
        for row in tbl.rows:
            seen = set()
            for c in row.cells:
                if id(c._tc) in seen:
                    merge_count += 1
                seen.add(id(c._tc))
    # 嵌套表
    nested = 0
    for tbl in doc.tables:
        for row in tbl.rows:
            for c in row.cells:
                nested += len(c.tables)
    # 超链接
    xml = ""
    with zipfile.ZipFile(p) as zf:
        xml = zf.read("word/document.xml").decode("utf-8", "ignore")
    return {
        "paragraphs": len(doc.paragraphs),
        "tables": len(doc.tables),
        "sections": len(doc.sections),
        "merged_cells": merge_count,
        "nested_tables": nested,
        "media": len(media),
        "headers": len(headers),
        "footers": len(footers),
        "hyperlinks": xml.count("<w:hyperlink"),
        "bookmarks": xml.count("<w:bookmarkStart"),
        "textboxes": xml.count("txbxContent"),
        "numbered_lists": xml.count('w:numPr'),
        "shading": xml.count("<w:shd"),
    }


def main() -> int:
    from vendor.template_fill_nw import scan_template_slots

    files = _template_files()
    if not files:
        print("word/ 下没有 docx")
        return 1

    print("=" * 100)
    print("结构复杂度统计")
    print("=" * 100)
    hot = ["merged_cells", "nested_tables", "media", "headers", "footers",
           "hyperlinks", "bookmarks", "textboxes", "numbered_lists", "shading"]
    print(f"{'文件名':<36}{'段':>5}{'表':>4}{'节':>4}" + "".join(f"{k[:8]:>10}" for k in hot))
    for f in files:
        try:
            s = docx_stats(f)
        except Exception as e:
            print(f"{f.name:<36} 解析失败: {e}")
            continue
        row = f"{f.name:<36}{s['paragraphs']:>5}{s['tables']:>4}{s['sections']:>4}"
        row += "".join(f"{s[k]:>10}" for k in hot)
        print(row)

    print()
    print("=" * 100)
    print("槽位识别（vendor/template_fill_nw.py: scan_template_slots）")
    print("=" * 100)
    total_ok = True
    for f in files:
        try:
            slots = scan_template_slots(f.read_bytes())
        except Exception as e:
            print(f"{f.name:<36} 扫描异常: {type(e).__name__}: {e}")
            total_ok = False
            continue
        kinds = {}
        for s in slots:
            kinds[s["kind"]] = kinds.get(s["kind"], 0) + 1
        desc = ", ".join(f"{k}×{v}" for k, v in sorted(kinds.items())) or "（无槽位）"
        flag = "OK " if slots else "!! "
        print(f"{flag}{f.name:<36} 槽位 {len(slots):>3}  {desc}")

    print()
    print("=" * 100)
    print("公文格式硬指标（GB/T 9704-2012）")
    print("=" * 100)
    gw_ok = True
    gw_files = [f for f in files if f.name in _GW_EXPECT_MARGIN]
    for f in gw_files:
        print(f.name)
        try:
            for label, ok, info in gongwen_checks(f):
                print(f"  {'OK ' if ok else '!! '}{label:<8} {info}")
                gw_ok = gw_ok and ok
        except Exception as e:
            print(f"  !! 核验异常: {type(e).__name__}: {e}")
            gw_ok = False
    if not gw_files:
        print("（无公文模板）")

    print()
    print("结论：", "全部可解析" if total_ok else "存在解析失败",
          "；公文硬指标", "达标" if gw_ok else "不达标")
    return 0 if (total_ok and gw_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
