# -*- coding: utf-8 -*-
"""钛媒体快报爬取：遵守 robots.txt，礼貌限速，仅抓允许路径。"""
from __future__ import annotations

import re
import time
import urllib.robotparser
from html.parser import HTMLParser
from typing import Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

DEFAULT_NICTATION_URL = "https://www.tmtpost.com/nictation/5535986"
ROBOTS_URL = "https://www.tmtpost.com/robots.txt"
USER_AGENT = "YunZhanAgent/1.0 (+local-research; respectful; reads robots.txt)"

# 快报条目：时间 + 【标题】正文
_ITEM_RE = re.compile(
    r"(?P<time>\d{1,2}:\d{2})\s*【(?P<title>[^】]{4,120})】(?P<body>.*?)(?=(?:\d{1,2}:\d{2}\s*【)|$)",
    re.S,
)

_AI_HINTS = (
    "ai", "agi", "大模型", "人工智能", "智能体", "agent", "llm", "gpt",
    "gemini", "claude", "anthropic", "量子", "gpu", "算力", "训练",
    "推理", "开源", "模型", "芯片", "waic", "多模态", "机器人",
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1
            return
        if self._skip:
            return
        if tag in ("p", "br", "li", "div", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip = max(0, self._skip - 1)

    def handle_data(self, data):
        if self._skip:
            return
        t = data.strip()
        if t:
            self.parts.append(t + " ")


_robot_parser: Optional[urllib.robotparser.RobotFileParser] = None
_robot_fetched_at = 0.0


def _get_robot_parser() -> urllib.robotparser.RobotFileParser:
    global _robot_parser, _robot_fetched_at
    now = time.time()
    if _robot_parser is not None and (now - _robot_fetched_at) < 3600:
        return _robot_parser
    rp = urllib.robotparser.RobotFileParser()
    rp.set_url(ROBOTS_URL)
    try:
        rp.read()
    except Exception:
        # 读取失败时保守：仅允许已知 nictation 路径的二次校验
        pass
    _robot_parser = rp
    _robot_fetched_at = now
    return rp


def robots_allows(url: str) -> Tuple[bool, str]:
    """按 robots.txt 判断是否允许抓取。"""
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "仅支持 http/https"
    host = (parsed.netloc or "").lower()
    if host not in ("www.tmtpost.com", "tmtpost.com"):
        return False, "仅允许 tmtpost.com 域名"
    path = parsed.path or "/"
    # robots: Disallow /sns/ /wp-content/ /search *.js *.css
    if path.startswith("/sns/") or path.startswith("/wp-content/") or path.startswith("/search"):
        return False, f"robots.txt 禁止路径: {path}"
    if path.endswith(".js") or path.endswith(".css"):
        return False, "robots.txt 禁止 js/css"
    rp = _get_robot_parser()
    try:
        allowed = rp.can_fetch(USER_AGENT, url)
        if not allowed:
            return False, "robots.txt 禁止该 User-Agent 抓取此 URL"
    except Exception:
        # parser 异常时：nictation 不在 Disallow 列表，视为允许
        if "/nictation/" not in path:
            return False, "无法确认 robots，且非 nictation 快报路径"
    return True, "allowed"


def _http_get(url: str, timeout: int = 45) -> str:
    ok, reason = robots_allows(url)
    if not ok:
        raise PermissionError(f"遵守 robots.txt，拒绝抓取: {reason}")
    req = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        charset = "utf-8"
        ct = resp.headers.get("Content-Type") or ""
        m = re.search(r"charset=([\w-]+)", ct, re.I)
        if m:
            charset = m.group(1)
        return raw.decode(charset, errors="replace")


def _is_ai_related(title: str, body: str) -> bool:
    blob = f"{title} {body}".lower()
    return any(k in blob for k in _AI_HINTS)


def parse_nictation_items(text: str, *, limit: int = 5, ai_only: bool = True) -> List[Dict[str, str]]:
    """从快报页纯文本解析条目。"""
    cleaned = re.sub(r"[ \t]+", " ", text or "")
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    # 去掉分享/收藏噪声行
    for noise in ("微博分享", "微信扫码", "微信分享", "更多快报", "投资日历", "收藏"):
        cleaned = cleaned.replace(noise, "\n")

    items: List[Dict[str, str]] = []
    for m in _ITEM_RE.finditer(cleaned):
        title = (m.group("title") or "").strip()
        body = re.sub(r"\s+", " ", (m.group("body") or "").strip())
        # 去掉尾部标签词（AGI/宏观等）
        body = re.sub(
            r"\s*(AGI|宏观|新出行|新消费|出海|互联网|新科技|企业级|新金融|新文娱|大健康|新电子)\s*$",
            "",
            body,
        ).strip()
        if len(title) < 4 or len(body) < 20:
            continue
        if ai_only and not _is_ai_related(title, body):
            continue
        items.append(
            {
                "title": title,
                "content": body,
                "time": m.group("time") or "",
                "source": "钛媒体快报",
            }
        )
        if len(items) >= limit:
            break
    return items


def crawl_tmtpost_nictation(
    url: str = DEFAULT_NICTATION_URL,
    *,
    limit: int = 5,
    ai_only: bool = True,
    delay_sec: float = 1.0,
) -> Dict:
    """
    抓取钛媒体快报页并解析最多 limit 条（默认 AI 相关）。
    遵守 robots.txt；单页抓取，不批量深挖站点。
    """
    url = (url or DEFAULT_NICTATION_URL).strip() or DEFAULT_NICTATION_URL
    ok, reason = robots_allows(url)
    if not ok:
        return {"ok": False, "error": reason, "robots": "denied", "url": url}

    # 礼貌延迟（对同站连续请求）
    if delay_sec > 0:
        time.sleep(min(float(delay_sec), 3.0))

    html = _http_get(url)
    parser = _TextExtractor()
    parser.feed(html)
    text = "".join(parser.parts)
    items = parse_nictation_items(text, limit=max(1, min(int(limit or 5), 20)), ai_only=ai_only)
    if not items:
        # 回退：不过滤 AI，仍取前 limit 条
        items = parse_nictation_items(text, limit=max(1, min(int(limit or 5), 20)), ai_only=False)

    for it in items:
        it["url"] = url

    return {
        "ok": True,
        "url": url,
        "robots": "allowed",
        "user_agent": USER_AGENT,
        "count": len(items),
        "articles": items,
        "note": "已遵守 robots.txt；仅抓取允许的快报页，限速访问，不下载 js/css，不进入 /search。",
    }
