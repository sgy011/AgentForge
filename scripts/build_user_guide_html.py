"""把 docs/用户使用手册.md 转成单文件 HTML（图片内联 base64，便于分享/离线查看）。

用法：
    python scripts/build_user_guide_html.py
"""
from __future__ import annotations

import base64
import os
import re

import markdown

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MD = os.path.join(ROOT, "docs", "用户使用手册.md")
OUT = os.path.join(ROOT, "docs", "用户使用手册.html")

_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
         "gif": "image/gif", "svg": "image/svg+xml", "webp": "image/webp"}

CSS = """
:root{--teal:#0a8f7a;--ink:#1f2329;--muted:#86909c;--line:rgba(31,35,41,.1);}
*{box-sizing:border-box}
body{margin:0;font-family:-apple-system,"PingFang SC","Microsoft YaHei",system-ui,sans-serif;
     color:var(--ink);line-height:1.75;background:#f7f8fa;}
.wrap{max-width:960px;margin:0 auto;padding:40px 28px 80px;background:#fff;
      box-shadow:0 0 0 1px var(--line);min-height:100vh;}
h1{font-size:2rem;border-bottom:3px solid var(--teal);padding-bottom:.4em;margin-top:0}
h2{font-size:1.45rem;margin-top:2.4em;padding-left:.5em;border-left:4px solid var(--teal)}
h3{font-size:1.15rem;margin-top:1.8em;color:#067a68}
img{max-width:100%;height:auto;display:block;margin:1.2em auto;border-radius:10px;
    box-shadow:0 6px 22px rgba(15,40,55,.12);border:1px solid var(--line)}
table{border-collapse:collapse;width:100%;margin:1.2em 0;font-size:.94rem}
th,td{border:1px solid var(--line);padding:.55em .8em;text-align:left;vertical-align:top}
th{background:#eef7f5;font-weight:600}
tr:nth-child(even) td{background:#fafbfc}
code{background:#eef1f3;padding:.15em .4em;border-radius:4px;font-size:.9em;
     font-family:"SFMono-Regular",Consolas,monospace}
pre{background:#1a2332;color:#e8edf4;padding:16px 18px;border-radius:10px;overflow:auto;line-height:1.5}
pre code{background:none;color:inherit;padding:0}
blockquote{margin:1.2em 0;padding:.7em 1.1em;border-left:4px solid var(--teal);
           background:#f2faf8;border-radius:0 8px 8px 0;color:#33555a}
a{color:var(--teal);text-decoration:none}
a:hover{text-decoration:underline}
hr{border:none;border-top:1px solid var(--line);margin:2.4em 0}
ul,ol{padding-left:1.5em}
li{margin:.3em 0}
"""

IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")


def inline_images(md_text: str) -> str:
    """把 Markdown 图片引用替换成 base64 data URI。"""
    def rep(m: "re.Match[str]") -> str:
        alt, rel = m.group(1), m.group(2)
        if rel.startswith(("http://", "https://", "data:")):
            return m.group(0)
        path = os.path.join(ROOT, "docs", rel)
        if not os.path.isfile(path):
            print(f"  [警告] 图片缺失，保持原引用: {rel}")
            return m.group(0)
        ext = os.path.splitext(path)[1].lstrip(".").lower()
        mime = _MIME.get(ext, "image/png")
        with open(path, "rb") as fh:
            b64 = base64.b64encode(fh.read()).decode("ascii")
        print(f"  [内联] {rel}  ({os.path.getsize(path) // 1024} KB)")
        return f"![{alt}](data:{mime};base64,{b64})"

    return IMG_RE.sub(rep, md_text)


def main() -> None:
    if not os.path.isfile(MD):
        raise SystemExit(f"找不到源文件: {MD}")
    md_text = open(MD, encoding="utf-8").read()
    print(f"读取 {MD} ({len(md_text)} 字符)")
    md_inlined = inline_images(md_text)
    body = markdown.markdown(md_inlined, extensions=["tables", "fenced_code", "toc"])
    html = (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n<head>\n<meta charset="UTF-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        "<title>AgentForge 使用手册</title>\n"
        f"<style>{CSS}</style>\n</head>\n<body><div class=\"wrap\">\n"
        f"{body}\n</div></body></html>"
    )
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(html)
    print(f"写出 {OUT} ({os.path.getsize(OUT) // 1024} KB)")


if __name__ == "__main__":
    main()
