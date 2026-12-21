# -*- coding: utf-8 -*-
"""One-shot: move flat 02_frameworks/*.md into category subdirs."""
from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from services.github_ai_taxonomy import classify_github_project, label_of_category


def main() -> None:
    root = Path(__file__).resolve().parents[1] / "workspace" / "zsk" / "wiki" / "02_frameworks"
    moved = []
    for f in list(root.glob("*.md")):
        text = f.read_text(encoding="utf-8", errors="ignore")
        title_m = re.search(r'^title:\s*["\']?(.+?)["\']?\s*$', text, re.M)
        title = title_m.group(1).strip() if title_m else f.stem
        hm = re.search(r"^#\s+(.+)$", text, re.M)
        if hm:
            title = hm.group(1).strip()
        summary = ""
        sm = re.search(r"##\s*核心摘要\s*\n(.+)", text)
        if sm:
            summary = sm.group(1).strip()[:400]
        lang_m = re.search(r"\*\*Language\*\*[：:]\s*([^\n]+)", text)
        lang = lang_m.group(1).strip() if lang_m else ""
        url_m = re.search(r"^url:\s*(.+)$", text, re.M)
        url = url_m.group(1).strip() if url_m else ""
        cat = classify_github_project(
            title=title, summary=summary, language=lang, url=url
        )
        dest_dir = root / cat
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / f.name
        if "github_category:" not in text:
            text2 = re.sub(
                r"(tags:\s*\[[^\]]*\]\s*\n)",
                rf"\1github_category: {cat}\n",
                text,
                count=1,
            )
            if text2 == text:
                text2 = re.sub(
                    r"^---\s*\n",
                    f"---\ngithub_category: {cat}\n",
                    text,
                    count=1,
                )
            text = text2
        if "**类型**：" not in text and "**Language**" in text:
            text = re.sub(
                r"(\*\*Language\*\*[：:][^\n]*\n)",
                rf"\1**类型**：{label_of_category(cat)}\n",
                text,
                count=1,
            )
        dest.write_text(text, encoding="utf-8")
        if dest.resolve() != f.resolve():
            f.unlink()
        moved.append((cat, label_of_category(cat), title))

    print("moved", len(moved))
    for k, v in Counter(x[0] for x in moved).most_common():
        print(k, label_of_category(k), v)
    for cat, lab, title in moved:
        print(f"  [{lab}] {title}")


if __name__ == "__main__":
    main()
