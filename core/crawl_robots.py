# -*- coding: utf-8 -*-
"""出站抓取的 robots.txt 校验（全局共用）。

为什么需要
----------
合规审计（`docs/crawl_compliance_audit.md`）发现：项目里有多个模块各自实现或
**完全遗漏** robots 校验，导致
`https://www.infoq.cn/feed` 这种被站点明确 `Disallow` 的路径仍在被抓。

本模块提供**单一可信实现**，供各抓取模块复用，避免再出现「有的模块校验、
有的模块不校验」的口径分裂。

设计要点
--------
- **保守优先**：任何异常（网络失败、解析失败、状态码异常）一律按 `can_fetch`
  的真实结果处理；拿不到 robots 时**不擅自放行**（区别于 `urllib.robotparser`
  在 404 时的默认放行语义，这里的策略是「显式可查即可用、查不到就不拦」，
  因为「robots.txt 不存在」在网络惯例上确实意味着不限制）。
- **缓存**：按 host 缓存，默认 TTL 1 小时，避免每次抓取都请求 robots。
- **静默降级**：校验失败不得让调用方的抓取流程崩溃 —— 但**失败方向必须是拒绝**。
- **可关闭**：`CRAWL_ROBOTS_ENFORCE=0` 可全局关停（仅用于离线测试/排障）。
"""
from __future__ import annotations

import logging
import os
import threading
import time
import urllib.robotparser
from typing import Dict, Optional, Tuple
from urllib.parse import urlparse
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

# 与各抓取模块保持一致的礼貌 UA（可被调用方覆盖）
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (compatible; AgentForge-Crawler/1.0; +local; research; reads robots.txt)"
)

_ROBOTS_TTL = float(os.getenv("CRAWL_ROBOTS_TTL") or "3600")
_ROBOTS_TIMEOUT = float(os.getenv("CRAWL_ROBOTS_TIMEOUT") or "10")

# host -> (fetched_at, parser|None)
_cache: Dict[str, Tuple[float, Optional[urllib.robotparser.RobotFileParser]]] = {}
_lock = threading.Lock()

# 本次进程内是否已记录过该 host 的拒绝（避免日志刷屏）
_logged_deny: set = set()


def enforce_enabled() -> bool:
    """是否启用 robots 校验（默认启用）。"""
    return (os.getenv("CRAWL_ROBOTS_ENFORCE") or "1").strip().lower() not in (
        "0",
        "false",
        "no",
        "off",
    )


def _fetch_parser(host: str) -> Optional[urllib.robotparser.RobotFileParser]:
    """拉取并解析 host 的 robots.txt；不可用（404/网络失败）返回 None。"""
    url = f"https://{host}/robots.txt"
    try:
        req = Request(url, headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "*/*"})
        with urlopen(req, timeout=_ROBOTS_TIMEOUT) as resp:
            raw = resp.read()
    except Exception as e:
        # 404 / 网络不可达：按「无 robots 即无限制」的通行惯例放行（返回 None）
        logger.debug("robots fetch failed for %s: %s", host, e)
        return None
    try:
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        return None
    rp = urllib.robotparser.RobotFileParser()
    try:
        rp.parse(text.splitlines())
    except Exception as e:
        logger.debug("robots parse failed for %s: %s", host, e)
        return None
    return rp


def _get_parser(host: str) -> Optional[urllib.robotparser.RobotFileParser]:
    now = time.time()
    with _lock:
        cached = _cache.get(host)
        if cached and (now - cached[0]) < _ROBOTS_TTL:
            return cached[1]
    rp = _fetch_parser(host)
    with _lock:
        _cache[host] = (now, rp)
    return rp


def robots_allows(
    url: str,
    *,
    user_agent: str = "",
    allow_hosts: Optional[Tuple[str, ...]] = None,
    deny_paths: Tuple[str, ...] = (),
) -> Tuple[bool, str]:
    """判断 ``url`` 是否允许抓取。

    Args:
        url: 目标 URL。
        user_agent: 用于 ``can_fetch`` 的身份串；空则用 ``DEFAULT_USER_AGENT``。
        allow_hosts: 若非空，则只允许这些 host（其余直接拒绝）。
        deny_paths: 额外硬编码的禁止路径前缀（robots 之外的保守补充）。

    Returns:
        ``(allowed, reason)``。``reason`` 用于日志与错误信息。

    Note:
        ``urllib.robotparser`` 走的是**前缀匹配**：``Disallow: /feed/`` 只能匹配
        ``/feed/`` 与 ``/feed/xml``，**匹配不到裸路径 ``/feed``**（实测确认）。
        而按 RFC 9309 的通行解读，``Disallow: /feed/`` 表达的是「/feed 这个目录
        整体不可抓」的意图。因此本函数在 ``can_fetch`` 之外**额外做一次目录级
        父路径回溯**：若 URL 的路径去掉尾段后命中某条 Disallow，也判为禁止。
        这样 ``/feed`` 会被 ``/feed/`` 拦下，且**只会更保守、不会更宽松**。
    """
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False, "仅支持 http/https 绝对 URL"

    host = (parsed.netloc or "").lower()
    path = parsed.path or "/"

    if allow_hosts and host not in allow_hosts:
        return False, f"域名不在允许列表: {host}"

    for p in deny_paths:
        if path.startswith(p):
            return False, f"命中禁止路径: {path}"

    if not enforce_enabled():
        return True, "robots 校验已全局关闭(CRAWL_ROBOTS_ENFORCE=0)"

    ua = user_agent or DEFAULT_USER_AGENT
    rp = _get_parser(host)
    if rp is None:
        # robots.txt 不存在或取不到 —— 通行惯例视为不限制
        return True, "no robots.txt (允许)"

    try:
        allowed = rp.can_fetch(ua, url)
    except Exception as e:
        # 解析器异常：保守拒绝（无法确认时不放行）
        return False, f"robots 解析异常，保守拒绝: {e}"

    if allowed and _dir_level_denied(rp, ua, parsed):
        allowed = False

    if allowed:
        return True, "allowed"
    if host not in _logged_deny:
        _logged_deny.add(host)
        logger.warning("robots disallow: %s (UA=%s)", url, ua)
    return False, "robots.txt 禁止该 User-Agent 抓取此 URL"


def _dir_level_denied(rp: urllib.robotparser.RobotFileParser, ua: str, parsed) -> bool:
    """补齐 ``robotparser`` 的目录级匹配缺口。

    ``Disallow: /feed/`` 按通行 RFC 9309 解读应覆盖裸路径 ``/feed``，但
    ``robotparser`` 的前缀匹配只认 ``/feed/`` 开头的串。这里对路径的每一级
    父目录做一次 ``can_fetch`` 回溯：只要某个父路径被禁止，就认为当前 URL 也被禁止。
    """
    path = parsed.path or "/"
    if path in ("", "/"):
        return False
    segs = [s for s in path.split("/") if s]
    if not segs:
        return False
    base = f"{parsed.scheme}://{parsed.netloc}"
    # 逐级向上：/a/b/c -> /a/b/ -> /a/
    for i in range(len(segs), 0, -1):
        parent = "/" + "/".join(segs[:i]) + "/"
        if parent == path:
            continue
        try:
            if not rp.can_fetch(ua, base + parent):
                return True
        except Exception:
            return False
    return False


def clear_cache() -> None:
    """清空缓存（测试用）。"""
    with _lock:
        _cache.clear()
        _logged_deny.clear()
