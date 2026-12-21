# -*- coding: utf-8 -*-
"""简历「原位保版式改写」核验脚本。

用法：
    python scripts/check_resume_inplace.py <简历.docx> [--out <输出.docx>]

做三件事：
1. 走真实业务链路（tools.research.analyze_project_or_resume，analysis_type=resume）
2. 比对输入/输出的**版式指纹**（元素序列 / 几何 / 媒体哈希）
3. 打印表格、列宽、图片、run 格式是否与原件一致，并抽样对照前后文字
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _structure(path: Path) -> dict:
    from docx import Document
    from docx.oxml.ns import qn

    d = Document(str(path))
    tbl = []
    for t in d.tables:
        tbl.append(
            {
                "rows": len(t.rows),
                "cols": len(t.columns),
                "cells": len(t._tbl.findall(".//" + qn("w:tc"))),
                "grid": [g.get(qn("w:w")) for g in t._tbl.findall(".//" + qn("w:gridCol"))],
            }
        )
    s = d.sections[0]
    return {
        "tables": tbl,
        "paragraphs": len(d.element.body.findall(".//" + qn("w:p"))),
        "images": len(d.inline_shapes),
        "margins": (s.left_margin, s.right_margin, s.top_margin, s.bottom_margin),
        "page": (s.page_width, s.page_height),
    }


def _blocks_text(path: Path) -> list[str]:
    from docx import Document

    from tools.docx_inplace_fill import collect_blocks

    blocks, _h, ro = collect_blocks(Document(str(path)))
    out = [b["text"] for b in blocks]
    return out, [b["text"] for b in ro]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("docx")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    src = Path(args.docx).resolve()
    if not src.is_file():
        print("找不到文件：%s" % src)
        return 2

    before_text, ro_text = _blocks_text(src)
    before = _structure(src)
    print("=" * 74)
    print("输入：%s" % src.name)
    print("  表格：%s" % before["tables"])
    print("  段落：%d   图片：%d" % (before["paragraphs"], before["images"]))
    print("  可改写块 %d 个，只读块 %d 个" % (len(before_text), len(ro_text)))

    from services.codec_fix import ensure_zip_codecs

    ensure_zip_codecs()

    from config import bind_request_user

    bind_request_user(1)  # 本地自测固定写到 user_1 目录

    from tools.research import analyze_project_or_resume

    res = analyze_project_or_resume(
        file_path=str(src),
        analysis_type="resume",
        title_hint=src.stem,
        output_stem=src.stem,
    )
    print("\n" + "=" * 74)
    print("改写结果：")
    print("  format_preserved = %s" % res.get("format_preserved"))
    print("  inplace_stats    = %s" % res.get("inplace_stats"))
    print("  message          = %s" % res.get("message"))

    out_path = Path(res.get("docx_path") or "")
    if not out_path.is_file():
        print("!! 未拿到输出文件")
        return 1
    if args.out:
        import shutil

        shutil.copy2(out_path, args.out)
        out_path = Path(args.out)

    # —— 版式指纹比对 ——
    from tools.docx_inplace_fill import layout_fingerprint

    fa = layout_fingerprint(src.read_bytes())
    fb = layout_fingerprint(out_path.read_bytes())
    checks = [
        ("包结构（部件清单）", fa["parts"] == fb["parts"]),
        ("媒体文件哈希（照片等）", fa["media"] == fb["media"]),
        ("元素序列（表格/单元格/段落/run 数量）", fa["tags"] == fb["tags"]),
        ("页面与表格几何", fa["geometry"] == fb["geometry"]),
    ]
    after = _structure(out_path)
    checks.append(("表格行列与列宽", before["tables"] == after["tables"]))
    checks.append(("页面边距", before["margins"] == after["margins"]))
    checks.append(("内嵌图片数量", before["images"] == after["images"]))

    print("\n" + "=" * 74)
    print("版式一致性：")
    ok = True
    for name, good in checks:
        print("  %s %s" % ("OK  " if good else "FAIL", name))
        ok = ok and good

    after_text, _ = _blocks_text(out_path)
    changed = [
        (a, b)
        for a, b in zip(before_text, after_text)
        if a != b
    ]
    print("\n块数：%d → %d；文字有变化的块：%d 个" % (len(before_text), len(after_text), len(changed)))
    for a, b in changed[:6]:
        print("  - 原：%s" % a[:70])
        print("    新：%s" % b[:70])

    print("\n结论：%s" % ("版式完整保留 ✅" if ok else "版式被改动 ❌"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
