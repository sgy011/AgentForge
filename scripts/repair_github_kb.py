# -*- coding: utf-8 -*-
"""回扫已入库的 GitHub README 文档，修复历史渲染问题。

两类问题：
1. 生成摘要时未先剥离 HTML，导致 `<p align="center"` 这类标签的 `>` 被清洗吞掉，
   页面上显示成一串残缺标签文本；
2. README 里的相对路径图片（docs/images/x.png）在页面上必然 404 破图。

用法：
    python scripts/repair_github_kb.py            # 修复本地 workspace
    python scripts/repair_github_kb.py --dry-run  # 只报不写
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    ap = argparse.ArgumentParser(description="修复 GitHub README 入库文档的摘要与图片")
    ap.add_argument("--root", default="", help="知识库根目录（默认 workspace/zsk）")
    ap.add_argument("--dry-run", action="store_true", help="只统计不写盘")
    args = ap.parse_args()

    from services.ai_kb_monitor import _zsk_root, repair_github_kb_docs

    if args.dry_run:
        # 通过临时副本统计：直接调用后回滚不方便，改为逐个文件检测差异
        from services.ai_kb_monitor import _abs_github_images, _strip_html, _heuristic_key_points
        import re

        root = Path(args.root).resolve() if args.root else _zsk_root()
        scanned = would_summary = would_images = 0
        for base in (root / "wiki" / "02_frameworks", root / "raw" / "github"):
            if not base.is_dir():
                continue
            for p in base.rglob("*.md"):
                scanned += 1
                try:
                    text = p.read_text(encoding="utf-8", errors="ignore")
                except OSError:
                    continue
                if "source_id: github_ai_md" not in text:
                    continue
                new_text = text
                url_m = re.search(r"(?m)^url:\s*(\S+)", text)
                if url_m:
                    fixed = _abs_github_images(new_text, url_m.group(1).strip())
                    if fixed != new_text:
                        would_images += 1
                        new_text = fixed
                if "## README 说明" in new_text:
                    pre, _, rest = new_text.partition("## README 说明")
                    body = rest.split("\n", 1)[1] if "\n" in rest else ""
                    readme_body = re.split(r"(?m)^## 标签\s*$", body, maxsplit=1)[0]
                    title_m = re.search(r"(?m)^title:\s*(.+)$", text)
                    title = (title_m.group(1).strip().strip('"') if title_m else "") or ""
                    s = re.sub(r"^#+\s.*$", "", readme_body, flags=re.M)
                    s = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", s)
                    s = _strip_html(s)
                    s = re.sub(r"[*`>]", "", s)
                    s = re.sub(r"\n{2,}", "\n", s).strip()[:800]
                    if s:
                        kp = _heuristic_key_points(title, s, kind="github")
                        rebuilt = re.sub(
                            r"(?ms)^## 核心摘要\s*$.*?(?=^## 关键要点\s*$)",
                            "## 核心摘要\n" + s + "\n\n",
                            new_text,
                            count=1,
                        )
                        rebuilt = re.sub(
                            r"(?ms)^## 关键要点\s*$.*?(?=^## README 说明)",
                            "## 关键要点\n" + kp + "\n\n",
                            rebuilt,
                            count=1,
                        )
                        if rebuilt != new_text:
                            would_summary += 1
        print(
            f"[dry-run] 扫描 {scanned} 篇；待修摘要 {would_summary} 篇；待修图片 {would_images} 篇"
        )
        return 0

    root = Path(args.root).resolve() if args.root else None
    rep = repair_github_kb_docs(root)
    print(
        f"扫描 {rep['scanned']} 篇；修复摘要 {rep['fixed_summary']} 篇；修复图片 {rep['fixed_images']} 篇"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
