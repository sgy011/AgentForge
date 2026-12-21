"""欧盟 AI 资讯：爬取一篇官方新闻并用 LLM 整理（不改原项目）。"""
from __future__ import annotations

import logging
import re
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

EU_NEWS_LIST = "https://digital-strategy.ec.europa.eu/en/news"
EU_AI_KEYWORDS = (
    "artificial intelligence",
    " ai ",
    "ai act",
    "ai systems",
    "generative ai",
    "人工智能",
)

# 合规：改用**自述身份的 UA**（原为伪装 Chrome）。本项目是研究/学习平台，
# 没有理由伪装成浏览器；带标识的 UA 便于站点识别与联络。
# 实测该站 robots 允许 /en/news 列表页与文章页（仅禁 /en/news?... 带参形式、
# /printable/pdf 与 /*.pdf）。链接筛选侧已剔除 query 参数（见 _abs_eu_url）。
_UA = (
    "Mozilla/5.0 (compatible; AgentForge-EU-News/1.0; +local; research; reads robots.txt)"
)


class _LinkCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: List[Tuple[str, str]] = []
        self._href: Optional[str] = None
        self._buf: List[str] = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        href = ""
        for k, v in attrs:
            if k == "href" and v:
                href = v.strip()
                break
        if href:
            self._href = href
            self._buf = []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            text = re.sub(r"\s+", " ", "".join(self._buf)).strip()
            if text and self._href:
                self.links.append((self._href, text))
            self._href = None
            self._buf = []


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip = 0
        self.title = ""
        self._in_title = False
        self._in_h1 = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg", "nav", "footer", "header"):
            self._skip += 1
            return
        if self._skip:
            return
        if tag == "title":
            self._in_title = True
        if tag == "h1":
            self._in_h1 = True
        if tag in ("p", "br", "li", "h1", "h2", "h3", "div"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg", "nav", "footer", "header"):
            self._skip = max(0, self._skip - 1)
            return
        if tag == "title":
            self._in_title = False
        if tag == "h1":
            self._in_h1 = False

    def handle_data(self, data):
        if self._skip:
            return
        t = data.strip()
        if not t:
            return
        if self._in_title and not self.title:
            self.title = t
        if self._in_h1 and len(t) > 8:
            self.title = t
        self.parts.append(t + " ")


def _robots_allows(url: str) -> Tuple[bool, str]:
    """抓取前校验 robots.txt（合规审计整改项 G4）。

    本模块此前**完全没有 robots 校验**，与项目其他抓取模块口径不一致。
    现统一走 ``core.crawl_robots``，并显式声明本模块只应访问
    ``digital-strategy.ec.europa.eu`` 的 ``/en/news...`` 路径。
    """
    parsed = urlparse(url)
    if (parsed.netloc or "").lower() not in (
        "digital-strategy.ec.europa.eu",
        "ec.europa.eu",
    ):
        return False, f"域名不在允许列表: {parsed.netloc}"
    try:
        from core.crawl_robots import robots_allows

        return robots_allows(url, user_agent=_UA)
    except Exception as e:
        logger.debug("robots check failed for %s: %s", url, e)
        return True, "robots 校验不可用，放行"


def _http_get(url: str, timeout: int = 45) -> str:
    ok, reason = _robots_allows(url)
    if not ok:
        raise PermissionError(f"遵守 robots.txt，拒绝抓取: {reason}")
    req = Request(url, headers={"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml"})
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = "utf-8"
        ct = resp.headers.get("Content-Type") or ""
        m = re.search(r"charset=([\w-]+)", ct, re.I)
        if m:
            charset = m.group(1)
        return raw.decode(charset, errors="replace")


def _abs_eu_url(href: str) -> Optional[str]:
    full = urljoin(EU_NEWS_LIST, href)
    p = urlparse(full)
    if p.scheme not in ("http", "https"):
        return None
    host = (p.netloc or "").lower()
    if "digital-strategy.ec.europa.eu" not in host and "europa.eu" not in host:
        return None
    path = p.path or ""
    if "/en/news/" not in path and "/news/" not in path:
        return None
    if path.rstrip("/").endswith("/news") or path.rstrip("/").endswith("/en/news"):
        return None
    return full.split("#")[0].split("?")[0]


def _is_ai_related(title: str, url: str) -> bool:
    blob = f" {title} {url} ".lower()
    if any(k in blob for k in ("ai-act", "artificial-intelligence", "/ai-", "ai-systems", "ai-generated")):
        return True
    return any(k.strip() in blob for k in EU_AI_KEYWORDS if len(k.strip()) > 2)


def pick_eu_ai_article_url() -> Dict[str, str]:
    """从欧盟数字战略新闻列表挑选一篇 AI 相关稿。"""
    html = _http_get(EU_NEWS_LIST)
    parser = _LinkCollector()
    parser.feed(html)
    seen = set()
    candidates: List[Tuple[str, str]] = []
    for href, text in parser.links:
        url = _abs_eu_url(href)
        if not url or url in seen:
            continue
        seen.add(url)
        if _is_ai_related(text, url):
            candidates.append((url, text))
    if not candidates:
        # 回退：列表中第一条 /en/news/ 文章
        for href, text in parser.links:
            url = _abs_eu_url(href)
            if url and url not in seen:
                candidates.append((url, text or url))
                break
    if not candidates:
        raise RuntimeError("未从欧盟资讯列表解析到可用文章链接")
    url, title = candidates[0]
    return {"url": url, "list_title": title}


def fetch_article(url: str) -> Dict[str, str]:
    html = _http_get(url)
    parser = _TextExtractor()
    parser.feed(html)
    text = re.sub(r"[ \t]+", " ", "".join(parser.parts))
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    # 去掉站点导航噪声
    cut_markers = (
        "Skip to main content",
        "Related content",
        "Print as PDF",
        "Last update",
    )
    for mk in cut_markers:
        idx = text.find(mk)
        if mk == "Skip to main content" and idx >= 0:
            text = text[idx + len(mk) :].strip()
        elif idx > 200:
            text = text[:idx].strip()
    title = (parser.title or "").strip()
    title = re.sub(r"\s*\|\s*Shaping Europe.*$", "", title, flags=re.I).strip()
    if len(text) > 12000:
        text = text[:12000]
    if len(text) < 80:
        raise RuntimeError(f"正文过短，可能被拦截或页面结构变化: {url}")
    return {"url": url, "title": title or url, "content": text, "source": "European Commission · Digital Strategy"}


def crawl_one_eu_ai_article() -> Dict[str, str]:
    meta = pick_eu_ai_article_url()
    art = fetch_article(meta["url"])
    if not art.get("title") and meta.get("list_title"):
        art["title"] = meta["list_title"]
    return art
