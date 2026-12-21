"""把 docs/用户使用手册.md 转成 docx 转换器友好的 HTML（写作管线 Stage 2 产物）。

与 build_user_guide_html.py 的区别：
  - 面向 html-to-docx 转换器，遵守其硬约束
    （禁止 grid / dl、图题用独立 <p> 而非 <figcaption>、CSS 变量全用 var()）
  - 顶部封面 + 目录 + 两篇正文结构
用法：
    python scripts/build_user_guide_docx_html.py
"""
from __future__ import annotations

import html
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MD = os.path.join(ROOT, "docs", "用户使用手册.md")
RID = "req-20261010-usrguide-v2"
OUT = os.path.join(ROOT, "output", RID, "stage2", "formatted-AgentForge用户使用手册.html")

# ---------------------------------------------------------------- CSS
CSS = """
:root {
  --page-content-width: var(--layout-maxContentWidth, 15.6cm);
  --fs-title: var(--typography-fontSize-title, 24pt);
  --fs-h1: var(--typography-fontSize-h1, 18pt);
  --fs-h2: var(--typography-fontSize-h2, 15pt);
  --fs-h3: var(--typography-fontSize-h3, 13pt);
  --fs-h4: var(--typography-fontSize-h3, 13pt);
  --fs-body: var(--typography-fontSize-body, 11pt);
  --fs-small: var(--typography-fontSize-small, 9pt);
  --ff-heading: var(--typography-fontFamily-heading, "苹方-简", "微软雅黑", sans-serif);
  --ff-body: var(--typography-fontFamily-body, "苹方-简", "微软雅黑", sans-serif);
  --ff-mono: var(--typography-fontFamily-code, "JetBrains Mono", Consolas, monospace);
  --lh-body: var(--typography-lineHeight-body, 1.7);
  --lh-heading: var(--typography-lineHeight-heading, 1.3);
  --fw-bold: var(--typography-fontWeight-heading, 600);
  --fw-normal: var(--typography-fontWeight-body, 400);
  --color-primary: var(--color-primary, #2563EB);
  --color-text: var(--color-text, #111827);
  --color-muted: var(--color-textSecondary, #6B7280);
  --color-border: var(--color-border, #E5E7EB);
  --color-bg: var(--color-background, #FFFFFF);
  --color-highlight: var(--color-codeBackground, #F9FAFB);
  --spacing-paragraph: var(--spacing-paragraphAfter, 0.5em);
  --spacing-section: var(--spacing-sectionGap, 2em);
  --spacing-block: var(--spacing-listItemGap, 1em);
  --margin-page: var(--layout-marginTop, 2.5cm);
  --sp-xs: 0.25em;
  --sp-sm: 0.4em;
  --sp-md: 0.6em;
  --sp-lg: 0.8em;
  --sp-xl: 3em;
  --color-info: #2563EB;
  --color-info-bg: #EFF6FF;
  --color-warning: #D97706;
  --color-warning-bg: #FFFBEB;
  --color-entry: #0A8F7A;
  --color-entry-bg: #EAF7F4;
}

* { box-sizing: border-box; margin: 0; padding: 0; }

body {
  font-family: var(--ff-body);
  font-size: var(--fs-body);
  line-height: var(--lh-body);
  color: var(--color-text);
  background: var(--color-bg);
  max-width: var(--page-content-width);
  margin-left: auto;
  margin-right: auto;
  padding: var(--margin-page) 0;
}

h1, h2, h3, h4 {
  font-family: var(--ff-heading);
  line-height: var(--lh-heading);
  font-weight: var(--fw-bold);
  color: var(--color-text);
  margin-top: var(--spacing-section);
  margin-bottom: var(--spacing-paragraph);
}
h1 { font-size: var(--fs-h1); }
h2 { font-size: var(--fs-h2); }
h3 { font-size: var(--fs-h3); }
h4 { font-size: var(--fs-h4); }

p {
  margin-bottom: var(--spacing-paragraph);
  text-align: left;
  color: var(--color-text);
  font-size: var(--fs-body);
  font-family: var(--ff-body);
}

ul, ol { padding-left: var(--spacing-section); margin-bottom: var(--spacing-paragraph); }
li {
  margin-bottom: var(--sp-sm);
  color: var(--color-text);
  font-size: var(--fs-body);
  font-family: var(--ff-body);
}

table { border-collapse: collapse; width: 100%; margin-bottom: var(--spacing-section); }
th, td {
  padding: var(--spacing-paragraph) var(--sp-lg);
  border: 1px solid var(--color-border);
  font-size: var(--fs-body);
  font-family: var(--ff-body);
  color: var(--color-text);
  text-align: left;
}
th { font-weight: var(--fw-bold); background: var(--color-highlight); }
caption {
  font-size: var(--fs-small);
  margin-bottom: var(--sp-sm);
  text-align: left;
  color: var(--color-muted);
}

figure { margin: var(--spacing-section) 0; text-align: center; }
figure img { max-width: 100%; height: auto; }
.fig-cap {
  font-size: var(--fs-small);
  color: var(--color-muted);
  text-align: center;
  margin-top: var(--sp-sm);
  margin-bottom: var(--spacing-section);
  font-family: var(--ff-body);
}

code, pre {
  font-family: var(--ff-mono);
  font-size: var(--fs-small);
  background: var(--color-highlight);
}
code { padding: var(--sp-xs) var(--sp-sm); }
pre {
  padding: var(--sp-lg);
  margin-bottom: var(--spacing-paragraph);
  overflow-x: auto;
  line-height: 1.4;
}

.doc-toc {
  margin-bottom: var(--spacing-section);
  padding: var(--spacing-block);
  background: var(--color-highlight);
}
.toc-title {
  font-weight: var(--fw-bold);
  font-size: var(--fs-h3);
  margin-bottom: var(--spacing-paragraph);
  text-align: left;
  color: var(--color-text);
}
.toc-list, .toc-list ol, .toc-list ul { list-style: none; list-style-type: none; padding-left: var(--sp-lg); }
.toc-list li { margin-bottom: var(--sp-sm); text-indent: 0; }
.toc-list a { color: var(--color-primary); text-decoration: none; }

.cover-eyebrow {
  text-align: center;
  font-size: var(--fs-small);
  color: var(--color-muted);
  margin-bottom: var(--sp-xl);
  font-family: var(--ff-body);
}
section[role="cover"] > h1 {
  text-align: center;
  font-size: var(--fs-title);
  margin-top: var(--spacing-section);
  margin-bottom: var(--sp-md);
  color: var(--color-text);
}
.cover-subtitle {
  text-align: center;
  font-size: var(--fs-h3);
  color: var(--color-muted);
  margin-bottom: var(--sp-xl);
  font-family: var(--ff-body);
}
.cover-info { width: 78%; margin-left: auto; margin-right: auto; }
.cover-info td {
  border: none;
  padding: var(--sp-sm) var(--spacing-paragraph);
  font-size: var(--fs-body);
}
.cover-info td:first-child { color: var(--color-muted); width: 34%; text-align: right; }
.cover-info td:last-child { color: var(--color-text); font-weight: var(--fw-bold); text-align: left; }

.note {
  border-left: 3px solid var(--color-info);
  background: var(--color-info-bg);
  padding: var(--sp-md) var(--sp-lg);
  margin-bottom: var(--spacing-paragraph);
  color: var(--color-text);
  font-size: var(--fs-body);
}
.warn {
  border-left: 3px solid var(--color-warning);
  background: var(--color-warning-bg);
  padding: var(--sp-md) var(--sp-lg);
  margin-bottom: var(--spacing-paragraph);
  color: var(--color-text);
  font-size: var(--fs-body);
}
.platform {
  border-left: 3px solid var(--color-entry);
  background: var(--color-entry-bg);
  padding: var(--sp-md) var(--sp-lg);
  margin-bottom: var(--spacing-paragraph);
  color: var(--color-text);
  font-size: var(--fs-body);
}

.doc-footer {
  margin-top: var(--spacing-section);
  color: var(--color-muted);
  font-size: var(--fs-small);
  text-align: left;
}
"""


# ---------------------------------------------------------------- helpers
def inline(t: str) -> str:
    """行内标记：`code` **bold** *em* [a](b) → HTML。"""
    t = html.escape(t, quote=False)
    t = re.sub(r"`([^`]+)`", r"<code>\1</code>", t)
    t = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", t)
    t = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", t)
    t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"<a href='\2'>\1</a>", t)
    return t


def link(href: str) -> str:
    return href


# ---------------------------------------------------------------- build
def build_body(md: str) -> str:
    out: list[str] = []
    lines = md.split("\n")
    i = 0
    n = len(lines)
    h2_seen: set[str] = set()
    in_code = False
    code_buf: list[str] = []
    list_mode: str | None = None
    tbl_buf: list[str] = []
    para_buf: list[str] = []

    def flush_para():
        if para_buf:
            out.append("<p>" + inline(" ".join(para_buf)) + "</p>")
            para_buf.clear()

    def flush_list():
        nonlocal list_mode
        if list_mode:
            out.append(f"</{list_mode}>")
            list_mode = None

    def flush_table():
        if not tbl_buf:
            return
        rows = [r for r in tbl_buf if r.strip()]
        if len(rows) >= 2:
            def cells(r):
                return [c.strip() for c in r.strip().strip("|").split("|")]
            head = cells(rows[0])
            out.append("<table>")
            out.append("<thead><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead>")
            out.append("<tbody>")
            for r in rows[2 if set(rows[1].replace("|", "").replace("-", "").replace(":", "").strip()) == set() else 1:]:
                out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in cells(r)) + "</tr>")
            out.append("</tbody></table>")
        tbl_buf.clear()

    while i < n:
        ln = lines[i]
        s = ln.strip()

        # 代码块
        if s.startswith("```"):
            flush_para(); flush_list(); flush_table()
            if in_code:
                out.append("<pre>" + html.escape("\n".join(code_buf)) + "</pre>")
                code_buf.clear()
                in_code = False
            else:
                in_code = True
            i += 1
            continue
        if in_code:
            code_buf.append(ln)
            i += 1
            continue

        # 表格
        if s.startswith("|") and s.endswith("|"):
            flush_para(); flush_list()
            tbl_buf.append(s)
            i += 1
            continue
        else:
            flush_table()

        # 分隔线
        if s in ("---", "***", "___"):
            flush_para(); flush_list()
            i += 1
            continue

        # 标题
        m = re.match(r"^(#{1,4})\s+(.*)$", s)
        if m:
            flush_para(); flush_list()
            lvl = len(m.group(1))
            txt = m.group(2).strip()
            if lvl >= 2:
                out.append(f"<h{lvl}>{inline(txt)}</h{lvl}>")
            i += 1
            continue

        # 图片
        m = re.match(r"^!\[([^\]]*)\]\(([^)]+)\)$", s)
        if m:
            flush_para(); flush_list()
            alt, src = m.group(1), m.group(2)
            # Markdown 里是 guide-shots-v2/xxx.png，实际图片放在同级的 images/ 下，
            # 供 html-to-docx 通过 dirname(html) 定位
            src = "images/" + os.path.basename(src)
            out.append(f"<figure><img src=\"{src}\" alt=\"{html.escape(alt)}\"></figure>")
            i += 1
            continue

        # 引用块
        if s.startswith(">"):
            flush_para(); flush_list()
            buf = []
            while i < n and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip()[1:].strip())
                i += 1
            text = " ".join(x for x in buf if x)
            cls = "warn" if ("⚠️" in text or "注意" in text[:6]) else (
                "platform" if "💡" in text else "note")
            text = text.replace("⚠️", "").replace("💡", "").strip()
            out.append(f'<p class="{cls}">&nbsp;&nbsp;{inline(text)}</p>')
            continue

        # 列表
        m = re.match(r"^([-*]|\d+\.)\s+(.*)$", s)
        if m:
            flush_para()
            want = "ul" if m.group(1) in ("-", "*") else "ol"
            if list_mode != want:
                flush_list()
                out.append(f"<{want}>")
                list_mode = want
            out.append(f"<li>{inline(m.group(2))}</li>")
            i += 1
            continue

        # 空行
        if not s:
            flush_para(); flush_list()
            i += 1
            continue

        # 普通段落
        flush_list()
        para_buf.append(s)
        i += 1

    flush_para(); flush_list(); flush_table()
    return "\n".join(out)


def main() -> None:
    md = open(MD, encoding="utf-8").read()
    # 去掉顶部 H1 与其后的元信息引用块（信息已写入封面，避免正文重复）
    body_md = md
    body_md = re.sub(r"^# .*?\n", "", body_md, count=1)
    # 连续以 ">" 开头（含空行分隔的续行）的整块
    body_md = re.sub(r"^(?:>.*\n|\n)+?(?=---)", "", body_md, count=1)
    # 目录块在 docx 里由 Word 导航替代，正文不再保留静态目录
    body_md = re.sub(r"^## 目录\n.*?(?=\n---\n)", "", body_md, count=1, flags=re.S)
    out_html = build_body(body_md)

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta name="docx-page-size" content="A4">
<title>AgentForge 使用手册（电脑网页版 + 手机网页版）</title>
<style>{CSS}</style>
</head>
<body>

<section role="cover">
  <p class="cover-eyebrow">TOOLSTACK · 平台手册</p>
  <h1>AgentForge 使用手册</h1>
  <p class="cover-subtitle">电脑网页版 + 手机网页版</p>
  <table class="cover-info">
    <thead>
      <tr><th>项目</th><th>内容</th></tr>
    </thead>
    <tbody>
      <tr><td>访问地址</td><td>http://47.250.90.197:5500</td></tr>
      <tr><td>体验账号</td><td>demo@qq.com / Demo1234</td></tr>
      <tr><td>手册版本</td><td>2026-10-10（第 2 版）</td></tr>
      <tr><td>截图来源</td><td>线上生产环境</td></tr>
    </tbody>
  </table>
</section>

<section role="body" data-page-restart="1">
  <div class="doc-main">
{out_html}
  </div>
</section>

</body>
</html>
"""
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write(html_doc)
    print(f"写出 {OUT} ({os.path.getsize(OUT) // 1024} KB)")
    print("h2 =", len(re.findall(r"<h2", html_doc)),
          "| h3 =", len(re.findall(r"<h3", html_doc)),
          "| table =", len(re.findall(r"<table>", html_doc)),
          "| img =", len(re.findall(r"<img ", html_doc)))


if __name__ == "__main__":
    main()
