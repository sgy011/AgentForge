# -*- coding: utf-8 -*-
"""知识整理：根据试卷/学习资料整理成小白可读的学习讲义，导出 Word + 左目录右正文 HTML（约 1:10）。"""
from __future__ import annotations

import html
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from openai import OpenAI
import httpx

from config import (
    DASHSCOPE_API_KEY,
    DOWNLOAD_DIR,
    IMAGE_GEN_API_KEY,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_TEMPERATURE,
    LLM_TIMEOUT,
    ORGANIZE_ILLUSTRATE_MAX,
)
from tools.file_utils import ensure_unique, public_result, resolve_local_path, safe_stem
from tools.md_docx import markdown_to_docx_bytes

_TEXT_EXT = {
    ".txt",
    ".md",
    ".markdown",
    ".csv",
    ".json",
    ".html",
    ".htm",
    ".xml",
    ".rst",
}
_DOC_EXT = {".docx", ".pdf", ".pptx", ".ppt", ".doc"}
_MAX_SOURCE_CHARS = 28000
_MAX_PER_FILE = 10000

_SYSTEM = """你是资深考试辅导老师。任务：根据用户上传的历年考试试卷及相关学习文件，
整理成一份「小白也能看懂」的系统学习讲义，学完应能应试。

硬性要求：
1. 用通俗中文；术语先白话解释，再给正式说法。
2. 必须使用 Markdown 标题（# / ## / ###），便于生成左侧目录（HTML 左目录:右正文≈1:10）。
3. 必须覆盖以下模块（可按材料微调标题，但不要空壳、不要省略核心块）：
   - # 总标题（科目/考试名 +「系统学习讲义」）
   - ## 一、考什么（范围与目标）
   - ## 二、知识地图（整体框架，可用列表/分层提纲）
   - ## 三、考点精讲（按考点分 ###：是什么、为什么、怎么记、易错点）
   - ## 四、例题精讲（题干→思路→答案→踩坑；优先取材于试卷）
   - ## 五、速记口诀与对比表
   - ## 六、冲刺计划（7 天或 14 天可执行安排 + 考前急救要点）
4. 忠实于材料：能归纳的考点要写出；材料没有的不要编造具体年份/分值。
5. 对「抽象概念 / 流程 / 对比关系 / 结构图」等小白难懂处，在对应 ### 段落后插入一行配图占位（最多 3 处）：
   ![图示：简短中文说明](ILLUSTRATE: 用于文生图的详细画面描述，教学示意图风格，白底，简洁标注，中文)
6. 只输出讲义 Markdown 正文，不要客套前言，不要解释你在做什么。
"""


def _parse_paths(file_path: str = "", file_paths: Union[List[str], str, None] = None) -> List[str]:
    paths: List[str] = []
    if isinstance(file_paths, str):
        text = file_paths.replace("，", ",").replace(";", ",").replace("|", ",").replace("\n", ",")
        paths.extend(x.strip() for x in text.split(",") if x.strip())
    elif isinstance(file_paths, (list, tuple)):
        paths.extend(str(x).strip() for x in file_paths if str(x).strip())
    if (file_path or "").strip():
        paths.append(file_path.strip())
    # 去重保序
    seen = set()
    out: List[str] = []
    for p in paths:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out


def _read_one_file(path: Path, *, max_chars: int = _MAX_PER_FILE) -> str:
    suf = path.suffix.lower()
    if suf == ".docx":
        from services.codec_fix import open_docx

        doc = open_docx(path)
        parts = [x.text for x in doc.paragraphs if (x.text or "").strip()]
        try:
            for tbl in doc.tables:
                for row in tbl.rows:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells if c.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
        except Exception:
            pass
        return "\n".join(parts).strip()[:max_chars]
    if suf == ".pdf" or path.read_bytes()[:4] == b"%PDF":
        from tools.research import _read_pdf_text

        return _read_pdf_text(path, max_chars=max_chars)
    if suf in (".pptx", ".ppt"):
        try:
            from pptx import Presentation

            slides = []
            prs = Presentation(str(path))
            for i, slide in enumerate(prs.slides, 1):
                bits = []
                for shape in slide.shapes:
                    if hasattr(shape, "text") and (shape.text or "").strip():
                        bits.append(shape.text.strip())
                if bits:
                    slides.append(f"[幻灯片{i}]\n" + "\n".join(bits))
            return "\n\n".join(slides).strip()[:max_chars]
        except Exception as e:
            return f"（无法解析 PPT：{e}）"
    if suf in _TEXT_EXT or suf == "":
        from services.codec_fix import read_text_fallback

        return read_text_fallback(path, max_chars=max_chars).strip()[:max_chars]
    # 其它扩展名尝试当文本
    try:
        from services.codec_fix import read_text_fallback

        return read_text_fallback(path, max_chars=max_chars).strip()[:max_chars]
    except Exception:
        return f"（跳过不支持的文件类型：{path.name}）"


def _read_zip_study(path: Path, *, max_chars: int = _MAX_SOURCE_CHARS) -> str:
    from services.codec_fix import open_zip

    chunks: List[str] = []
    total = 0
    with open_zip(path, "r") as zf:
        names = [n for n in zf.namelist() if not n.endswith("/")]
        names = sorted(names, key=lambda n: (0 if any(n.lower().endswith(e) for e in _DOC_EXT | _TEXT_EXT) else 1, n))
        for name in names:
            if total >= max_chars:
                break
            low = name.replace("\\", "/").lower()
            if any(s in low for s in ("__macosx/", ".ds_store", "thumbs.db")):
                continue
            suf = Path(name).suffix.lower()
            if suf not in _DOC_EXT | _TEXT_EXT and suf not in (".doc",):
                continue
            try:
                raw = zf.read(name)
            except Exception:
                continue
            # 写入临时再读（docx/pdf 需真实文件）
            import tempfile

            with tempfile.NamedTemporaryFile(suffix=suf or ".txt", delete=False) as tmp:
                tmp.write(raw)
                tmp_path = Path(tmp.name)
            try:
                text = _read_one_file(tmp_path, max_chars=min(_MAX_PER_FILE, max_chars - total))
            finally:
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass
            if text and not text.startswith("（跳过"):
                block = f"===== 文件: {Path(name).name} =====\n{text}"
                chunks.append(block)
                total += len(block)
    return "\n\n".join(chunks).strip()[:max_chars]


def _collect_source_text(paths: List[str]) -> Tuple[str, List[str]]:
    used: List[str] = []
    parts: List[str] = []
    budget = _MAX_SOURCE_CHARS
    for item in paths:
        if budget <= 0:
            break
        p = resolve_local_path(item)
        used.append(p.name)
        if p.suffix.lower() == ".zip":
            text = _read_zip_study(p, max_chars=budget)
        else:
            text = _read_one_file(p, max_chars=min(_MAX_PER_FILE, budget))
        if text:
            parts.append(f"===== 文件: {p.name} =====\n{text}")
            budget -= len(parts[-1])
    blob = "\n\n".join(parts).strip()
    if not blob:
        raise ValueError("未能从上传文件中提取到可读文字，请上传 PDF/Word/TXT/MD 或含这些文件的 ZIP。")
    return blob[:_MAX_SOURCE_CHARS], used


def _extract_title(md: str) -> str:
    for line in (md or "").splitlines():
        m = re.match(r"^#\s+(.+)$", line.strip())
        if m:
            return m.group(1).strip()[:80]
    return "学习讲义"


def _slug_id(text: str, idx: int) -> str:
    raw = re.sub(r"[^\w\u4e00-\u9fff\-]+", "-", (text or "").strip())[:48].strip("-")
    return f"sec-{idx}-{raw or 'h'}"


def _md_inline_to_html(text: str) -> str:
    s = html.escape(text or "")
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2" target="_blank" rel="noopener">\1</a>', s)
    return s


_IMG_LINE_RE = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)\s*$")


def _img_html(alt: str, src: str) -> str:
    src = (src or "").strip()
    alt_e = html.escape(alt or "示意图")
    # 同目录相对路径或绝对/URL
    if re.match(r"https?://", src, re.I) or src.startswith("data:"):
        href = html.escape(src)
    else:
        href = html.escape(Path(src).name if ("/" in src or "\\" in src) else src)
    return (
        f'<figure class="study-fig"><img src="{href}" alt="{alt_e}" loading="lazy"/>'
        f"<figcaption>{alt_e}</figcaption></figure>"
    )


def _md_to_body_and_toc(md: str) -> Tuple[str, str]:
    """简易 Markdown → HTML 正文 + TOC（支持标题/段落/列表/表格/代码块）。"""
    lines = (md or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    body: List[str] = []
    toc: List[str] = []
    i = 0
    heading_i = 0
    in_code = False
    code_buf: List[str] = []
    list_open: Optional[str] = None

    def close_list():
        nonlocal list_open
        if list_open:
            body.append(f"</{list_open}>")
            list_open = None

    while i < len(lines):
        line = lines[i]
        st = line.strip()

        if st.startswith("```"):
            close_list()
            if not in_code:
                in_code = True
                code_buf = []
            else:
                body.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")
                in_code = False
                code_buf = []
            i += 1
            continue
        if in_code:
            code_buf.append(line)
            i += 1
            continue

        im = _IMG_LINE_RE.match(st)
        if im:
            close_list()
            body.append(_img_html(im.group(1), im.group(2)))
            i += 1
            continue

        hm = re.match(r"^(#{1,3})\s+(.+)$", st)
        if hm:
            close_list()
            level = len(hm.group(1))
            title = hm.group(2).strip()
            heading_i += 1
            hid = _slug_id(title, heading_i)
            body.append(f'<h{level} id="{hid}">{_md_inline_to_html(title)}</h{level}>')
            pad = (level - 1) * 12
            toc.append(
                f'<a class="toc-l{level}" href="#{hid}" style="padding-left:{pad}px">{html.escape(title)}</a>'
            )
            i += 1
            continue

        if st.startswith("|") and st.count("|") >= 2:
            close_list()
            rows: List[List[str]] = []
            while i < len(lines) and lines[i].strip().startswith("|") and lines[i].count("|") >= 2:
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(re.fullmatch(r":?-{3,}:?", c or "") for c in cells):
                    rows.append(cells)
                i += 1
            if rows:
                body.append('<table class="study-table">')
                for ridx, row in enumerate(rows):
                    tag = "th" if ridx == 0 else "td"
                    body.append(
                        "<tr>"
                        + "".join(f"<{tag}>{_md_inline_to_html(c)}</{tag}>" for c in row)
                        + "</tr>"
                    )
                body.append("</table>")
            continue

        lm = re.match(r"^(\s*)([-*+]|\d+[.)])\s+(.+)$", line)
        if lm:
            ordered = bool(re.match(r"\d", lm.group(2)))
            tag = "ol" if ordered else "ul"
            if list_open != tag:
                close_list()
                body.append(f"<{tag}>")
                list_open = tag
            body.append(f"<li>{_md_inline_to_html(lm.group(3))}</li>")
            i += 1
            continue

        close_list()
        if not st:
            i += 1
            continue
        body.append(f"<p>{_md_inline_to_html(st)}</p>")
        i += 1

    close_list()
    if in_code and code_buf:
        body.append("<pre><code>" + html.escape("\n".join(code_buf)) + "</code></pre>")

    toc_html = "\n".join(toc) if toc else '<span class="toc-empty">（无目录）</span>'
    return "\n".join(body), toc_html


def markdown_to_study_html(md_text: str, *, title: str = "") -> str:
    """
    学习讲义 HTML：左侧目录 / 右侧正文，宽度约 1:10。
    """
    title = (title or _extract_title(md_text) or "学习讲义").strip()
    body, toc = _md_to_body_and_toc(md_text)
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>{html.escape(title)}</title>
<style>
:root {{
  --nav-ratio: 9.09%;
  --ink: #1a2332;
  --muted: #5a6577;
  --line: #e2e8f0;
  --bg: #f7f9fc;
  --panel: #ffffff;
  --accent: #0f6b5c;
  --accent-soft: #e6f4f1;
}}
* {{ box-sizing: border-box; }}
html {{ scroll-behavior: smooth; }}
body {{
  margin: 0;
  font-family: "Source Han Sans SC", "Noto Sans SC", "PingFang SC", "Microsoft YaHei", sans-serif;
  color: var(--ink);
  background: linear-gradient(160deg, #eef3f8 0%, #f7f9fc 40%, #e8f0ec 100%);
  min-height: 100vh;
}}
.layout {{
  display: grid;
  grid-template-columns: var(--nav-ratio) 1fr;
  min-height: 100vh;
}}
#toc {{
  position: sticky;
  top: 0;
  height: 100vh;
  overflow-y: auto;
  background: rgba(255,255,255,.92);
  border-right: 1px solid var(--line);
  padding: 1.1rem 0.55rem 2rem;
  backdrop-filter: blur(6px);
}}
#toc .toc-title {{
  font-size: 0.72rem;
  letter-spacing: .08em;
  text-transform: uppercase;
  color: var(--muted);
  margin: 0 0 .75rem .35rem;
  font-weight: 600;
}}
#toc a {{
  display: block;
  color: var(--muted);
  text-decoration: none;
  font-size: 0.78rem;
  line-height: 1.35;
  padding: .28rem .4rem;
  border-radius: 6px;
  margin-bottom: 2px;
  word-break: break-word;
}}
#toc a:hover, #toc a.active {{
  background: var(--accent-soft);
  color: var(--accent);
}}
#toc .toc-l1 {{ font-weight: 600; color: var(--ink); }}
#content {{
  padding: 2rem clamp(1.2rem, 3.5vw, 3.2rem) 4rem;
  max-width: 920px;
}}
#content h1 {{
  font-size: 1.85rem;
  margin: 0 0 1.2rem;
  line-height: 1.35;
  border-bottom: 2px solid var(--accent);
  padding-bottom: .55rem;
}}
#content h2 {{
  font-size: 1.35rem;
  margin: 2rem 0 .8rem;
  color: var(--accent);
}}
#content h3 {{
  font-size: 1.1rem;
  margin: 1.4rem 0 .55rem;
}}
#content p {{
  line-height: 1.75;
  margin: .55rem 0;
  font-size: 0.98rem;
}}
#content ul, #content ol {{
  line-height: 1.7;
  padding-left: 1.35rem;
}}
#content li {{ margin: .28rem 0; }}
#content code {{
  background: #eef2f7;
  padding: .1rem .35rem;
  border-radius: 4px;
  font-size: .9em;
}}
#content pre {{
  background: #1e293b;
  color: #e2e8f0;
  padding: 1rem 1.1rem;
  border-radius: 10px;
  overflow-x: auto;
  font-size: .86rem;
}}
#content pre code {{ background: transparent; color: inherit; padding: 0; }}
.study-table {{
  width: 100%;
  border-collapse: collapse;
  margin: 1rem 0;
  font-size: .92rem;
  background: var(--panel);
}}
.study-table th, .study-table td {{
  border: 1px solid var(--line);
  padding: .55rem .7rem;
  text-align: left;
  vertical-align: top;
}}
.study-table th {{
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 600;
}}
.study-fig {{
  margin: 1.2rem 0;
  text-align: center;
}}
.study-fig img {{
  max-width: min(100%, 640px);
  height: auto;
  border-radius: 10px;
  border: 1px solid var(--line);
  background: #fff;
}}
.study-fig figcaption {{
  margin-top: .45rem;
  font-size: .85rem;
  color: var(--muted);
}}
.badge {{
  display: inline-block;
  font-size: .75rem;
  color: var(--accent);
  background: var(--accent-soft);
  padding: .2rem .55rem;
  border-radius: 999px;
  margin-bottom: 1rem;
}}
@media (max-width: 860px) {{
  .layout {{ grid-template-columns: 1fr; }}
  #toc {{
    position: relative;
    height: auto;
    max-height: 38vh;
    border-right: none;
    border-bottom: 1px solid var(--line);
  }}
}}
</style>
</head>
<body>
<div class="layout">
  <nav id="toc" aria-label="目录">
    <div class="toc-title">目录</div>
    {toc}
  </nav>
  <main id="content">
    <div class="badge">学习讲义 · 左目录右正文</div>
    {body}
  </main>
</div>
<script>
(function(){{
  const links = Array.from(document.querySelectorAll('#toc a[href^="#"]'));
  const map = links.map(a => {{
    const el = document.querySelector(a.getAttribute('href'));
    return el ? {{a, el}} : null;
  }}).filter(Boolean);
  function sync() {{
    let cur = map[0];
    const y = window.scrollY + 80;
    for (const item of map) {{
      if (item.el.offsetTop <= y) cur = item;
    }}
    links.forEach(a => a.classList.remove('active'));
    if (cur) cur.a.classList.add('active');
  }}
  window.addEventListener('scroll', sync, {{passive:true}});
  sync();
}})();
</script>
</body>
</html>
"""


def _want_formats(output_format: str, requirement: str) -> Tuple[bool, bool]:
    blob = f"{output_format} {requirement}".lower()
    want_html = bool(re.search(r"html|网页", blob, flags=re.I))
    want_word = bool(re.search(r"word|docx|\.doc", blob, flags=re.I))
    if not want_html and not want_word:
        return True, True  # 默认两份
    if want_html and not want_word:
        return False, True
    if want_word and not want_html:
        return True, False
    return True, True


_ILLUSTRATE_RE = re.compile(
    r"!\[([^\]]*)\]\(\s*ILLUSTRATE:\s*([^)]+?)\s*\)",
    flags=re.I,
)


def _materialize_illustrations(md: str, *, stem: str) -> Tuple[str, List[str]]:
    """
    将 ![说明](ILLUSTRATE: prompt) 替换为本地图片 Markdown。
    受 ORGANIZE_ILLUSTRATE_MAX 限制；无 Key 或失败时去掉占位，不阻断讲义导出。
    """
    max_n = max(0, int(ORGANIZE_ILLUSTRATE_MAX or 0))
    matches = list(_ILLUSTRATE_RE.finditer(md or ""))
    if not matches or max_n <= 0:
        return _ILLUSTRATE_RE.sub("", md or ""), []

    if not (IMAGE_GEN_API_KEY or "").strip():
        return _ILLUSTRATE_RE.sub("", md or ""), []

    from tools.image_generate import generate_image

    kept = matches[:max_n]
    out = md or ""
    image_names: List[str] = []
    # 从后往前替换，避免偏移错乱
    for rev_i, m in enumerate(reversed(kept)):
        idx = len(kept) - 1 - rev_i
        alt = (m.group(1) or "教学示意图").strip() or "教学示意图"
        prompt = (m.group(2) or "").strip()
        if not prompt:
            out = out[: m.start()] + out[m.end() :]
            continue
        try:
            result = generate_image(
                prompt=prompt,
                output_name=f"{safe_stem(stem)}_fig{idx + 1}",
                n=1,
            )
            fname = (result.get("filename") or "").strip()
            if not fname:
                out = out[: m.start()] + out[m.end() :]
                continue
            image_names.insert(0, fname)
            repl = f"![{alt}]({fname})"
            out = out[: m.start()] + repl + out[m.end() :]
        except Exception:
            out = out[: m.start()] + out[m.end() :]

    out = _ILLUSTRATE_RE.sub("", out)
    return out, image_names


def organize_knowledge(
    file_path: str = "",
    file_paths: Union[List[str], str, None] = None,
    requirement: str = "",
    output_format: str = "",
    output_name: str = "",
    title: str = "",
) -> dict:
    """
    根据用户上传的试卷/学习资料整理成小白可读讲义，导出 Word 与/或 左目录 HTML。
    output_format: both | word | html | docx；空则读 COSIGHT_KO_OUTPUT / 默认 both
    """
    paths = _parse_paths(file_path, file_paths)
    if not paths:
        # 尝试自动从 uploads 取最近若干学习文件
        from config import UPLOAD_DIR

        cands = []
        try:
            for p in sorted(UPLOAD_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if p.is_file() and p.suffix.lower() in _DOC_EXT | _TEXT_EXT | {".zip"}:
                    cands.append(str(p))
                if len(cands) >= 8:
                    break
        except Exception:
            pass
        paths = cands
    if not paths:
        raise ValueError("请先上传历年试卷或学习资料（PDF / Word / TXT / MD / ZIP）")

    source, used_names = _collect_source_text(paths)

    req = (requirement or "").strip() or (os.getenv("COSIGHT_TASK_QUESTION") or "").strip()
    if not req:
        req = "整理成小白也能看懂的系统学习讲义（含知识地图、考点精讲、例题、速记与冲刺计划），学完应能应试"

    fmt = (output_format or "").strip() or (os.getenv("COSIGHT_KO_OUTPUT") or "both").strip()

    # 优先用 ACT 模型配置；与聊天共用 Kimi 时仍走同一端点
    act_key = (os.getenv("ACT_API_KEY") or "").strip()
    act_base = (os.getenv("ACT_API_BASE_URL") or "").strip().rstrip("/")
    act_model = (os.getenv("ACT_MODEL_NAME") or "").strip()
    if act_key and act_base and act_model:
        key, base, model = act_key, act_base, act_model
        use_act = True
    else:
        key = (DASHSCOPE_API_KEY or "").strip()
        base, model = (LLM_BASE_URL or "").rstrip("/"), (LLM_MODEL or "").strip()
        use_act = False
    if not key or not base or not model:
        raise RuntimeError("需要配置 ACT_API_* 或 DASHSCOPE_API_KEY / LLM 模型")

    model_l = (model or "").lower()
    is_kimi = any(x in model_l for x in ("kimi", "k2.", "k2-", "moonshot", "reasoner", "thinking"))
    # Kimi 生成长讲义较慢：默认给足读超时，可用 ORGANIZE_KNOWLEDGE_TIMEOUT 覆盖
    default_to = 600 if is_kimi else (300 if use_act else 360)
    read_timeout = float(os.getenv("ORGANIZE_KNOWLEDGE_TIMEOUT") or default_to)
    http_client = httpx.Client(
        timeout=httpx.Timeout(connect=30.0, read=read_timeout, write=60.0, pool=10.0),
        verify=False,
        trust_env=False,
    )
    client = OpenAI(api_key=key, base_url=base, http_client=http_client, timeout=read_timeout)
    user_msg = (
        f"整理要求：{req}\n"
        f"来源文件：{', '.join(used_names)}\n"
        f"交付：生成完整讲义 Markdown；系统会再排成 HTML（左目录:右正文≈1:10）"
        f"{' 与 Word' if fmt in ('both', 'word', 'docx') else ''}。\n\n"
        f"—— 材料正文 ——\n{source}"
    )
    messages = [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": user_msg},
    ]
    api_kwargs: Dict[str, Any] = {
        "model": model,
        "messages": messages,
    }
    # Kimi / 思考类模型常要求 temperature=1；其它可用较低温度
    if is_kimi:
        api_kwargs["temperature"] = 1
    elif use_act:
        try:
            api_kwargs["temperature"] = float(os.getenv("ACT_TEMPERATURE") or "0.2")
        except Exception:
            api_kwargs["temperature"] = 0.2
    else:
        api_kwargs["temperature"] = min(float(LLM_TEMPERATURE), 0.4)

    try:
        resp = client.chat.completions.create(**api_kwargs)
    except Exception as e:
        err = str(e).lower()
        if "temperature" in err:
            api_kwargs.pop("temperature", None)
            resp = client.chat.completions.create(**api_kwargs)
        else:
            raise
    finally:
        try:
            http_client.close()
        except Exception:
            pass
    md = (resp.choices[0].message.content or "").strip()
    md = re.sub(r"^```(?:markdown|md)?\s*\n", "", md)
    md = re.sub(r"\n```\s*$", "", md).strip()
    if not md:
        raise RuntimeError("模型未生成有效讲义，请重试")

    doc_title = (title or "").strip() or _extract_title(md)
    stem = (output_name or "").strip()
    if stem:
        stem = Path(stem).stem
    else:
        stem = safe_stem(doc_title, "学习讲义")

    # 配图：ILLUSTRATE 占位 → qwen-image-3.0 本地文件
    md, fig_names = _materialize_illustrations(md, stem=stem)

    want_word, want_html = _want_formats(fmt, req)
    downloads: List[dict] = []
    out_msgs: List[str] = []

    if want_word:
        raw = markdown_to_docx_bytes(md, title=doc_title)
        docx_path = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(stem)}.docx")
        docx_path.write_bytes(raw)
        info = public_result(docx_path)
        downloads.append(info)
        out_msgs.append(f"Word：`workspace/downloads/{docx_path.name}`")

    if want_html:
        html_text = markdown_to_study_html(md, title=doc_title)
        html_path = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(stem)}.html")
        html_path.write_bytes(html_text.encode("utf-8"))
        info = public_result(html_path)
        downloads.append(info)
        out_msgs.append(f"HTML（左目录:右正文≈1:10）：`workspace/downloads/{html_path.name}`")

    # 同时落一份 md 便于二次加工（不默认当主交付）
    md_path = ensure_unique(DOWNLOAD_DIR / f"{safe_stem(stem)}.md")
    md_path.write_text(md + "\n", encoding="utf-8")

    primary = downloads[0] if downloads else public_result(md_path)
    # message 只给 Actor 内部识别成功与下载路径；不写「文件处理过程」进用户对话
    path_bits = out_msgs if out_msgs else [f"Markdown：`workspace/downloads/{md_path.name}`"]
    if fig_names:
        path_bits.append(f"配图×{len(fig_names)}")
    user_message = "已整理完成。" + " ".join(path_bits)

    result = {
        "ok": True,
        "title": doc_title,
        "source_files": used_names,
        "chars": len(md),
        "downloads": downloads,
        "illustrations": fig_names,
        "filename": primary.get("filename"),
        "download_path": primary.get("download_path"),
        "size": primary.get("size"),
        "md_path": str(md_path),
        "message": user_message,
        "text": md[:1500] + ("…" if len(md) > 1500 else ""),
        "model_used": model,
        "next_action": "mark_step_completed",
    }
    return result
