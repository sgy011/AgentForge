# -*- coding: utf-8 -*-
"""压缩搜索/抓取结果，减少回灌 LLM 的无效 Token。

- 去重、丢弃空摘要/登录墙/下载站噪声
- 摘要截断、条数上限
- 抓取正文去页脚/导航噪声并限长
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

# 低价值域名 / 路径（登录、纯聚合广告、下载站等）
_BAD_HOST_SUBSTR = (
    "doubleclick.",
    "googlesyndication.",
    "googleadservices.",
    "facebook.com/login",
    "accounts.google.",
    "login.live.",
    "passport.",
)
_BAD_PATH_RE = re.compile(
    r"(login|signin|signup|register|cart|checkout|/ads?/|cookie|privacy-policy|"
    r"terms-of-service|javascript:|mailto:)",
    re.I,
)
_SOFT404_HINTS = re.compile(
    r"(page not found|404|access denied|请登录|验证码|captcha|enable javascript|"
    r"subscribe to continue|订阅后阅读|开通会员)",
    re.I,
)
_BOILER_LINE = re.compile(
    r"^\s*(home|首页|导航|menu|cookie|copyright|©|all rights reserved|"
    r"分享到|关注我们|相关推荐|热门文章|广告|advertisement)\s*$",
    re.I,
)


def _env_int(name: str, default: int, lo: int, hi: int) -> int:
    try:
        n = int((os.getenv(name) or str(default)).strip())
    except ValueError:
        n = default
    return max(lo, min(hi, n))


def search_max_results() -> int:
    return _env_int("AGENT_SEARCH_MAX_RESULTS", 6, 1, 20)


def search_snippet_chars() -> int:
    return _env_int("AGENT_SEARCH_SNIPPET_CHARS", 280, 80, 800)


def fetch_max_chars() -> int:
    return _env_int("AGENT_FETCH_MAX_CHARS", 6000, 1000, 20000)


def _norm_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    try:
        p = urlparse(u)
        host = (p.netloc or "").lower()
        if host.startswith("www."):
            host = host[4:]
        path = (p.path or "").rstrip("/") or "/"
        return f"{host}{path}"
    except Exception:
        return u.lower()


def _host(url: str) -> str:
    try:
        h = (urlparse(url).netloc or "").lower()
        return h[4:] if h.startswith("www.") else h
    except Exception:
        return ""


def is_low_value_hit(
    *,
    title: str = "",
    url: str = "",
    snippet: str = "",
    score: Any = None,
) -> bool:
    """判断是否应丢弃该条搜索结果。"""
    t = (title or "").strip()
    u = (url or "").strip()
    s = (snippet or "").strip()
    if not u or not u.startswith(("http://", "https://")):
        return True
    if not t and not s:
        return True
    if len(s) < 12 and len(t) < 4:
        return True
    host = _host(u)
    low = u.lower()
    for bad in _BAD_HOST_SUBSTR:
        if bad in host or bad in low:
            return True
    if _BAD_PATH_RE.search(u):
        return True
    blob = f"{t}\n{s}"
    if _SOFT404_HINTS.search(blob) and len(s) < 80:
        return True
    try:
        if score is not None and float(score) < 0.05:
            return True
    except (TypeError, ValueError):
        pass
    return False


def _snippet_of(row: Dict[str, Any], limit: int) -> str:
    raw = (
        row.get("snippet")
        or row.get("summary")
        or row.get("content")
        or row.get("description")
        or ""
    )
    text = re.sub(r"\s+", " ", str(raw)).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    # 尽量在句号/空格处收尾，避免半截词
    for sep in ("。", "！", "？", ". ", "; ", "；", " "):
        i = cut.rfind(sep)
        if i >= int(limit * 0.55):
            return cut[: i + (0 if sep == " " else len(sep))].rstrip()
    return cut.rstrip() + "…"


def _score_key(row: Dict[str, Any]) -> Tuple[float, int]:
    for k in ("rerank_score", "score", "authority"):
        v = row.get(k)
        try:
            return (float(v), len(str(row.get("snippet") or row.get("content") or "")))
        except (TypeError, ValueError):
            continue
    return (0.0, len(str(row.get("snippet") or row.get("content") or "")))


def compact_search_hits(
    rows: Iterable[Dict[str, Any]],
    *,
    max_results: Optional[int] = None,
    snippet_chars: Optional[int] = None,
    content_key: str = "snippet",
) -> List[Dict[str, Any]]:
    """过滤 + 去重 + 截断，返回给智能体用的精简列表。"""
    limit_n = max_results if max_results is not None else search_max_results()
    snip_n = snippet_chars if snippet_chars is not None else search_snippet_chars()
    ranked = sorted(list(rows or []), key=_score_key, reverse=True)
    out: List[Dict[str, Any]] = []
    seen_url: set = set()
    seen_host_title: set = set()
    for r in ranked:
        if not isinstance(r, dict):
            continue
        title = str(r.get("title") or "").strip()
        url = str(r.get("url") or "").strip()
        snip = _snippet_of(r, snip_n)
        if is_low_value_hit(title=title, url=url, snippet=snip, score=r.get("score") or r.get("rerank_score")):
            continue
        nu = _norm_url(url)
        if nu in seen_url:
            continue
        ht = f"{_host(url)}|{title.lower()[:40]}"
        if ht in seen_host_title:
            continue
        seen_url.add(nu)
        seen_host_title.add(ht)
        item: Dict[str, Any] = {
            "title": title[:160],
            "url": url,
            content_key: snip,
        }
        if r.get("date"):
            item["date"] = str(r.get("date"))[:32]
        if r.get("site_name"):
            item["site_name"] = str(r.get("site_name"))[:64]
        if r.get("provider"):
            item["provider"] = str(r.get("provider"))[:32]
        # 可选分数留给调试，默认不进上下文以省 token
        out.append(item)
        if len(out) >= limit_n:
            break
    return out


def compact_fetch_markdown(text: str, *, max_chars: Optional[int] = None) -> Tuple[str, bool]:
    """压缩网页 Markdown：去空行堆砌与页脚噪声。返回 (正文, 是否截断)。"""
    limit = max_chars if max_chars is not None else fetch_max_chars()
    raw = (text or "").replace("\r\n", "\n")
    lines: List[str] = []
    blank = 0
    for line in raw.split("\n"):
        s = line.rstrip()
        if not s.strip():
            blank += 1
            if blank <= 1:
                lines.append("")
            continue
        blank = 0
        if _BOILER_LINE.match(s.strip()):
            continue
        if len(s) > 2000:
            s = s[:2000] + "…"
        lines.append(s)
    body = "\n".join(lines).strip()
    # 去掉文末重复版权块
    body = re.sub(r"(?:\nCopyright[^\n]*){2,}\s*$", "", body, flags=re.I)
    truncated = len(body) > limit
    if truncated:
        cut = body[:limit]
        for sep in ("\n\n", "。", "\n", ". "):
            i = cut.rfind(sep)
            if i >= int(limit * 0.7):
                cut = cut[: i + len(sep)].rstrip()
                break
        body = cut + "\n\n…(正文已截断，如需细节请针对小节段落再 fetch)"
    return body, truncated
