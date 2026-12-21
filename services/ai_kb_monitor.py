# -*- coding: utf-8 -*-
"""
AI 专业知识动态监测入库（信源可扩展，不限数量）。
仅拉取公开 RSS / API / 已有爬虫，写入 workspace/zsk，不调用部署模型嵌入或摘要 API。
摘要优先用信源自带 description；无则截取标题与链接字段。GitHub 源只入库 README.md。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (compatible; AgentForge-AI-KB-Monitor/1.0; +local; research)"
)

# README 中参与者/贡献者区块标题（去掉后改为附仓库地址）
_CONTRIB_HEADING_RE = re.compile(
    r"(?im)^#{1,6}\s*(?:Contributors?|贡献者|参与者|"
    r"Acknowledgements?|Acknowledgments?|Credits?|感谢)\s*$"
)
_CONTRIB_ROCKS_RE = re.compile(
    r"(?is)<a[^>]+graphs/contributors[^>]*>.*?</a>"
    r"|<img[^>]+contrib\.rocks[^>]*/?\s*>"
    r"|\[[^\]]*\]\([^)]*graphs/contributors[^)]*\)"
    r"|!\[[^\]]*\]\([^)]*contrib\.rocks[^)]*\)"
)
_REPO_URL_SECTION_RE = re.compile(r"(?im)^#{1,6}\s*仓库地址\s*$")
_NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "dc": "http://purl.org/dc/elements/1.1/",
}


def _zsk_root() -> Path:
    try:
        from config import KB_DOCS_DIR

        return Path(KB_DOCS_DIR)
    except Exception:
        return Path(__file__).resolve().parent.parent / "workspace" / "zsk"


def _ensure_dirs(root: Path) -> Dict[str, Path]:
    paths = {
        "raw_papers": root / "raw" / "papers",
        "raw_articles": root / "raw" / "articles",
        "raw_github": root / "raw" / "github",
        "raw_blogs": root / "raw" / "blogs",
        "wiki": root / "wiki",
        "wiki_models": root / "wiki" / "01_models",
        "wiki_frameworks": root / "wiki" / "02_frameworks",
        "wiki_papers": root / "wiki" / "03_papers",
        "wiki_industry": root / "wiki" / "04_industry",
        "logs": root / "wiki" / "logs",
        "outputs": root / "outputs",
        "state": root / ".monitor_state",
    }
    for p in paths.values():
        p.mkdir(parents=True, exist_ok=True)
    return paths


def _slug(text: str, limit: int = 80) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff\-]+", "_", (text or "").strip(), flags=re.U)
    s = re.sub(r"_+", "_", s).strip("_")
    return (s or "item")[:limit]


def _http_get(url: str, *, timeout: float = 25.0, accept: str = "*/*") -> bytes:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": accept,
    }
    if "api.github.com" in (url or ""):
        tok = (
            (os.environ.get("GITHUB_TOKEN") or "").strip()
            or (os.environ.get("GH_TOKEN") or "").strip()
        )
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
    req = Request(url, headers=headers)
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def sanitize_github_readme(text: str, repo_url: str = "") -> str:
    """去掉 Contributors / 贡献者等参与者信息，文末附仓库地址。"""
    md = (text or "").replace("\r\n", "\n").strip()
    if not md:
        return md
    md = _CONTRIB_ROCKS_RE.sub("", md)

    lines = md.split("\n")
    out: List[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if _CONTRIB_HEADING_RE.match(line.strip()):
            m = re.match(r"^(#{1,6})\s", line.strip())
            level = len(m.group(1)) if m else 2
            i += 1
            while i < len(lines):
                nxt = lines[i].strip()
                hm = re.match(r"^(#{1,6})\s+\S", nxt)
                if hm and len(hm.group(1)) <= level:
                    break
                # 孤立的贡献者图（无标题时也可能夹在段落后）
                i += 1
            continue
        out.append(line)
        i += 1

    md = "\n".join(out)
    md = re.sub(r"\n{3,}", "\n\n", md).strip()

    url = (repo_url or "").strip()
    if url:
        if _REPO_URL_SECTION_RE.search(md):
            # 已有仓库地址节：确保链接存在
            if url not in md:
                md = md.rstrip() + f"\n\n{url}\n"
        else:
            md = md.rstrip() + f"\n\n## 仓库地址\n\n{url}\n"
    return md


def _abs_github_images(md: str, repo_url: str) -> str:
    """把 README 里的相对路径图片改写到 raw.githubusercontent，避免页面破图。"""
    text = md or ""
    url = (repo_url or "").strip()
    if not url:
        return text
    m = re.search(r"github\.com/([\w.-]+)/([\w.-]+)", url)
    if not m:
        return text
    owner, repo = m.group(1), m.group(2)
    if repo.endswith(".git"):
        repo = repo[:-4]
    base = f"https://raw.githubusercontent.com/{owner}/{repo}/HEAD/"

    def _fix_src(match: "re.Match[str]") -> str:
        src = (match.group(2) or "").strip()
        if not src or re.match(r"^(?:https?:)?//|^data:|^#", src, flags=re.I):
            return match.group(0)
        return match.group(1) + base + src.lstrip("./") + '"'

    # <img src="相对路径">
    text = re.sub(r'(<img[^>]{0,400}?src=")([^"]+)"', _fix_src, text, flags=re.I)
    # ![alt](相对路径)
    text = re.sub(
        r'(!\[[^\]]*\]\()([^)\s]+)((?:\s+"[^"]*")?\))',
        lambda mo: (
            mo.group(0)
            if re.match(r"^(?:https?:)?//|^data:", mo.group(2) or "", flags=re.I)
            else mo.group(1) + base + (mo.group(2) or "").lstrip("./") + mo.group(3)
        ),
        text,
    )
    return text


def _inject_orig_link(text: str, url: str) -> str:
    """在元信息区插入「原文链接」行（已有则跳过）。"""
    u = (url or "").strip()
    if not u or not u.startswith("http"):
        return text
    if "**原文链接**" in text or "原文链接**：[" in text:
        return text
    line = f"**原文链接**：[{u}]({u})\n"
    # 插在「发布信息」之后；找不到则插在第一个 ## 之前
    if re.search(r"(?m)^\*\*发布信息\*\*", text):
        return re.sub(
            r"(?m)^(\*\*发布信息\*\*[^\n]*\n)",
            r"\1" + line,
            text,
            count=1,
        )
    if re.search(r"(?m)^##\s", text):
        return re.sub(r"(?m)^(##\s)", line + r"\n\1", text, count=1)
    return text.rstrip() + "\n\n" + line


def repair_paper_kb_docs(root: Optional[Path] = None) -> Dict[str, Any]:
    """回扫已入库论文：

    1. 半截「核心摘要」按句末收尾，并重建关键要点；
    2. 补全醒目的「原文链接」（取自 frontmatter url）。
    """
    root = root or _zsk_root()
    report: Dict[str, Any] = {
        "ok": True,
        "scanned": 0,
        "fixed_summary": 0,
        "fixed_orig_link": 0,
    }
    bases = (
        root / "wiki" / "03_papers",
        root / "raw" / "papers",
        root / "wiki" / "01_models",
        root / "raw" / "blogs",
    )
    for base in bases:
        if not base.is_dir():
            continue
        for p in base.rglob("*.md"):
            report["scanned"] += 1
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            path_s = str(p).replace("\\", "/")
            is_paperish = (
                "kind: papers" in text
                or "03_papers" in path_s
                or "source_id: openalex" in text
                or "arxiv" in text.lower()
                or "kind: blogs" in text
                or "01_models" in path_s
            )
            if not is_paperish:
                continue
            new_text = text
            url_m = re.search(r"(?m)^url:\s*(\S+)", text)
            url = (url_m.group(1).strip() if url_m else "")
            linked = _inject_orig_link(new_text, url)
            if linked != new_text:
                new_text = linked
                report["fixed_orig_link"] += 1

            m = re.search(
                r"(?ms)^## 核心摘要\s*\n(.*?)(?=\n##\s)",
                new_text,
            )
            if m:
                old_sum = (m.group(1) or "").strip()
                if old_sum:
                    new_sum = normalize_paper_summary(old_sum)
                    if new_sum != old_sum:
                        title_m = re.search(r"(?m)^title:\s*(.+)$", text)
                        title = (title_m.group(1).strip().strip('"') if title_m else "") or ""
                        key_points = _heuristic_key_points(title, new_sum, kind="papers")
                        rebuilt = re.sub(
                            r"(?ms)^## 核心摘要\s*$.*?(?=^## 关键要点\s*$)",
                            "## 核心摘要\n" + new_sum + "\n\n",
                            new_text,
                            count=1,
                        )
                        rebuilt = re.sub(
                            r"(?ms)^## 关键要点\s*$.*?(?=^## (?:标签|README))",
                            "## 关键要点\n" + key_points + "\n",
                            rebuilt,
                            count=1,
                        )
                        if rebuilt != new_text:
                            new_text = rebuilt
                            report["fixed_summary"] += 1
            if new_text != text:
                p.write_text(new_text, encoding="utf-8")
    try:
        _refresh_index(root)
    except Exception:
        pass
    return report


def repair_github_kb_docs(root: Optional[Path] = None) -> Dict[str, Any]:
    """回扫已入库 GitHub README，修复两类历史问题：

    1. 摘要/关键要点里残留被清洗掉 `>` 的残缺 HTML（生成摘要时未先剥 HTML）；
    2. 相对路径图片导致页面破图。
    """
    root = root or _zsk_root()
    report: Dict[str, Any] = {"ok": True, "scanned": 0, "fixed_summary": 0, "fixed_images": 0}
    for base in (root / "wiki" / "02_frameworks", root / "raw" / "github"):
        if not base.is_dir():
            continue
        for p in base.rglob("*.md"):
            report["scanned"] += 1
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if "source_id: github_ai_md" not in text:
                continue
            new_text = text
            # 1) 相对图片 → raw URL
            url_m = re.search(r"(?m)^url:\s*(\S+)", text)
            if url_m:
                fixed = _abs_github_images(new_text, url_m.group(1).strip())
                if fixed != new_text:
                    new_text = fixed
                    report["fixed_images"] += 1
            # 2) 用完整 README 正文重建摘要与关键要点（跳过语言条/警告头，句末收尾）
            marker = "## README 说明"
            if marker in new_text:
                pre, _, rest = new_text.partition(marker)
                body = rest.split("\n", 1)[1] if "\n" in rest else ""
                tag_split = re.split(r"(?m)^## 标签\s*$", body, maxsplit=1)
                readme_body = tag_split[0]
                title_m = re.search(r"(?m)^title:\s*(.+)$", text)
                title = (title_m.group(1).strip().strip('"') if title_m else "") or ""
                summary = extract_readme_summary(readme_body)
                if summary:
                    key_points = _heuristic_key_points(title, summary, kind="github")
                    rebuilt = re.sub(
                        r"(?ms)^## 核心摘要\s*$.*?(?=^## 关键要点\s*$)",
                        "## 核心摘要\n" + summary + "\n\n",
                        new_text,
                        count=1,
                    )
                    rebuilt = re.sub(
                        r"(?ms)^## 关键要点\s*$.*?(?=^## README 说明)",
                        "## 关键要点\n" + key_points + "\n\n",
                        rebuilt,
                        count=1,
                    )
                    if rebuilt != new_text:
                        new_text = rebuilt
                        report["fixed_summary"] += 1
            if new_text != text:
                p.write_text(new_text, encoding="utf-8")
    try:
        _refresh_index(root)
    except Exception:
        pass
    return report


def backfill_sanitize_github_docs(root: Optional[Path] = None) -> Dict[str, Any]:
    """回扫已入库 GitHub README：去参与者信息、补仓库地址。"""
    root = root or _zsk_root()
    paths = [
        root / "wiki" / "02_frameworks",
        root / "raw" / "github",
    ]
    report: Dict[str, Any] = {"ok": True, "scanned": 0, "updated": 0, "files": []}
    for base in paths:
        if not base.is_dir():
            continue
        for p in base.rglob("*.md"):
            report["scanned"] += 1
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue

            url = ""
            m = re.search(r"(?m)^url:\s*(\S+)", text)
            if m:
                url = m.group(1).strip()
            if not url:
                m2 = re.search(r"https://github\.com/[\w.-]+/[\w.-]+", text)
                url = (m2.group(0) if m2 else "").rstrip("/")

            needs = (
                bool(_CONTRIB_HEADING_RE.search(text))
                or "contrib.rocks" in text
                or "graphs/contributors" in text
                or (url and "## 仓库地址" not in text)
            )
            if not needs:
                continue

            marker = "## README 说明"
            if marker in text:
                pre, _, rest = text.partition(marker)
                lines = rest.split("\n", 1)
                title_line = lines[0]
                body_after = lines[1] if len(lines) > 1 else ""
                tag_split = re.split(r"(?m)^## 标签\s*$", body_after, maxsplit=1)
                readme_body = tag_split[0]
                tail = ("\n## 标签\n" + tag_split[1]) if len(tag_split) > 1 else ""
                cleaned = sanitize_github_readme(readme_body, url)
                new_text = (
                    pre + marker + "\n" + title_line + "\n\n" + cleaned.rstrip() + "\n" + tail
                )
            elif text.startswith("---"):
                parts = text.split("---", 2)
                if len(parts) >= 3:
                    new_text = (
                        "---" + parts[1] + "---\n" + sanitize_github_readme(parts[2], url)
                    )
                else:
                    new_text = sanitize_github_readme(text, url)
            else:
                new_text = sanitize_github_readme(text, url)

            if new_text != text:
                p.write_text(new_text, encoding="utf-8")
                report["updated"] += 1
                try:
                    report["files"].append(str(p.relative_to(root)))
                except ValueError:
                    report["files"].append(str(p))
    return report


def _strip_html(html: str) -> str:
    t = re.sub(r"(?is)<script.*?>.*?</script>", " ", html or "")
    t = re.sub(r"(?is)<style.*?>.*?</style>", " ", t)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = re.sub(r"\s+", " ", t).strip()
    return t


# README 头部噪声：语言切换、警告框、安装按钮、赞助/社群条等，不能当「核心摘要」
_README_NOISE_LINE_RE = re.compile(
    r"(?i)^(?:"
    r"language\s*:"
    r"|\[!?(?:NOTE|WARNING|IMPORTANT|TIP|CAUTION)\]"
    r"|official sources only"
    r"|install (?:ecc|only|free|via|from)"
    r"|third-party re-uploads"
    r"|sponsor\b|fund the open-source"
    r"|community discord|join (?:our )?discord"
    r"|npm packages?\b|guided setup"
    r"|private repos? from \$"
    r"|⭐|badge|shields\.io"
    r"|table of contents|目录"
    r")\b"
)
_README_SUMMARY_MAX = 2200  # 远高于旧 800，句末收尾后仍完整可读
_PAPER_SUMMARY_MAX = 6000  # 论文摘要：高于旧硬截 4000，仍按句末收尾
_SENT_END_CHARS = "。！？.!?;；…"


def normalize_paper_summary(text: str, *, limit: int = _PAPER_SUMMARY_MAX) -> str:
    """论文/开放摘要入库：超长或半截时按句末收尾，避免「…with a complete set of」。"""
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if not s:
        return ""
    if len(s) <= limit and s[-1] in _SENT_END_CHARS:
        return s
    n = min(len(s), limit)
    # 已落在 limit 内但仍半截 → 强制比全文短一截，触发句末回退
    if s[-1] not in _SENT_END_CHARS:
        n = min(n, max(len(s) - 1, 80))
    return _trim_summary_at_sentence(s, n)


def _is_readme_noise_line(line: str) -> bool:
    t = (line or "").strip()
    if not t:
        return True
    if _README_NOISE_LINE_RE.match(t):
        return True
    # 语言切换条：English | 简体中文 | …
    if t.lower().startswith("language:") or (
        "|" in t and len(re.findall(r"[A-Za-z\u4e00-\u9fff]{2,}", t)) >= 4
        and len(t) < 220 and "http" not in t.lower()
    ):
        return True
    # 纯链接/按钮堆
    if re.fullmatch(r"[\W\d\s|·•\-–—]+", t):
        return True
    if t.count("http") >= 2 and len(t) < 280:
        return True
    return False


def _trim_summary_at_sentence(text: str, n: int) -> str:
    """超长时在句末收尾，避免「…Discord · Q&」这种半截摘要。"""
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if len(s) <= n:
        return s
    head = s[:n]
    cut = max(head.rfind(ch) for ch in "。！？.!?;；")
    if cut >= 80:
        return head[: cut + 1]
    cut2 = max(head.rfind("，"), head.rfind(","), head.rfind("、"))
    if cut2 >= 80:
        return head[: cut2 + 1]
    return head.rstrip(" ，、;；|·") + "…"


def _strip_html_keep_lines(html: str) -> str:
    """剥 HTML 但保留换行，便于按行识别语言条/警告头。"""
    t = re.sub(r"(?is)<script.*?>.*?</script>", "\n", html or "")
    t = re.sub(r"(?is)<style.*?>.*?</style>", "\n", t)
    t = re.sub(r"(?is)<br\s*/?>", "\n", t)
    t = re.sub(r"(?is)</p\s*>", "\n", t)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def extract_readme_summary(readme_md: str, *, limit: int = _README_SUMMARY_MAX) -> str:
    """从 README 抽出可读「核心摘要」：跳过语言条/警告/安装推销，取正文段落。"""
    md = (readme_md or "").replace("\r\n", "\n")
    if not md.strip():
        return ""
    # 去掉文末「仓库地址」节，避免污染
    md = re.sub(r"(?is)\n##\s*仓库地址\s*\n[\s\S]*$", "\n", md)
    # 去标题行、图片、链接保文字（保持换行）
    md = re.sub(r"^#+\s.*$", "", md, flags=re.M)
    md = re.sub(r"!\[[^\]]*\]\([^)]+\)", " ", md)
    md = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", md)
    md = _strip_html_keep_lines(md)
    md = re.sub(r"[*`>]", "", md)
    md = re.sub(r"(?m)^\s*\|.*\|\s*$", "", md)  # 表格行
    md = re.sub(r"\n{2,}", "\n", md).strip()

    paras: List[str] = []
    buf: List[str] = []
    for raw in md.split("\n"):
        line = raw.strip()
        if _is_readme_noise_line(line):
            if buf:
                paras.append(" ".join(buf))
                buf = []
            continue
        # 过短且无句号的行多半是按钮/标签
        if len(line) < 28 and not any(ch in line for ch in "。.!？?"):
            continue
        buf.append(line)
        joined = " ".join(buf)
        # 攒够一段像样正文就收
        if len(joined) >= 120 and any(ch in joined for ch in "。.!？?"):
            paras.append(joined)
            buf = []
            if sum(len(p) for p in paras) >= limit:
                break
    if buf:
        paras.append(" ".join(buf))

    text = " ".join(paras).strip()
    if not text:
        # 兜底：逐行去噪后再拼，避免把 Language: 整段塞回去
        kept = [ln.strip() for ln in md.split("\n") if ln.strip() and not _is_readme_noise_line(ln)]
        text = " ".join(kept).strip()
    return _trim_summary_at_sentence(text, limit)


def _xml_sanitize_bytes(data: bytes) -> bytes:
    """去掉 XML 1.0 非法控制字符，并容忍坏 UTF-8（WordPress 部分 RSS 会踩坑）。"""
    text = (data or b"").decode("utf-8", errors="replace")
    text = re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\uFFFE\uFFFF]", "", text)
    return text.encode("utf-8")


def _parse_rss_items_regex(text: str) -> List[Dict[str, str]]:
    """XML 损坏时的兜底：按 <item>/<entry> 正则抽标题与链接。"""
    out: List[Dict[str, str]] = []

    def _tag_text(block: str, *names: str) -> str:
        for name in names:
            m = re.search(
                rf"<{name}(?:\s[^>]*)?>\s*(?:<!\[CDATA\[(.*?)\]\]>|(.*?))\s*</{name}>",
                block,
                re.I | re.S,
            )
            if m:
                return ((m.group(1) if m.group(1) is not None else m.group(2)) or "").strip()
        return ""

    def _link_from(block: str) -> str:
        m = re.search(
            r'<link(?:\s[^>]*)?href=["\']([^"\']+)["\']',
            block,
            re.I,
        )
        if m:
            return (m.group(1) or "").strip()
        return _tag_text(block, "link", "guid")

    for block in re.findall(r"<item(?:\s[^>]*)?>.*?</item>", text, re.I | re.S):
        title = _tag_text(block, "title")
        link = _link_from(block)
        if link.startswith("http") and title:
            desc = _tag_text(block, "description", "content:encoded")
            pub = _tag_text(block, "pubDate", "dc:date", "published", "updated")
            out.append(
                {
                    "title": title[:300],
                    "url": link[:2000],
                    "summary": _strip_html(desc)[:2000],
                    "published": pub[:64],
                }
            )
    for block in re.findall(r"<entry(?:\s[^>]*)?>.*?</entry>", text, re.I | re.S):
        title = _tag_text(block, "title")
        link = _link_from(block)
        if link.startswith("http") and title:
            desc = _tag_text(block, "summary", "content")
            pub = _tag_text(block, "updated", "published")
            out.append(
                {
                    "title": title[:300],
                    "url": link[:2000],
                    "summary": normalize_paper_summary(_strip_html(desc))[:2000],
                    "published": pub[:64],
                }
            )
    return out


def _parse_rss_or_atom(data: bytes) -> List[Dict[str, str]]:
    items: List[Dict[str, str]] = []
    raw = data or b""
    root = None
    for candidate in (raw, _xml_sanitize_bytes(raw)):
        try:
            root = ET.fromstring(candidate)
            break
        except ET.ParseError:
            root = None
    if root is None:
        # lxml recover（若可用）
        try:
            from lxml import etree as _etree  # type: ignore

            parser = _etree.XMLParser(recover=True, resolve_entities=False)
            root_l = _etree.fromstring(raw, parser=parser)
            if root_l is not None:
                root = ET.fromstring(_etree.tostring(root_l))
        except Exception:
            root = None
    if root is None:
        return _parse_rss_items_regex(raw.decode("utf-8", errors="replace"))

    # RSS 2.0（含默认命名空间）
    channel_items = root.findall("./channel/item") or root.findall(".//{*}item")
    for item in channel_items:
        title = (item.findtext("title") or item.findtext("{*}title") or "").strip()
        link = (item.findtext("link") or item.findtext("{*}link") or "").strip()
        if not link:
            guid = item.find("guid")
            if guid is not None and (guid.text or "").strip().startswith("http"):
                link = (guid.text or "").strip()
        desc = (
            item.findtext("description")
            or item.findtext("{*}description")
            or item.findtext("{http://purl.org/rss/1.0/modules/content/}encoded")
            or ""
        ).strip()
        pub = (
            item.findtext("pubDate")
            or item.findtext("{*}pubDate")
            or item.findtext("{http://purl.org/dc/elements/1.1/}date")
            or ""
        ).strip()
        if title and link:
            items.append(
                {
                    "title": title,
                    "url": link,
                    "summary": _strip_html(desc)[:2000],
                    "published": pub,
                }
            )

    # Atom
    for entry in root.findall("atom:entry", _NS) or root.findall(
        "{http://www.w3.org/2005/Atom}entry"
    ) or root.findall(".//{http://www.w3.org/2005/Atom}entry"):
        title = (
            entry.findtext("atom:title", default="", namespaces=_NS)
            or entry.findtext("{http://www.w3.org/2005/Atom}title")
            or ""
        ).strip()
        link = ""
        for el in entry.findall("atom:link", _NS) or entry.findall(
            "{http://www.w3.org/2005/Atom}link"
        ):
            href = el.attrib.get("href") or ""
            rel = el.attrib.get("rel", "alternate")
            if href and rel in ("alternate", ""):
                link = href
                break
            if not link and href:
                link = href
        summary = (
            entry.findtext("atom:summary", default="", namespaces=_NS)
            or entry.findtext("{http://www.w3.org/2005/Atom}summary")
            or entry.findtext("atom:content", default="", namespaces=_NS)
            or ""
        ).strip()
        pub = (
            entry.findtext("atom:updated", default="", namespaces=_NS)
            or entry.findtext("atom:published", default="", namespaces=_NS)
            or ""
        ).strip()
        if title and link:
            items.append(
                {
                    "title": title,
                    "url": link,
                    "summary": normalize_paper_summary(_strip_html(summary)),
                    "published": pub,
                }
            )
    if items:
        return items
    return _parse_rss_items_regex(raw.decode("utf-8", errors="replace"))


_ARXIV_MIN_INTERVAL = float(os.getenv("ARXIV_MIN_INTERVAL") or "5.0")
_arxiv_last_call = 0.0


def _arxiv_rate_wait() -> None:
    """arXiv 官方 API 使用条款要求请求间隔 ≥ 3 秒（合规审计整改项 G1）。

    本模块会连续抓 cs.AI / cs.LG / cs.CL 三个分类，此前**完全无限速**，
    连续三次请求可能触犯其 API 条款并被临时封禁。
    """
    global _arxiv_last_call
    now = time.monotonic()
    gap = _ARXIV_MIN_INTERVAL - (now - _arxiv_last_call)
    if gap > 0:
        time.sleep(gap)
    _arxiv_last_call = time.monotonic()


def _fetch_arxiv(category: str, *, limit: int = 8, start: int = 0) -> List[Dict[str, str]]:
    n = max(1, min(int(limit or 8), 100))
    st = max(0, min(int(start or 0), 2000))
    url = (
        "http://export.arxiv.org/api/query?"
        f"search_query=cat:{quote(category)}&sortBy=submittedDate"
        f"&sortOrder=descending&start={st}&max_results={n}"
    )
    _arxiv_rate_wait()
    try:
        data = _http_get(url, accept="application/atom+xml,application/xml;q=0.9,*/*;q=0.8")
    except Exception as e:
        # 429 / 超时：退避后再空返回，让其它信源继续补库
        msg = str(e).lower()
        if "429" in msg or "rate" in msg or "timed out" in msg or "timeout" in msg:
            time.sleep(20.0)
        raise
    out: List[Dict[str, str]] = []
    for it in _parse_rss_or_atom(data):
        # 论文保留完整摘要，供深度入库（句末收尾，不硬截半句）
        summary = normalize_paper_summary((it.get("summary") or "").strip())
        it["summary"] = summary
        it["depth"] = "full_abstract" if len(summary) >= 400 else "thin"
        out.append(it)
    return out[:limit]


def _fetch_github_ai(*, limit: int = 8) -> List[Dict[str, str]]:
    """仅元数据（兼容旧调用）；新监测请用 _fetch_github_ai_readme。"""
    q = quote("topic:machine-learning stars:>200")
    url = (
        f"https://api.github.com/search/repositories?q={q}&sort=updated&order=desc"
        f"&per_page={max(1, min(limit, 20))}"
    )
    raw = _http_get(url, accept="application/vnd.github+json")
    data = json.loads(raw.decode("utf-8", errors="ignore") or "{}")
    out: List[Dict[str, str]] = []
    for row in data.get("items") or []:
        name = (row.get("full_name") or "").strip()
        html = (row.get("html_url") or "").strip()
        desc = (row.get("description") or "").strip()
        if name and html:
            out.append(
                {
                    "title": name,
                    "url": html,
                    "summary": desc[:800],
                    "published": (row.get("updated_at") or "")[:19],
                }
            )
    return out[:limit]


def _fetch_repo_readme_md(full_name: str) -> str:
    """拉取仓库 README 原文（仅 Markdown/纯文本说明，不拉代码）。

    优先 raw.githubusercontent（不占 Search/REST 配额）；API 作补充。
    """
    import base64

    name = (full_name or "").strip().strip("/")
    if not name or "/" not in name:
        return ""

    text = ""
    for branch in ("HEAD", "main", "master"):
        for fname in ("README.md", "readme.md", "README.MD", "Readme.md"):
            url = f"https://raw.githubusercontent.com/{name}/{branch}/{fname}"
            try:
                raw = _http_get(url, timeout=18.0)
                cand = raw.decode("utf-8", errors="ignore").replace("\r\n", "\n").strip()
            except Exception:
                continue
            if cand and len(cand) >= 80 and "<!DOCTYPE html>" not in cand[:200].lower():
                text = cand
                break
        if text:
            break

    # 无 Token 时 GitHub REST 极易 403，不再回退 API（raw 已失败则跳过）
    has_gh_tok = bool(
        (os.environ.get("GITHUB_TOKEN") or "").strip()
        or (os.environ.get("GH_TOKEN") or "").strip()
    )
    if not text and has_gh_tok:
        api = f"https://api.github.com/repos/{name}/readme"
        try:
            raw = _http_get(api, accept="application/vnd.github+json", timeout=20.0)
            data = json.loads(raw.decode("utf-8", errors="ignore") or "{}")
            content_b64 = data.get("content") or ""
            encoding = (data.get("encoding") or "base64").lower()
            if encoding == "base64" and content_b64:
                try:
                    text = base64.b64decode(content_b64).decode("utf-8", errors="ignore")
                except Exception:
                    text = ""
            if not text:
                dl = (data.get("download_url") or "").strip()
                if dl:
                    text = _http_get(dl, timeout=20.0).decode("utf-8", errors="ignore")
        except Exception as e:
            logger.warning("readme meta %s: %s", name, e)
            return ""

    text = (text or "").replace("\r\n", "\n").strip()
    if len(text) > 24000:
        text = text[:24000] + "\n\n…（README 已截断，仅保留说明前部）\n"
    return text


def _repos_from_awesome_lists(*, limit: int = 600) -> List[str]:
    """从公开 Awesome 清单解析 owner/repo，扩充种子（不走 Search API）。"""
    urls = (
        "https://raw.githubusercontent.com/Hannibal046/Awesome-LLM/main/README.md",
        "https://raw.githubusercontent.com/tensorchord/Awesome-LLMOps/main/README.md",
        "https://raw.githubusercontent.com/eugeneyan/applied-ml/main/README.md",
        "https://raw.githubusercontent.com/keon/awesome-nlp/master/README.md",
        "https://raw.githubusercontent.com/jbhuang0604/awesome-computer-vision/master/README.md",
        "https://raw.githubusercontent.com/josephmisiti/awesome-machine-learning/master/README.md",
        "https://raw.githubusercontent.com/dair-ai/Prompt-Engineering-Guide/main/README.md",
        "https://raw.githubusercontent.com/awesome-selfhosted/awesome-selfhosted/master/README.md",
    )
    found: List[str] = []
    seen: set = set()
    pat = re.compile(r"github\.com/([\w.-]+)/([\w.-]+)", re.I)
    skip_owners = {"topics", "collections", "settings", "orgs", "marketplace"}
    for u in urls:
        if len(found) >= limit:
            break
        try:
            body = _http_get(u, timeout=25.0).decode("utf-8", errors="ignore")
        except Exception as e:
            logger.warning("awesome list fetch failed %s: %s", u, e)
            continue
        for m in pat.finditer(body or ""):
            owner, repo = m.group(1), m.group(2)
            if owner.lower() in skip_owners:
                continue
            repo = repo.rstrip(").,;'\"")
            if repo.lower().endswith(".git"):
                repo = repo[:-4]
            full = f"{owner}/{repo}"
            key = full.lower()
            if key in seen:
                continue
            seen.add(key)
            found.append(full)
            if len(found) >= limit:
                break
        time.sleep(0.2)
    return found


def _fetch_github_ai_readme(
    *,
    limit: int = 6,
    window_days: Optional[int] = None,
    sort: str = "updated",
    page_base: int = 1,
) -> List[Dict[str, str]]:
    """
    监测 GitHub AI 相关项目：只入库 README.md 说明，不克隆仓库、不拉源码。
    window_days：仅上一周（或 N 天内）有推送的仓库，便于周更挑代表性项目。
    sort：updated | stars
    """
    queries = (
        "topic:llm stars:>200",
        "topic:deep-learning stars:>500",
        "topic:machine-learning stars:>1000",
        "topic:llm-agent stars:>100",
        "topic:rag stars:>200",
        "vllm OR sglang OR llama.cpp stars:>500",
        "topic:transformers stars:>1000",
        "topic:diffusion-models stars:>300",
        "topic:multimodal stars:>200",
        "topic:computer-vision stars:>1000",
        "topic:nlp stars:>500",
        "topic:reinforcement-learning stars:>500",
        "topic:speech-recognition stars:>200",
        "topic:vector-database stars:>200",
        "langchain OR llamaindex stars:>500",
        "topic:fine-tuning stars:>100",
        "topic:prompt-engineering stars:>50",
        "topic:autonomous-agents stars:>50",
    )
    since = ""
    if window_days and window_days > 0:
        d = (datetime.now(timezone.utc) - timedelta(days=int(window_days))).strftime(
            "%Y-%m-%d"
        )
        since = f" pushed:>{d}"

    sort_key = "stars" if (sort or "").lower() == "stars" else "updated"
    need = max(1, min(int(limit), 100))
    # 多查询合并，避免单次偏差；每查询多拉一些再去重
    per_q = max(5, min(need, 50))
    pages = 3 if need > 20 else 1
    page0 = max(1, min(int(page_base or 1), 8))
    seen_names: set = set()
    candidates: List[Dict[str, Any]] = []

    # 轮换起点，周更/种子都能覆盖不同主题
    start = int(time.time()) % len(queries)
    ordered = list(queries[start:]) + list(queries[:start])

    for q0 in ordered:
        if len(candidates) >= need * 3:
            break
        for page in range(page0, page0 + pages):
            if len(candidates) >= need * 3:
                break
            q = quote(q0 + since)
            url = (
                f"https://api.github.com/search/repositories?q={q}"
                f"&sort={sort_key}&order=desc&per_page={per_q}&page={page}"
            )
            try:
                raw = _http_get(url, accept="application/vnd.github+json")
                data = json.loads(raw.decode("utf-8", errors="ignore") or "{}")
            except Exception as e:
                logger.warning("github search failed (%s p%s): %s", q0, page, e)
                break

            rows = data.get("items") or []
            if not rows:
                break
            for row in rows:
                name = (row.get("full_name") or "").strip()
                html = (row.get("html_url") or "").strip()
                desc = (row.get("description") or "").strip()
                if not name or not html or name in seen_names:
                    continue
                if (row.get("size") or 0) == 0 and not desc:
                    continue
                seen_names.add(name)
                candidates.append(
                    {
                        "title": name,
                        "url": html,
                        "desc": desc,
                        "published": (row.get("updated_at") or "")[:19],
                        "stars": int(row.get("stargazers_count") or 0),
                        "language": str(row.get("language") or ""),
                    }
                )
            time.sleep(0.4)

    # 代表性：按 stars 再排一次（周更 / 种子）
    if sort_key == "stars" or window_days:
        candidates.sort(key=lambda x: x.get("stars") or 0, reverse=True)

    out: List[Dict[str, str]] = []
    for row in candidates:
        if len(out) >= need:
            break
        name = row["title"]
        html = row["url"]
        desc = row["desc"]
        readme = _fetch_repo_readme_md(name)
        time.sleep(0.25)
        if not readme or len(readme) < 80:
            continue
        readme = sanitize_github_readme(readme, html)
        # 核心摘要：优先仓库 description + README 正文（跳过语言条/安装推销头）
        readme_sum = extract_readme_summary(readme)
        summary = _trim_summary_at_sentence(
            ((desc or "").strip() + ("。 " if desc and readme_sum else "") + readme_sum).strip(),
            _README_SUMMARY_MAX,
        )
        out.append(
            {
                "title": name,
                "url": html,
                "summary": summary or desc or name,
                "published": row["published"],
                "readme_md": readme,
                "stars": str(row["stars"]),
                "language": row["language"],
            }
        )
    return out


def _fetch_hf_daily_papers(*, limit: int = 8) -> List[Dict[str, str]]:
    """Hugging Face daily papers JSON（公开接口，失败则空列表）。"""
    url = "https://huggingface.co/api/daily_papers"
    try:
        raw = _http_get(url, timeout=30.0)
        data = json.loads(raw.decode("utf-8", errors="ignore") or "[]")
    except Exception as e:
        logger.warning("hf daily papers failed: %s", e)
        return []
    out: List[Dict[str, str]] = []
    if isinstance(data, dict):
        data = data.get("papers") or data.get("data") or []
    for row in data or []:
        paper = row.get("paper") if isinstance(row, dict) else None
        if not isinstance(paper, dict):
            paper = row if isinstance(row, dict) else {}
        title = (paper.get("title") or row.get("title") or "").strip()
        pid = (paper.get("id") or paper.get("paperId") or "").strip()
        url_p = f"https://huggingface.co/papers/{pid}" if pid else (paper.get("url") or "")
        abstract = (paper.get("summary") or paper.get("abstract") or row.get("summary") or "").strip()
        if title:
            out.append(
                {
                    "title": title,
                    "url": url_p or "https://huggingface.co/papers",
                    "summary": normalize_paper_summary(_strip_html(abstract)),
                    "published": str(row.get("publishedAt") or row.get("date") or "")[:19],
                }
            )
        if len(out) >= limit:
            break
    return out[:limit]


def _fetch_ai_news_daily(*, limit: int = 8) -> List[Dict[str, str]]:
    try:
        from tools import ai_news_daily

        crawled = ai_news_daily.fetch_latest(limit=limit)
    except Exception as e:
        logger.warning("ai-news-daily fetch failed: %s", e)
        return []
    if not isinstance(crawled, dict) or not crawled.get("ok"):
        return []
    out: List[Dict[str, str]] = []
    for it in crawled.get("articles") or []:
        if not isinstance(it, dict):
            continue
        title = (it.get("title") or "").strip()
        link = (it.get("url") or "").strip()
        body = (it.get("detail") or it.get("summary") or it.get("content") or "").strip()
        if title and link:
            out.append(
                {
                    "title": title,
                    "url": link,
                    "summary": body[:800],
                    "published": (it.get("date") or it.get("time") or "")[:19],
                }
            )
    return out[:limit]


def _fetch_tmtpost(*, limit: int = 8) -> List[Dict[str, str]]:
    try:
        from tools import tmtpost_news

        crawled = tmtpost_news.crawl_tmtpost_nictation(
            tmtpost_news.DEFAULT_NICTATION_URL,
            limit=limit,
            ai_only=True,
            delay_sec=0.5,
        )
    except Exception as e:
        logger.warning("tmtpost fetch failed: %s", e)
        return []
    items = []
    if isinstance(crawled, dict):
        items = crawled.get("articles") or crawled.get("items") or crawled.get("news") or []
    elif isinstance(crawled, list):
        items = crawled
    out: List[Dict[str, str]] = []
    page_url = ""
    if isinstance(crawled, dict):
        page_url = (crawled.get("url") or tmtpost_news.DEFAULT_NICTATION_URL).strip()
    for it in items:
        if not isinstance(it, dict):
            continue
        title = (it.get("title") or "").strip()
        body = (
            it.get("content")
            or it.get("body")
            or it.get("summary")
            or it.get("text")
            or ""
        ).strip()
        link = (it.get("url") or it.get("link") or page_url or tmtpost_news.DEFAULT_NICTATION_URL).strip()
        if title:
            out.append(
                {
                    "title": title,
                    "url": link,
                    "summary": body[:800],
                    "published": (it.get("time") or it.get("published") or "")[:19],
                }
            )
    return out[:limit]


def _fetch_rss(url: str, *, limit: int = 8, timeout: float = 12.0) -> List[Dict[str, str]]:
    try:
        data = _http_get(url, timeout=timeout)
        return _parse_rss_or_atom(data)[:limit]
    except Exception as e:
        logger.warning("rss fetch failed (%s): %s", url, e)
        return []


_skipped_robots: List[str] = []


def _fetch_rss_robots(url: str, *, limit: int = 8, timeout: float = 12.0) -> List[Dict[str, str]]:
    """带 robots 校验的 RSS 抓取（合规审计后新增）。

    站点明确 Disallow 时**跳过并记录**，而不是硬抓。记录进 ``_skipped_robots``
    供上层在返回结果里显式告知用户「该源因 robots 未抓」，避免静默失败。
    """
    try:
        from core.crawl_robots import robots_allows

        ok, reason = robots_allows(url)
        if not ok:
            _skipped_robots.append(f"{url} ({reason})")
            logger.warning("rss skipped by robots: %s — %s", url, reason)
            return []
    except Exception as e:
        logger.debug("robots check failed for %s: %s", url, e)
    return _fetch_rss(url, limit=limit, timeout=timeout)


def _fetch_rss_first(urls: List[str], *, limit: int = 8, timeout: float = 8.0) -> List[Dict[str, str]]:
    """依次尝试多个 RSS，成功即返回。"""
    for url in urls:
        items = _fetch_rss(url, limit=limit, timeout=timeout)
        if items:
            return items
    return []


# OpenAlex：AI / ML / DL / NLP（公开 concept id）
_OPENALEX_AI_CONCEPTS = (
    "C154945302",  # Artificial intelligence
    "C119857082",  # Machine learning
    "C204321338",  # Deep learning
    "C108583219",  # Natural language processing
)
_OPENALEX_REJECT = (
    "leather",
    "bag design",
    "fashion",
    "semiotic",
    "furniture",
    "textile",
    "皮具",
    "箱包",
    "服装",
    "家具",
    "纺织",
    "符号学视角",
    "respiratory sensing",
    "wearable respiratory",
    "leather products",
    "oral diseases",
    "breast cancer",
    "neoadjuvant",
)


def _has_cjk(text: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff]", text or ""))


def _openalex_reconstruct_abstract(inv: Any) -> str:
    if not isinstance(inv, dict) or not inv:
        return ""
    positions: List[Tuple[int, str]] = []
    for word, idxs in inv.items():
        if not isinstance(idxs, list):
            continue
        for i in idxs:
            try:
                positions.append((int(i), str(word)))
            except (TypeError, ValueError):
                continue
    positions.sort()
    return " ".join(w for _, w in positions)


def _openalex_is_ai_relevant(title: str, abstract: str, concepts: Any) -> bool:
    """需有 AI/ML 信号并排除偏题。展示层可中英互译，不再强制标题含汉字。"""
    blob = f"{title}\n{abstract}".lower()
    if any(h.lower() in blob for h in _OPENALEX_REJECT):
        return False
    pro = (
        "llm",
        "gpt",
        "transformer",
        "diffusion",
        "neural",
        "machine learning",
        "deep learning",
        "large language",
        "reinforcement",
        "multimodal",
        "embedding",
        "预训练",
        "大模型",
        "神经网络",
        "深度学习",
        "机器学习",
        "强化学习",
        "多模态",
        "自然语言",
        "智能体",
        "人工智能",
        "大语言模型",
        "生成式",
        "人格蒸馏",
        "知识蒸馏",
        "语言模型",
        "bert",
        "cnn",
        "rnn",
        "gan",
    )
    title_ai = (
        "人工智能",
        "大模型",
        "深度学习",
        "机器学习",
        "神经网络",
        "大语言模型",
        "自然语言",
        "智能体",
        "强化学习",
        "多模态",
        "预训练",
        "生成式",
        "知识蒸馏",
        "人格蒸馏",
        "语言模型",
        "视觉语言",
        "扩散模型",
        "artificial intelligence",
        "machine learning",
        "deep learning",
        "large language",
        "neural network",
        "language model",
    )
    # 中文或英文标题命中 AI 词均可
    title_l = title.lower()
    if not (
        any(k in title for k in title_ai if _has_cjk(k))
        or any(k in title_l for k in title_ai if not _has_cjk(k))
    ):
        # 概念分够高也可
        ok_concept = False
        if isinstance(concepts, list):
            wanted = set(_OPENALEX_AI_CONCEPTS)
            for c in concepts:
                if not isinstance(c, dict):
                    continue
                cid = str(c.get("id") or "").rsplit("/", 1)[-1]
                try:
                    score = float(c.get("score") or 0)
                except (TypeError, ValueError):
                    score = 0.0
                if cid in wanted and score >= 0.45:
                    ok_concept = True
                    break
        if not ok_concept:
            return False
    if any(h in blob for h in pro):
        return True
    if isinstance(concepts, list):
        wanted = set(_OPENALEX_AI_CONCEPTS)
        for c in concepts:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id") or "").rsplit("/", 1)[-1]
            try:
                score = float(c.get("score") or 0)
            except (TypeError, ValueError):
                score = 0.0
            if cid in wanted and score >= 0.4:
                return True
    return False


def _openalex_work_to_item(row: Dict[str, Any]) -> Optional[Dict[str, str]]:
    title = (row.get("display_name") or row.get("title") or "").strip()
    if not title:
        return None
    loc = row.get("primary_location") or {}
    url = (
        (loc.get("landing_page_url") or "")
        or (row.get("id") or "")
        or (row.get("doi") or "")
    ).strip()
    if not (url.startswith("https://doi.org/") or url.startswith("http")):
        if row.get("doi"):
            doi = str(row.get("doi")).replace("https://doi.org/", "").strip()
            url = f"https://doi.org/{doi}" if doi else url
    abstract = _openalex_reconstruct_abstract(row.get("abstract_inverted_index"))
    if not _openalex_is_ai_relevant(title, abstract, row.get("concepts")):
        return None
    src_name = ""
    src = loc.get("source") or {}
    if isinstance(src, dict):
        src_name = (src.get("display_name") or "").strip()
    published = (row.get("publication_date") or row.get("from_publication_date") or "")[:19]
    tags = ["openalex", "zh"]
    if "cnki" in (src_name + url).lower() or "知网" in src_name:
        tags.append("cnki")
    return {
        "title": title,
        "url": url or (row.get("id") or ""),
        "summary": normalize_paper_summary(abstract or src_name or title),
        "published": published,
        "tags": ",".join(tags),
        "depth": "full_abstract" if len(abstract or "") >= 200 else "summary",
    }


def _fetch_openalex_zh(*, limit: int = 8, page: int = 1) -> List[Dict[str, str]]:
    """OpenAlex 论文（偏中文语种标签）。题录可为中/英，阅读页可互译。"""
    n = max(1, min(int(limit or 8), 50))
    per_page = min(50, max(n * 2, 30))
    pg = max(1, min(int(page or 1), 50))
    concepts = "|".join(_OPENALEX_AI_CONCEPTS)
    zh_queries = (
        "大模型",
        "深度学习",
        "机器学习",
        "大语言模型",
        "自然语言处理",
        "large language model",
        "retrieval augmented generation",
        "multimodal large language",
        "diffusion model",
        "reinforcement learning from human feedback",
        "vision language model",
        "mixture of experts",
        "transformer architecture",
        "parameter efficient fine tuning",
        "chain of thought",
        "graph neural network",
        "speech recognition",
        "object detection",
    )
    # 合规审计整改项 G2：OpenAlex 建议带 mailto 进入 polite pool（更稳定、更少限流）。
    _mailto = (os.getenv("OPENALEX_MAILTO") or "noreply@example.com").strip()
    sorts = ("publication_date:desc", "cited_by_count:desc")
    sort_key = sorts[(pg - 1) % len(sorts)]
    urls: List[str] = []
    for q in zh_queries:
        urls.append(
            "https://api.openalex.org/works?"
            f"search={quote(q)}"
            f"&filter=concepts.id:{concepts}"
            f"&sort={sort_key}&per-page={per_page}&page={pg}"
            f"&mailto={quote(_mailto)}"
        )
    # 无 search 词、仅概念过滤：扩大覆盖面
    urls.append(
        "https://api.openalex.org/works?"
        f"filter=concepts.id:{concepts}"
        f"&sort={sort_key}&per-page={per_page}&page={pg}"
        f"&mailto={quote(_mailto)}"
    )
    out: List[Dict[str, str]] = []
    seen: set = set()
    for url in urls:
        if len(out) >= n:
            break
        try:
            raw = _http_get(url, timeout=25.0, accept="application/json")
            data = json.loads(raw.decode("utf-8", errors="ignore") or "{}")
        except Exception as e:
            logger.warning("openalex fetch failed: %s", e)
            continue
        for row in data.get("results") or []:
            if not isinstance(row, dict):
                continue
            item = _openalex_work_to_item(row)
            if not item or not item.get("url"):
                continue
            key = item["url"].lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(item)
            if len(out) >= n:
                break
    return out[:n]


# 偏营销/消费数码/标题党，与「AI 专业知识」不符
_REJECT_HINTS = (
    "特惠", "促销", "地板价", "元/秒", "起售价", "笔记本电脑", "平板电脑",
    "优惠券", "秒杀", "广告", "招商", "招聘", "啊啊啊", "瘫坐", "吃瓜",
    "手机壳", "耳机", "显卡行情", "比特币价格", "炒股",
)
# 专业知识向正向信号（文章类信源需至少命中其一，或标题像论文）
_PRO_HINTS = (
    "llm", "gpt", "transformer", "diffusion", "reinforcement", "neural",
    "model", "training", "inference", "dataset", "benchmark", "pretrain",
    "agent", "rag", "embedding", "tokenizer", "fine-tun", "multimodal",
    "大模型", "神经网络", "强化学习", "扩散模型", "多模态", "预训练",
    "微调", "推理", "基准", "数据集", "智能体", "表征", "对齐", "安全",
    "research", "paper", "arxiv", "open-source", "开源", "算法", "架构",
)


def _is_ai_professional_item(item: Dict[str, str], *, kind: str) -> bool:
    """过滤非专业知识条目。论文/实验室博客默认放行；资讯类需命中专业关键词。"""
    title = (item.get("title") or "").strip()
    summary = (item.get("summary") or "").strip()
    blob = f"{title}\n{summary}".lower()
    if any(h.lower() in blob for h in _REJECT_HINTS):
        return False
    if kind in ("papers", "blogs"):
        return bool(title)
    # github / articles：要求专业信号
    if any(h.lower() in blob for h in _PRO_HINTS):
        return True
    # 标题像技术仓库名 owner/repo
    if kind == "github" and "/" in title and " " not in title.strip():
        return True
    return False


# 动态信源列表（可继续追加；论文 / 研究博客 / GitHub README）
# GitHub 抓取可选参数（由 run_ai_kb_monitor / 周更 / 种子写入）
_GITHUB_FETCH_OPTS: Dict[str, Any] = {}

AI_KB_SOURCES: List[Dict[str, Any]] = [
    {
        "id": "arxiv_ai",
        "name": "arXiv cs.AI",
        "kind": "papers",
        "fetch": lambda lim: _fetch_arxiv(
            "cs.AI", limit=lim, start=int(_GITHUB_FETCH_OPTS.get("arxiv_start") or 0)
        ),
    },
    {
        "id": "arxiv_lg",
        "name": "arXiv cs.LG",
        "kind": "papers",
        "fetch": lambda lim: _fetch_arxiv(
            "cs.LG", limit=lim, start=int(_GITHUB_FETCH_OPTS.get("arxiv_start") or 0)
        ),
    },
    {
        "id": "arxiv_cl",
        "name": "arXiv cs.CL",
        "kind": "papers",
        "fetch": lambda lim: _fetch_arxiv(
            "cs.CL", limit=lim, start=int(_GITHUB_FETCH_OPTS.get("arxiv_start") or 0)
        ),
    },
    {
        "id": "hf_papers",
        "name": "Hugging Face Daily Papers",
        "kind": "papers",
        "fetch": lambda lim: _fetch_hf_daily_papers(limit=lim),
    },
    {
        "id": "deepmind",
        "name": "Google DeepMind Blog",
        "kind": "blogs",
        "fetch": lambda lim: _fetch_rss_robots("https://deepmind.google/blog/rss.xml", limit=lim),
    },
    {
        "id": "google_research",
        "name": "Google Research Blog",
        "kind": "blogs",
        "fetch": lambda lim: _fetch_rss_robots("https://research.google/blog/rss/", limit=lim),
    },
    {
        "id": "bair_blog",
        "name": "Berkeley BAIR Blog",
        "kind": "blogs",
        "fetch": lambda lim: _fetch_rss_robots("https://bair.berkeley.edu/blog/feed.xml", limit=lim),
    },
    {
        "id": "hf_blog",
        "name": "Hugging Face Blog",
        "kind": "blogs",
        "fetch": lambda lim: _fetch_rss_robots("https://huggingface.co/blog/feed.xml", limit=lim),
    },
    {
        "id": "qbitai",
        "name": "量子位",
        "kind": "blogs",
        "wiki_sub": "01_models/cn_blogs",
        "fetch": lambda lim: _fetch_rss_robots("https://www.qbitai.com/feed", limit=lim),
    },
    {
        "id": "infoq_cn",
        "name": "InfoQ 中文",
        "kind": "blogs",
        "wiki_sub": "01_models/cn_blogs",
        # 合规整改（2026-10-08）：InfoQ 中国 robots.txt 明确写有 `Disallow: /feed/`，
        # 原 `https://www.infoq.cn/feed` 抓取已移除。保留信源但改用**站点在 robots
        # 中主动公开的 sitemap 索引**（`Sitemap: https://www.infoq.cn/sitemap/sitemap.xml`
        # —— 站点公开 sitemap 的意图即供程序发现内容，属允许范围）。
        # `_fetch_rss_robots` 仍会做一次运行时 robots 校验兜底。
        "fetch": lambda lim: _fetch_rss_robots(
            "https://www.infoq.cn/sitemap/sitemap.xml", limit=lim
        ),
    },
    {
        "id": "openalex_zh",
        "name": "中文 AI 论文（OpenAlex）",
        "kind": "papers",
        "wiki_sub": "03_papers/zh",
        "fetch": lambda lim: _fetch_openalex_zh(
            limit=lim, page=int(_GITHUB_FETCH_OPTS.get("openalex_page") or 1)
        ),
    },
    {
        "id": "github_ai_md",
        "name": "GitHub AI 项目 README",
        "kind": "github",
        "fetch": lambda lim: _fetch_github_ai_readme(
            limit=lim,
            window_days=_GITHUB_FETCH_OPTS.get("window_days"),
            sort=str(_GITHUB_FETCH_OPTS.get("sort") or "updated"),
            page_base=int(_GITHUB_FETCH_OPTS.get("page_base") or 1),
        ),
    },
    {
        "id": "ai_news_daily",
        "name": "AI News Daily 聚合",
        "kind": "articles",
        "fetch": lambda lim: _fetch_ai_news_daily(limit=lim),
    },
]


def _wiki_subdir_for_kind(kind: str) -> str:
    return {
        "papers": "03_papers",
        "articles": "04_industry",
        "github": "02_frameworks",
        "blogs": "01_models",
    }.get(kind, "01_models")


def _raw_subdir_for_kind(kind: str) -> str:
    return {
        "papers": "papers",
        "articles": "articles",
        "github": "github",
        "blogs": "blogs",
    }.get(kind, "blogs")


_TRACKING_QUERY_KEYS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "utm_id",
        "fbclid",
        "gclid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "source",
    }
)
_ARXIV_ID_RE = re.compile(
    r"(?ix)(?:arxiv\.org/(?:abs|pdf|html|ftp)/|arxiv[:\s]+)(\d{4}\.\d{4,5})(?:v\d+)?"
)
_GITHUB_REPO_RE = re.compile(
    r"(?ix)(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)"
)
_DOI_RE = re.compile(r"(?ix)(?:doi\.org/|doi:\s*)(10\.\d{4,9}/[-._;()/:A-Z0-9]+)")
_LIBRARY_SCAN_DIRS = (
    "01_models",
    "02_frameworks",
    "03_papers",
    "04_industry",
    "07_repo_wikis",
)


def _normalize_item_url(url: str) -> str:
    """统一链接形态，便于跨信源 / 跨周与库内条目去重。"""
    u = (url or "").strip()
    if not u:
        return ""
    # arxiv / doi 优先收成稳定身份
    m_arx = _ARXIV_ID_RE.search(u)
    if m_arx:
        return f"arxiv:{m_arx.group(1).lower()}"
    m_doi = _DOI_RE.search(u)
    if m_doi:
        return f"doi:{m_doi.group(1).rstrip(').,;').lower()}"
    m_gh = _GITHUB_REPO_RE.search(u)
    if m_gh:
        owner = m_gh.group(1).lower()
        repo = m_gh.group(2).lower().removesuffix(".git")
        if owner not in {"topics", "collections", "settings", "orgs", "marketplace", "sponsors"}:
            return f"github.com/{owner}/{repo}"
    try:
        p = urlparse(u)
    except Exception:
        return u.rstrip("/").lower()
    scheme = (p.scheme or "https").lower()
    if scheme not in ("http", "https"):
        return u.rstrip("/").lower()
    host = (p.netloc or "").lower()
    if host.startswith("www."):
        host = host[4:]
    path = (p.path or "").rstrip("/")
    # 丢掉追踪参数
    q = [
        (k, v)
        for k, v in parse_qsl(p.query, keep_blank_values=True)
        if k.lower() not in _TRACKING_QUERY_KEYS
    ]
    query = urlencode(q, doseq=True)
    return urlunparse((scheme, host, path, "", query, "")).lower()


def _content_dedup_keys(url: str, title: str = "", *, kind: str = "") -> List[str]:
    """内容身份键：同文不同信源 / 不同 URL 形态映射到同一组键。"""
    keys: List[str] = []
    nu = _normalize_item_url(url)
    if nu:
        keys.append(f"url:{nu}")
    title_s = re.sub(r"\s+", " ", (title or "").strip())
    # GitHub 条目标题常为 owner/repo，即使 url 缺失也能对上库
    if kind == "github" or (title_s.count("/") == 1 and " " not in title_s):
        m = re.match(r"^([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$", title_s)
        if m:
            keys.append(f"url:github.com/{m.group(1).lower()}/{m.group(2).lower()}")
    # 无可用 URL 时才用规范化标题兜底，避免误伤同名不同文
    if not keys and len(title_s) >= 24:
        tnorm = re.sub(r"[^\w\u4e00-\u9fff]+", "", title_s.lower())
        if len(tnorm) >= 16:
            keys.append(f"title:{tnorm[:80]}")
    out: List[str] = []
    seen: set = set()
    for k in keys:
        if k and k not in seen:
            seen.add(k)
            out.append(k)
    return out


def _extract_md_url_title(text: str) -> Tuple[str, str]:
    """从 wiki md 头部取 frontmatter url / title。"""
    head = (text or "")[:2500]
    url = ""
    title = ""
    m_url = re.search(r"(?m)^url:\s*(\S+)", head)
    if m_url:
        url = m_url.group(1).strip().strip("\"'")
    m_title = re.search(r'(?m)^title:\s*"([^"]*)"', head)
    if not m_title:
        m_title = re.search(r"(?m)^title:\s*(.+)$", head)
    if m_title:
        title = m_title.group(1).strip().strip("\"'")
    if not url:
        m_body = re.search(r"\*\*原文链接\*\*：\[([^\]]+)\]\(([^)]+)\)", head)
        if m_body:
            url = (m_body.group(2) or m_body.group(1) or "").strip()
    return url, title


def _build_library_dedup_index(root: Path) -> set:
    """扫描项目跟踪 / 动态前沿等目录，建立已入库内容身份集合。"""
    wiki = Path(root) / "wiki"
    keys: set = set()
    if not wiki.is_dir():
        return keys
    for rel in _LIBRARY_SCAN_DIRS:
        base = wiki / rel
        if not base.is_dir():
            continue
        try:
            files = list(base.rglob("*.md"))
        except OSError:
            continue
        for path in files:
            name = path.name.lower()
            if name in {"00_index.md", "index.md", "ingest_log.md", "readme.md", "lint-report.md"}:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            url, title = _extract_md_url_title(text)
            for k in _content_dedup_keys(url, title):
                keys.add(k)
    return keys


def _item_in_library(item: Dict[str, str], *, kind: str, library_keys: set) -> bool:
    if not library_keys:
        return False
    for k in _content_dedup_keys(item.get("url") or "", item.get("title") or "", kind=kind):
        if k in library_keys:
            return True
    return False


def _remember_library_item(item: Dict[str, str], *, kind: str, library_keys: set) -> None:
    for k in _content_dedup_keys(item.get("url") or "", item.get("title") or "", kind=kind):
        library_keys.add(k)


def _item_key(source_id: str, url: str, title: str) -> str:
    """优先按规范化 URL 指纹，避免同文换信源重复入库。"""
    keys = _content_dedup_keys(url, title)
    if keys:
        return hashlib.sha1(keys[0].encode("utf-8", errors="ignore")).hexdigest()[:16]
    raw = f"{source_id}|{url}|{title}".encode("utf-8", errors="ignore")
    return hashlib.sha1(raw).hexdigest()[:16]


def _load_seen(state_dir: Path, source_id: str) -> set:
    path = state_dir / f"{source_id}.json"
    if not path.is_file():
        return set()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return set(data.get("seen") or [])
    except Exception:
        return set()


def _save_seen(state_dir: Path, source_id: str, seen: set) -> None:
    path = state_dir / f"{source_id}.json"
    # 覆盖周更约一年以上的指纹（项目/前沿合计 ~60/周）
    vals = list(seen)[-5000:]
    path.write_text(
        json.dumps({"seen": vals, "updated_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _heuristic_key_points(title: str, summary: str, *, kind: str) -> str:
    """无 LLM 的结构化要点（从摘要句切分），保证深度入库字段完整。"""
    text = re.sub(r"\s+", " ", (summary or "").strip())
    sents = [s.strip() for s in re.split(r"(?<=[.!?。；;])\s+", text) if len(s.strip()) > 20]
    problem = sents[0] if sents else (title or "—")
    method = sents[1] if len(sents) > 1 else "见核心摘要"
    results = sents[2] if len(sents) > 2 else "见核心摘要 / 原文"
    limits = sents[-1] if len(sents) > 3 else "细节以原文为准"
    return (
        f"- **问题 / 背景**：{problem}\n"
        f"- **方法 / 贡献**：{method}\n"
        f"- **结果 / 影响**：{results}\n"
        f"- **局限 / 注意**：{limits}\n"
        f"- **类型**：{kind}\n"
    )


def _write_item(
    *,
    root: Path,
    paths: Dict[str, Path],
    source: Dict[str, Any],
    item: Dict[str, str],
) -> Optional[Path]:
    kind = source["kind"]
    title = item["title"]
    url = item["url"]
    summary = (item.get("summary") or "").strip() or title
    if kind == "papers":
        summary = normalize_paper_summary(summary)
    published = (item.get("published") or "").strip()
    today = datetime.now().strftime("%Y-%m-%d")
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    slug = _slug(f"{source['id']}_{title}")
    raw_dir = root / "raw" / _raw_subdir_for_kind(kind)
    wiki_base = root / "wiki" / _wiki_subdir_for_kind(kind)
    github_cat = ""
    wiki_sub = (source.get("wiki_sub") or "").replace("\\", "/").strip().strip("/")
    if wiki_sub and ".." not in wiki_sub.split("/"):
        wiki_dir = root / "wiki" / wiki_sub
    elif kind == "github":
        try:
            from services.github_ai_taxonomy import classify_github_project

            github_cat = classify_github_project(
                title=title,
                summary=summary,
                language=str(item.get("language") or ""),
                url=url,
            )
        except Exception:
            github_cat = "other"
        wiki_dir = wiki_base / github_cat
    else:
        wiki_dir = wiki_base
    raw_dir.mkdir(parents=True, exist_ok=True)
    wiki_dir.mkdir(parents=True, exist_ok=True)

    raw_path = raw_dir / f"{slug}.md"
    wiki_path = wiki_dir / f"{slug}.md"
    readme_md = (item.get("readme_md") or "").strip()
    if kind == "github" and readme_md:
        readme_md = sanitize_github_readme(readme_md, url)
        readme_md = _abs_github_images(readme_md, url)

    tags = ["AI", kind, source["id"]]
    for extra in (item.get("tags") or "").split(","):
        e = extra.strip()
        if e and e not in tags:
            tags.append(e)
    if item.get("language"):
        tags.append(str(item.get("language")).strip())
    if github_cat:
        tags.append(github_cat)

    stars_line = ""
    if item.get("stars") or item.get("language"):
        stars_line = (
            f"**Stars**：{item.get('stars') or '—'}　"
            f"**Language**：{item.get('language') or '—'}\n"
        )
    if github_cat:
        try:
            from services.github_ai_taxonomy import label_of_category

            stars_line += f"**类型**：{label_of_category(github_cat)}\n"
        except Exception:
            stars_line += f"**类型**：{github_cat}\n"

    depth = (item.get("depth") or "").strip()
    if not depth:
        if readme_md and len(readme_md) > 800:
            depth = "readme"
        elif len(summary) >= 800:
            depth = "full_abstract"
        elif len(summary) >= 200:
            depth = "summary"
        else:
            depth = "thin"
    trust = "primary" if kind in ("papers", "blogs", "github") else "secondary"
    quality = min(100, 40 + min(len(summary) // 20, 40) + (20 if readme_md else 0))

    tags_csv = ", ".join(tags)
    frontmatter = (
        "---\n"
        f"title: \"{title.replace(chr(34), '')}\"\n"
        f"source_id: {source['id']}\n"
        f"source_name: \"{str(source['name']).replace(chr(34), '')}\"\n"
        f"url: {url}\n"
        f"kind: {kind}\n"
        f"published: \"{(published or '—').replace(chr(34), '')}\"\n"
        f"ingested_at: {today}\n"
        f"updated_at: \"{now_iso}\"\n"
        f"depth: {depth}\n"
        f"trust_level: {trust}\n"
        f"quality_score: {quality}\n"
        f"tags: [{tags_csv}]\n"
    )
    if github_cat:
        frontmatter += f"github_category: {github_cat}\n"
    frontmatter += "---\n\n"

    key_points = _heuristic_key_points(title, summary, kind=kind)
    # 原文链接单独成行，保证阅读页始终可点到完整出处（arxiv / DOI / 博客等）
    orig_line = f"**原文链接**：[{url}]({url})\n" if url else ""
    if readme_md:
        body_md = (
            f"# {title}\n\n"
            f"**来源**：[{source['name']}]({url})\n"
            f"**信源 ID**：`{source['id']}`\n"
            f"**摄入日期**：{today}\n"
            f"**发布信息**：{published or '—'}\n"
            f"{orig_line}"
            f"{stars_line}\n"
            f"## 核心摘要\n{summary}\n\n"
            f"## 关键要点\n{key_points}\n"
            f"## README 说明（仅 Markdown，未拉源码）\n\n{readme_md}\n\n"
            f"## 标签\n{tags_csv}\n"
        )
    else:
        body_md = (
            f"# {title}\n\n"
            f"**来源**：[{source['name']}]({url})\n"
            f"**信源 ID**：`{source['id']}`\n"
            f"**摄入日期**：{today}\n"
            f"**发布信息**：{published or '—'}\n"
            f"{orig_line}"
            f"{stars_line}\n"
            f"## 核心摘要\n{summary}\n\n"
            f"## 关键要点\n{key_points}\n"
            f"## 标签\n{tags_csv}\n"
        )

    # 同路径已存在视为库内重复，不再追加「更新」段（周更要新条目而非叠改旧稿）
    if wiki_path.exists() or raw_path.exists():
        return None

    full = frontmatter + body_md
    raw_path.write_text(full, encoding="utf-8")
    wiki_path.write_text(full, encoding="utf-8")
    return wiki_path


def _append_log(log_path: Path, line: str) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if not log_path.exists():
        log_path.write_text("# AI 知识库摄入日志\n\n", encoding="utf-8")
    with log_path.open("a", encoding="utf-8") as f:
        f.write(line.rstrip() + "\n\n")


def _refresh_index(root: Path) -> None:
    wiki = root / "wiki"
    index = wiki / "00_index.md"
    lines = [
        "# AI 学习知识库索引",
        "",
        f"> 本地维护，更新于 {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "",
    ]
    for sub, title in (
        ("03_papers", "论文（arXiv / HF Daily Papers）"),
        ("01_models", "研究博客（DeepMind / Google Research / BAIR / HF Blog）"),
        ("02_frameworks", "GitHub AI 项目 README（仅 md 说明）"),
        ("04_industry", "其它"),
    ):
        d = wiki / sub
        lines.append(f"## {title}")
        if d.is_dir():
            files = sorted(
                (p for p in d.rglob("*.md") if p.name != "00_index.md"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )[:60]
            for p in files:
                rel = p.relative_to(wiki).as_posix()
                lines.append(f"- [{p.stem}]({rel})")
        else:
            lines.append("- （暂无）")
        lines.append("")
    index.write_text("\n".join(lines), encoding="utf-8")


def _count_kind_docs(root: Path, kind: str) -> int:
    wiki_sub = _wiki_subdir_for_kind(kind)
    d = root / "wiki" / wiki_sub
    if not d.is_dir():
        return 0
    n = 0
    for p in d.rglob("*.md"):
        if p.name in ("00_index.md", "ingest_log.md", "lint-report.md"):
            continue
        n += 1
    return n


def _item_quality_score(
    item: Dict[str, str],
    kind: str,
    *,
    prefer_recent_days: Optional[int] = None,
) -> float:
    """周更挑代表性：摘要越完整、越新、stars 越高越优先。"""
    summary = item.get("summary") or ""
    score = float(min(len(summary), 4000)) / 10.0
    if kind == "papers" and len(summary) >= 400:
        score += 80
    if kind == "blogs" and len(summary) >= 200:
        score += 40
    try:
        score += min(float(item.get("stars") or 0), 50000) / 100.0
    except (TypeError, ValueError):
        pass
    if (item.get("readme_md") or "").strip():
        score += 50

    # 点击 / 收藏互动分（已入库或同源 URL 有阅读行为时加权）
    try:
        from services.ai_wiki_engagement import score_for_item

        score += float(
            score_for_item(
                url=str(item.get("url") or ""),
                title=str(item.get("title") or ""),
            )
        )
    except Exception:
        pass

    if prefer_recent_days and prefer_recent_days > 0:
        pub = (item.get("published") or "").strip()
        if pub:
            try:
                raw = pub.replace("Z", "+00:00")
                if "T" in raw:
                    dt = datetime.fromisoformat(raw[:19])
                else:
                    dt = datetime.strptime(raw[:10], "%Y-%m-%d")
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                age = (datetime.now(timezone.utc) - dt.astimezone(timezone.utc)).days
                if age <= prefer_recent_days:
                    score += 120 - age * 8
                elif age <= prefer_recent_days * 2:
                    score += 20
                else:
                    score -= 30
            except Exception:
                pass
    return score


def _daily_quota_for_kind(kind: str) -> int:
    try:
        from config import (
            KB_DAILY_QUOTA_PER_SOURCE,
            KB_DAILY_QUOTA_PAPERS,
            KB_DAILY_QUOTA_BLOGS,
            KB_DAILY_QUOTA_GITHUB,
            KB_DAILY_QUOTA_ARTICLES,
        )

        mapping = {
            "papers": KB_DAILY_QUOTA_PAPERS,
            "blogs": KB_DAILY_QUOTA_BLOGS,
            "github": KB_DAILY_QUOTA_GITHUB,
            "articles": KB_DAILY_QUOTA_ARTICLES,
        }
        return max(0, int(mapping.get(kind, KB_DAILY_QUOTA_PER_SOURCE)))
    except Exception:
        return 3


def _count_ingested_today(root: Path, source_id: str) -> int:
    """统计该信源今日已写入 wiki 的篇数（按 frontmatter ingested_at / source_id）。"""
    today = datetime.now().strftime("%Y-%m-%d")
    wiki = root / "wiki"
    if not wiki.is_dir():
        return 0
    n = 0
    for p in wiki.rglob("*.md"):
        if p.name in ("00_index.md", "ingest_log.md", "lint-report.md") or "logs" in p.parts:
            continue
        try:
            head = p.read_text(encoding="utf-8", errors="ignore")[:800]
        except OSError:
            continue
        if f"source_id: {source_id}" not in head and f"source_id:{source_id}" not in head:
            if not p.name.startswith(f"{source_id}_"):
                continue
        if f"ingested_at: {today}" in head or f"**摄入日期**：{today}" in head:
            n += 1
    return n


def run_ai_kb_monitor(
    *,
    limit_per_source: int = 6,
    source_ids: Optional[List[str]] = None,
    ignore_daily_quota: bool = False,
    max_ingest: Optional[int] = None,
    github_window_days: Optional[int] = None,
    github_sort: str = "updated",
    github_page_base: int = 1,
    pick_top_across_sources: bool = False,
    prefer_recent_days: Optional[int] = None,
) -> Dict[str, Any]:
    """
    跑一轮监测入库（信源数量以 AI_KB_SOURCES 为准，可扩展）。
    受每日配额限制：每信源按类型有上限，避免知识库暴增稀释检索。
    ignore_daily_quota：周更 / 种子任务绕过日配额。
    max_ingest：本轮总入库上限（用于「论文×5 / 文章×5」）。
    pick_top_across_sources：先抓后按质量排序再写，挑代表性条目。
    prefer_recent_days：周更时优先上一周内发布的条目。
    入库前对照 wiki 已有 url/arxiv/github 身份去重，避免与库内重复。
    """
    root = _zsk_root()
    paths = _ensure_dirs(root)
    log_path = paths["logs"] / "ingest_log.md"
    wanted = set(source_ids) if source_ids else None
    library_keys = _build_library_dedup_index(root)
    report: Dict[str, Any] = {
        "ok": True,
        "zsk": str(root),
        "sources": [],
        "source_count": 0,
        "ingested": 0,
        "skipped": 0,
        "skipped_dup_library": 0,
        "quota_blocked": 0,
        "errors": [],
        "mode": "local_no_model_api",
        "quotas": {},
        "library_keys": len(library_keys),
    }

    global _GITHUB_FETCH_OPTS
    _GITHUB_FETCH_OPTS = {
        "window_days": github_window_days,
        "sort": github_sort or "updated",
        "page_base": max(1, int(github_page_base or 1)),
        # 种子多轮时由调用方轮换偏移，避免总抓同一批
        "arxiv_start": max(0, int(_GITHUB_FETCH_OPTS.get("arxiv_start") or 0)),
        "openalex_page": max(1, int(_GITHUB_FETCH_OPTS.get("openalex_page") or 1)),
    }

    # pick_top：先收集候选再统一写入
    pending: List[Tuple[float, Dict[str, Any], Dict[str, str]]] = []
    total_new = 0

    try:
        for src in AI_KB_SOURCES:
            sid = src["id"]
            if wanted is not None and sid not in wanted:
                continue
            kind = str(src.get("kind") or "")
            quota = _daily_quota_for_kind(kind)
            already = _count_ingested_today(root, sid)
            if ignore_daily_quota:
                remain = max(int(limit_per_source or 6), 1)
                if max_ingest is not None:
                    remain = max(remain, int(max_ingest))
            else:
                remain = max(0, quota - already)
            report["quotas"][sid] = {
                "kind": kind,
                "quota": quota if not ignore_daily_quota else remain,
                "already_today": already,
                "remain": remain,
            }
            entry: Dict[str, Any] = {
                "id": sid,
                "name": src["name"],
                "kind": kind,
                "new": 0,
                "quota": report["quotas"][sid]["quota"],
                "already_today": already,
                "error": "",
            }
            if remain <= 0:
                entry["error"] = f"今日配额已满({quota})"
                report["quota_blocked"] += 1
                report["sources"].append(entry)
                continue
            if max_ingest is not None and total_new >= max_ingest and not pick_top_across_sources:
                entry["error"] = f"本轮上限已满({max_ingest})"
                report["sources"].append(entry)
                continue
            try:
                # 周更/补库多抓候选，去重后仍尽量凑满配额
                fetch_n = max(remain, min(int(limit_per_source or 6), 40))
                if ignore_daily_quota:
                    fetch_n = max(fetch_n, min(max(remain * 4, 40), 120))
                if pick_top_across_sources:
                    fetch_n = max(fetch_n, 8)
                items = list(src["fetch"](fetch_n) or [])
                seen = _load_seen(paths["state"], sid)
                for it in items:
                    if not pick_top_across_sources:
                        if entry["new"] >= remain:
                            report["quota_blocked"] += 1
                            break
                        if max_ingest is not None and total_new >= max_ingest:
                            break
                    if not _is_ai_professional_item(it, kind=kind):
                        report["skipped"] += 1
                        continue
                    key = _item_key(sid, it.get("url") or "", it.get("title") or "")
                    if key in seen or _item_in_library(it, kind=kind, library_keys=library_keys):
                        report["skipped"] += 1
                        report["skipped_dup_library"] += 1
                        seen.add(key)
                        continue
                    if pick_top_across_sources:
                        pending.append(
                            (
                                _item_quality_score(
                                    it, kind, prefer_recent_days=prefer_recent_days
                                ),
                                src,
                                it,
                            )
                        )
                        continue
                    path = _write_item(root=root, paths=paths, source=src, item=it)
                    if path:
                        seen.add(key)
                        _remember_library_item(it, kind=kind, library_keys=library_keys)
                        entry["new"] += 1
                        total_new += 1
                        report["ingested"] += 1
                        _append_log(
                            log_path,
                            f"## [{datetime.now().strftime('%Y-%m-%d %H:%M')}] ingest | {src['name']}\n"
                            f"- 标题：{it.get('title')}\n- 链接：{it.get('url')}\n- 文件：{path.name}\n"
                            f"- 配额：{entry['new']}/{entry['quota']}（今日已有 {already}）",
                        )
                    else:
                        # 写盘失败或路径已存在：记为库内重复，避免下轮再试同一条
                        report["skipped"] += 1
                        report["skipped_dup_library"] += 1
                        seen.add(key)
                        _remember_library_item(it, kind=kind, library_keys=library_keys)
                    time.sleep(0.15)
                if not pick_top_across_sources:
                    _save_seen(paths["state"], sid, seen)
            except Exception as e:
                entry["error"] = str(e)
                report["errors"].append(f"{sid}: {e}")
                logger.warning("source %s failed: %s", sid, e)
            report["sources"].append(entry)

        if pick_top_across_sources and pending:
            pending.sort(key=lambda x: x[0], reverse=True)
            cap = int(max_ingest) if max_ingest is not None else int(limit_per_source or 6)
            written_by_src: Dict[str, int] = {}
            for _score, src, it in pending:
                if total_new >= cap:
                    break
                sid = src["id"]
                kind = str(src.get("kind") or "")
                seen = _load_seen(paths["state"], sid)
                key = _item_key(sid, it.get("url") or "", it.get("title") or "")
                if key in seen or _item_in_library(it, kind=kind, library_keys=library_keys):
                    report["skipped"] += 1
                    report["skipped_dup_library"] += 1
                    seen.add(key)
                    _save_seen(paths["state"], sid, seen)
                    continue
                path = _write_item(root=root, paths=paths, source=src, item=it)
                if path:
                    seen.add(key)
                    _save_seen(paths["state"], sid, seen)
                    _remember_library_item(it, kind=kind, library_keys=library_keys)
                    written_by_src[sid] = written_by_src.get(sid, 0) + 1
                    total_new += 1
                    report["ingested"] += 1
                    _append_log(
                        log_path,
                        f"## [{datetime.now().strftime('%Y-%m-%d %H:%M')}] ingest(top) | {src['name']}\n"
                        f"- 标题：{it.get('title')}\n- 链接：{it.get('url')}\n- 文件：{path.name}\n"
                        f"- score：{_score:.1f}",
                    )
                    time.sleep(0.15)
                else:
                    report["skipped"] += 1
                    report["skipped_dup_library"] += 1
                    seen.add(key)
                    _save_seen(paths["state"], sid, seen)
                    _remember_library_item(it, kind=kind, library_keys=library_keys)
            for entry in report["sources"]:
                n = written_by_src.get(entry["id"], 0)
                if n:
                    entry["new"] = n
    finally:
        _GITHUB_FETCH_OPTS = {}

    try:
        _refresh_index(root)
    except Exception as e:
        report["errors"].append(f"index: {e}")

    try:
        from services.kb_local_search import build_chunk_index

        build_chunk_index(force=True)
    except Exception:
        pass

    # 项目跟踪 / 动态前沿超量时按互动+时间淘汰旧稿
    try:
        from services.ai_wiki_cap import prune_tracked_sections

        cap_report = prune_tracked_sections()
        report["cap_prune"] = {
            "ok": bool(cap_report.get("ok")),
            "cap": cap_report.get("cap"),
            "removed_total": cap_report.get("removed_total") or 0,
            "sections": [
                {
                    "section": s.get("section"),
                    "before": s.get("before"),
                    "after": s.get("after"),
                    "removed": len(s.get("removed") or []),
                }
                for s in (cap_report.get("sections") or [])
            ],
        }
        if (cap_report.get("removed_total") or 0) > 0:
            try:
                _refresh_index(root)
            except Exception:
                pass
    except Exception as e:
        report["cap_prune"] = {"ok": False, "error": str(e)}
        logger.warning("wiki section cap prune failed: %s", e)

    report["source_count"] = len(report["sources"])
    return report


# 种子清单：知名 AI 仓库（按 full_name），避免 Search API 限流时无法补齐
_SEED_GITHUB_REPOS: Tuple[str, ...] = (
    "huggingface/transformers",
    "huggingface/diffusers",
    "huggingface/peft",
    "huggingface/accelerate",
    "huggingface/text-generation-inference",
    "vllm-project/vllm",
    "sgl-project/sglang",
    "ggerganov/llama.cpp",
    "ollama/ollama",
    "langchain-ai/langchain",
    "langchain-ai/langgraph",
    "run-llama/llama_index",
    "microsoft/autogen",
    "crewAIInc/crewAI",
    "openai/openai-python",
    "openai/whisper",
    "openai/tiktoken",
    "pytorch/pytorch",
    "pytorch/torchtune",
    "meta-llama/llama-models",
    "meta-llama/llama",
    "google-deepmind/gemma",
    "google/jax",
    "google-research/bert",
    "tensorflow/tensorflow",
    "Lightning-AI/pytorch-lightning",
    "ray-project/ray",
    "microsoft/DeepSpeed",
    "microsoft/LoRA",
    "hiyouga/LLaMA-Factory",
    "unslothai/unsloth",
    "axolotl-ai-cloud/axolotl",
    "EleutherAI/lm-evaluation-harness",
    "oobabooga/text-generation-webui",
    "AUTOMATIC1111/stable-diffusion-webui",
    "Comfy-Org/ComfyUI",
    "gradio-app/gradio",
    "streamlit/streamlit",
    "nomic-ai/gpt4all",
    "lm-sys/FastChat",
    "OpenAccess-AI-Collective/axolotl",
    "Dao-AILab/flash-attention",
    "NVIDIA/TensorRT-LLM",
    "mlc-ai/mlc-llm",
    "mozilla-ai/llamafile",
    "BerriAI/litellm",
    "BerriAI/litellm",
    "chroma-core/chroma",
    "qdrant/qdrant",
    "weaviate/weaviate",
    "milvus-io/milvus",
    "facebookresearch/faiss",
    "UKPLab/sentence-transformers",
    "explosion/spaCy",
    "allenai/allennlp",
    "allenai/OLMo",
    "bigscience-workshop/petals",
    "TogetherComputer/OpenChatKit",
    "THUDM/ChatGLM3",
    "QwenLM/Qwen",
    "QwenLM/Qwen2.5",
    "InternLM/lmdeploy",
    "open-webui/open-webui",
    "dify-ai/dify",
    "langgenius/dify",
    "FlowiseAI/Flowise",
    "Significant-Gravitas/AutoGPT",
    "babyagi/babyagi",
    "microsoft/semantic-kernel",
    "PaddlePaddle/PaddleNLP",
    "modelscope/modelscope",
    "FlagAI-Open/FlagAI",
    "deepseek-ai/DeepSeek-V3",
    "deepseek-ai/DeepSeek-R1",
    "karpathy/nanoGPT",
    "karpathy/llm.c",
    "rasbt/LLMs-from-scratch",
    "microsoft/Phi-3CookBook",
    "guidance-ai/guidance",
    "outlines-dev/outlines",
    "Instructor-AI/instructor",
    "PrefectHQ/marvin",
    "stanfordnlp/dspy",
    "stanford-futuredata/megablocks",
    "mosaicml/llm-foundry",
    "togethercomputer/RedPajama-Data",
    "EleutherAI/gpt-neox",
    "bigcode-project/starcoder",
    "Continuedev/continue",
    "Aider-AI/aider",
    "Codium-ai/pr-agent",
    "TabbyML/tabby",
    "oobabooga/text-generation-webui",
    "SillyTavern/SillyTavern",
    "lobehub/lobe-chat",
    "ChatGPTNextWeb/NextChat",
    "binary-husky/gpt_academic",
    "xtekky/gpt4free",
    "RVC-Boss/GPT-SoVITS",
    "fishaudio/fish-speech",
    "coqui-ai/TTS",
    "openai/CLIP",
    "facebookresearch/segment-anything",
    "ultralytics/ultralytics",
    "Dataherald/dataherald",
    "Unstructured-IO/unstructured",
    "infiniflow/ragflow",
    "quivrhq/quivr",
    "imartinez/privateGPT",
    "run-llama/rags",
    "netease-youdao/QAnything",
    "chatchat-space/Langchain-Chatchat",
    "OpenBMB/ChatDev",
    "geekan/MetaGPT",
    "microsoft/autogen",
    "assafelovic/gpt-researcher",
    "stanfordnlp/dspy",
    "BerriAI/litellm",
    "ollama/ollama",
    "ggerganov/whisper.cpp",
    "openai/whisper",
    "huggingface/text-generation-inference",
    "vllm-project/vllm",
    "sgl-project/sglang",
    "mlc-ai/mlc-llm",
    "Lightning-AI/litgpt",
    "Dao-AILab/flash-attention",
    "microsoft/DeepSpeed",
    "hpcaitech/ColossalAI",
    "OpenAccess-AI-Collective/axolotl",
    "hiyouga/LLaMA-Factory",
    "modelscope/swift",
    "THUDM/AgentBench",
    "XPixelGroup/BasicSR",
    "open-mmlab/mmsegmentation",
    "ultralytics/yolov5",
    "facebookresearch/detectron2",
    "IDEA-Research/GroundingDINO",
    "Shubhamai/awesome-aiagents",
    "e2b-dev/E2B",
    "browserbase/stagehand",
    "browser-use/browser-use",
    "crewAIInc/crewAI",
    "langchain-ai/langgraph",
    "langchain-ai/langchain",
    "run-llama/llama_index",
    "chroma-core/chroma",
    "qdrant/qdrant",
    "weaviate/weaviate",
    "milvus-io/milvus",
    "pgvector/pgvector",
)


def _ingest_curated_github(
    *,
    need: int,
    root: Path,
    paths: Dict[str, Path],
) -> Dict[str, Any]:
    """按固定仓库列表拉 README 入库（不走 Search API）。"""
    src = next((s for s in AI_KB_SOURCES if s["id"] == "github_ai_md"), None)
    out: Dict[str, Any] = {"ingested": 0, "skipped": 0, "errors": []}
    if not src or need <= 0:
        return out
    seen = _load_seen(paths["state"], "github_ai_md")
    library_keys = _build_library_dedup_index(root)
    log_path = paths["logs"] / "ingest_log.md"
    # 去重清单：内置种子 + Awesome 清单解析
    names: List[str] = []
    for n in list(_SEED_GITHUB_REPOS) + _repos_from_awesome_lists(limit=max(need * 3, 400)):
        n = (n or "").strip()
        if n and n not in names:
            names.append(n)
    for full_name in names:
        if out["ingested"] >= need:
            break
        html = f"https://github.com/{full_name}"
        key = _item_key("github_ai_md", html, full_name)
        item_probe = {"title": full_name, "url": html}
        if key in seen or _item_in_library(item_probe, kind="github", library_keys=library_keys):
            out["skipped"] += 1
            seen.add(key)
            continue
        try:
            readme = _fetch_repo_readme_md(full_name)
            time.sleep(0.4)
            if not readme or len(readme) < 80:
                out["skipped"] += 1
                continue
            readme = sanitize_github_readme(readme, html)
            # 种子阶段不额外打 /repos meta，节省 API 限额
            item = {
                "title": full_name,
                "url": html,
                "summary": extract_readme_summary(readme) or full_name,
                "published": "",
                "readme_md": readme,
                "stars": "",
                "language": "",
            }
            if not _is_ai_professional_item(item, kind="github"):
                out["skipped"] += 1
                continue
            path = _write_item(root=root, paths=paths, source=src, item=item)
            if path:
                seen.add(key)
                _remember_library_item(item, kind="github", library_keys=library_keys)
                out["ingested"] += 1
                _append_log(
                    log_path,
                    f"## [{datetime.now().strftime('%Y-%m-%d %H:%M')}] seed | {full_name}\n"
                    f"- 链接：{html}\n- 文件：{path.name}",
                )
            else:
                out["skipped"] += 1
                seen.add(key)
                _remember_library_item(item, kind="github", library_keys=library_keys)
        except Exception as e:
            out["errors"].append(f"{full_name}: {e}")
            logger.warning("curated seed %s: %s", full_name, e)
            # 403 限流时稍等再继续
            if "403" in str(e) or "rate limit" in str(e).lower():
                time.sleep(8.0)
    _save_seen(paths["state"], "github_ai_md", seen)
    try:
        _refresh_index(root)
    except Exception:
        pass
    return out


def run_ai_kb_seed(
    *,
    github_target: int = 50,
    papers_target: int = 50,
    batch: int = 10,
) -> Dict[str, Any]:
    """一次性补齐约 N 个分类项目 / 论文文章（绕过日配额，分批抓取）。"""
    root = _zsk_root()
    paths = _ensure_dirs(root)
    report: Dict[str, Any] = {
        "ok": True,
        "github_before": _count_kind_docs(root, "github"),
        "papers_before": _count_kind_docs(root, "papers") + _count_kind_docs(root, "blogs"),
        "rounds": [],
        "errors": [],
    }
    gh_need = max(0, int(github_target) - report["github_before"])
    pa_need = max(
        0,
        int(papers_target)
        - (_count_kind_docs(root, "papers") + _count_kind_docs(root, "blogs")),
    )
    report["github_need"] = gh_need
    report["papers_need"] = pa_need

    # 优先 curated / Awesome（不依赖 Search API，README 走 raw）
    if gh_need > 0:
        curated = _ingest_curated_github(need=gh_need, root=root, paths=paths)
        report["rounds"].append({"kind": "github_curated", **curated})
        if curated.get("errors"):
            report["errors"].extend(curated["errors"][:8])
        gh_need = max(0, int(github_target) - _count_kind_docs(root, "github"))

    # 论文/博客：优先 OpenAlex / HF / 博客（避开 arXiv 429），再混入 arXiv
    paper_ids_no_arxiv = [
        s["id"]
        for s in AI_KB_SOURCES
        if s.get("kind") in ("papers", "blogs") and not str(s["id"]).startswith("arxiv_")
    ]
    paper_ids_early = [s["id"] for s in AI_KB_SOURCES if s.get("kind") in ("papers", "blogs")]
    if pa_need > 0:
        pa_stall_e = 0
        pa_round_e = 0
        while pa_need > 0 and pa_stall_e < 14:
            n = min(max(int(batch), 12), pa_need, 50)
            _GITHUB_FETCH_OPTS["arxiv_start"] = (pa_round_e * 25) % 500
            _GITHUB_FETCH_OPTS["openalex_page"] = 1 + (pa_round_e % 12)
            # 偶数轮跳过 arXiv，减轻 429
            ids = paper_ids_no_arxiv if (pa_round_e % 2 == 0) else paper_ids_early
            if not ids:
                ids = paper_ids_early
            try:
                r = run_ai_kb_monitor(
                    limit_per_source=max(8, n // max(1, len(ids))),
                    source_ids=ids,
                    ignore_daily_quota=True,
                    max_ingest=n,
                    pick_top_across_sources=True,
                )
                report["rounds"].append(
                    {
                        "kind": "papers_blogs_early",
                        **{k: r.get(k) for k in ("ingested", "skipped", "errors")},
                    }
                )
                got = int(r.get("ingested") or 0)
                pa_need = max(
                    0,
                    int(papers_target)
                    - (_count_kind_docs(root, "papers") + _count_kind_docs(root, "blogs")),
                )
                pa_stall_e = pa_stall_e + 1 if got <= 0 else 0
                pa_round_e += 1
                if got <= 0:
                    time.sleep(1.2)
            except Exception as e:
                report["errors"].append(f"papers early seed: {e}")
                break

    # 仍不足时再用 Search（可能限流）；交替 stars/updated，空轮后换策略再试
    gh_stall = 0
    gh_round = 0
    while gh_need > 0 and gh_stall < 8:
        n = min(max(int(batch), 10), gh_need, 40)
        sort = "stars" if (gh_round % 2 == 0) else "updated"
        try:
            r = run_ai_kb_monitor(
                limit_per_source=n,
                source_ids=["github_ai_md"],
                ignore_daily_quota=True,
                max_ingest=n,
                github_sort=sort,
                github_page_base=1 + (gh_round % 6),
            )
            report["rounds"].append(
                {
                    "kind": "github_search",
                    "sort": sort,
                    **{k: r.get(k) for k in ("ingested", "skipped", "errors")},
                }
            )
            got = int(r.get("ingested") or 0)
            gh_need = max(0, int(github_target) - _count_kind_docs(root, "github"))
            gh_stall = gh_stall + 1 if got <= 0 else 0
            gh_round += 1
            if got <= 0:
                time.sleep(2.0)
        except Exception as e:
            report["errors"].append(f"github seed: {e}")
            break

    paper_ids = [s["id"] for s in AI_KB_SOURCES if s.get("kind") in ("papers", "blogs")]
    pa_stall = 0
    pa_round = 0
    while pa_need > 0 and pa_stall < 8:
        n = min(max(int(batch), 10), pa_need, 40)
        # 轮换 arXiv / OpenAlex 偏移，多轮补库不重复头部
        _GITHUB_FETCH_OPTS["arxiv_start"] = (pa_round * 20) % 400
        _GITHUB_FETCH_OPTS["openalex_page"] = 1 + (pa_round % 10)
        try:
            r = run_ai_kb_monitor(
                limit_per_source=max(6, n // max(1, len(paper_ids))),
                source_ids=paper_ids,
                ignore_daily_quota=True,
                max_ingest=n,
                pick_top_across_sources=True,
            )
            report["rounds"].append(
                {
                    "kind": "papers_blogs",
                    "arxiv_start": _GITHUB_FETCH_OPTS.get("arxiv_start"),
                    **{k: r.get(k) for k in ("ingested", "skipped", "errors")},
                }
            )
            got = int(r.get("ingested") or 0)
            pa_need = max(
                0,
                int(papers_target)
                - (_count_kind_docs(root, "papers") + _count_kind_docs(root, "blogs")),
            )
            pa_stall = pa_stall + 1 if got <= 0 else 0
            pa_round += 1
            if got <= 0:
                time.sleep(1.5)
        except Exception as e:
            report["errors"].append(f"papers seed: {e}")
            break

    report["github_after"] = _count_kind_docs(root, "github")
    report["papers_after"] = _count_kind_docs(root, "papers") + _count_kind_docs(root, "blogs")
    report["ok"] = len(report["errors"]) == 0 or report["github_after"] >= min(
        github_target, report["github_before"] + 1
    )
    return report


def list_ai_kb_sources() -> List[Dict[str, str]]:
    return [{"id": s["id"], "name": s["name"], "kind": s["kind"]} for s in AI_KB_SOURCES]


if __name__ == "__main__":
    import pprint
    import sys

    if len(sys.argv) > 1 and sys.argv[1] == "backfill":
        pprint.pp(backfill_sanitize_github_docs())
    elif len(sys.argv) > 1 and sys.argv[1] == "repair_papers":
        pprint.pp(repair_paper_kb_docs())
    elif len(sys.argv) > 1 and sys.argv[1] == "seed":
        gh = int(sys.argv[2]) if len(sys.argv) > 2 else 50
        pa = int(sys.argv[3]) if len(sys.argv) > 3 else 50
        pprint.pp(run_ai_kb_seed(github_target=gh, papers_target=pa))
    else:
        lim = 4
        if len(sys.argv) > 1:
            try:
                lim = int(sys.argv[1])
            except ValueError:
                lim = 4
        pprint.pp(run_ai_kb_monitor(limit_per_source=lim))
