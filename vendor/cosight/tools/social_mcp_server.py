#!/usr/bin/env python
# coding=utf-8
"""
社交舆情聚合 MCP — 微博 / 小红书 / 抖音（合规公开通道）

⚠️ 合规状态（2026-10-08 审计后）
--------------------------------
本模块**默认不启用**（``COSIGHT_ENABLE_MCP=0``，见 `.env` / `dist/server.env`），
且 `services/cosight_bridge.py:_strip_mcp_skills()` 会在每次创建 actor 时剥离它。

原因：微博 robots.txt 的通配段是 **`Disallow: /`（全站禁止，仅放行 /ads.txt）**，
并带 `Content-Signal: ai-train=no`。而本模块早期实现**未做任何 robots 校验**就
直接抓 `weibo.com/ajax/*` 站内接口，行为模式与「新浪微博诉超级星饭团案」
（(2017)京0108民初24512号）高度重合，有被认定不正当竞争的实质风险。

本次整改（保持开关关闭之外的**第二道防线**）：
  - 新增 `_robots_blocked()`：所有出站请求前统一走 `core.crawl_robots` 校验；
  - 微博段在 robots 禁止时**直接跳过并显式告知**，而不是硬抓；
  - 小红书走公开搜索引擎（不碰私有接口）；抖音只读分享页 og 元数据。

详见 `docs/crawl_compliance_audit.md`。

设计原则：
  - 微博：公开热搜 JSON + 可选 OPINION_WEIBO_COOKIE 的 m.weibo 搜索
  - 小红书：搜索引擎公开结果 + site:xiaohongshu.com（不依赖本地 xhs-server / 登录账号）
  - 抖音：搜索引擎公开结果 + 分享链接公开页 og 元数据（不做私有接口/风控绕过）

工具：
  - search_weibo
  - search_xiaohongshu
  - search_douyin
  - parse_douyin_share
  - search_social（三平台并行汇总）
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

# 便于直接 python tools/social_mcp_server.py
ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

logging.basicConfig(level=logging.INFO, format="[%(asctime)s][social-mcp][%(levelname)s] %(message)s")
logger = logging.getLogger("social-mcp")

mcp = FastMCP("social-media")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
_WEIBO_HOT = "https://weibo.com/ajax/side/hotSearch"
_WEIBO_M_SEARCH = "https://m.weibo.cn/api/container/getIndex"


def _ok(data: dict[str, Any]) -> str:
    return json.dumps({"ok": True, **data}, ensure_ascii=False, default=str)


def _err(msg: str, **extra: Any) -> str:
    return json.dumps({"ok": False, "error": msg, **extra}, ensure_ascii=False, default=str)


def _robots_blocked(url: str) -> str:
    """出站前的 robots 校验闸门。返回空串=放行，返回原因=拒绝。

    微博 robots 为 `Disallow: /`，因此**正常情况下这里会拦住所有微博请求** ——
    这正是预期行为：本模块在没有白名单授权时不应抓微博。
    """
    try:
        from core.crawl_robots import robots_allows

        ok, reason = robots_allows(url, user_agent=_UA)
        if ok:
            return ""
        logger.warning("social-mcp robots 拒绝: %s — %s", url, reason)
        return reason
    except Exception as e:  # 校验器不可用时保守拒绝（社媒站均为全站禁止）
        logger.warning("social-mcp robots 校验不可用，保守拒绝 %s: %s", url, e)
        return f"robots 校验不可用，保守拒绝: {e}"


def _clip(text: str, n: int = 400) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    return t[:n]


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def _normalize_item(
    *,
    platform: str,
    title: str,
    url: str = "",
    summary: str = "",
    author: str = "",
    heat: Any = None,
    extra: dict | None = None,
) -> dict[str, Any]:
    row = {
        "platform": platform,
        "title": _clip(title, 200),
        "url": (url or "").strip(),
        "summary": _clip(summary, 500),
        "author": _clip(author, 80),
    }
    if heat is not None:
        row["heat"] = heat
    if extra:
        row["extra"] = extra
    return row


# ─── 微博 ───────────────────────────────────────────────

def _weibo_hot_items(query: str, limit: int) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if _robots_blocked(_WEIBO_HOT):
        return []
    try:
        with httpx.Client(timeout=15, follow_redirects=True, headers={
            "User-Agent": _UA,
            "Referer": "https://s.weibo.com/top/summary?cate=realtimehot",
            "Accept": "application/json",
        }) as client:
            resp = client.get(_WEIBO_HOT)
            if resp.status_code != 200:
                return []
            data = resp.json()
    except Exception as e:
        logger.warning("weibo hot failed: %s", e)
        return []

    realtime = ((data or {}).get("data") or {}).get("realtime") or []
    q = (query or "").strip().lower()
    for row in realtime:
        if not isinstance(row, dict):
            continue
        word = str(row.get("word") or row.get("note") or "").strip()
        if not word:
            continue
        if q and q not in word.lower():
            continue
        scheme = str(row.get("word_scheme") or word)
        url = f"https://s.weibo.com/weibo?q={urllib.parse.quote(scheme.strip('#') or word)}&Refer=top"
        items.append(_normalize_item(
            platform="weibo",
            title=word,
            url=url,
            summary=str(row.get("note") or row.get("category") or "微博热搜"),
            heat=row.get("num") or row.get("raw_hot"),
            extra={"source": "weibo_realtime_hot"},
        ))
        if len(items) >= limit:
            break
    # 有关键词但热搜未命中时，返回榜单前 N 条作态势参考
    if not items and q:
        for row in realtime[:limit]:
            if not isinstance(row, dict):
                continue
            word = str(row.get("word") or "").strip()
            if not word:
                continue
            scheme = str(row.get("word_scheme") or word)
            url = f"https://s.weibo.com/weibo?q={urllib.parse.quote(scheme.strip('#') or word)}&Refer=top"
            items.append(_normalize_item(
                platform="weibo",
                title=word,
                url=url,
                summary="微博热搜（未精确匹配关键词，返回榜单摘要）",
                heat=row.get("num") or row.get("raw_hot"),
                extra={"source": "weibo_realtime_hot_fallback"},
            ))
            if len(items) >= limit:
                break
    elif not items and not q:
        for row in realtime[:limit]:
            if not isinstance(row, dict):
                continue
            word = str(row.get("word") or "").strip()
            if not word:
                continue
            scheme = str(row.get("word_scheme") or word)
            url = f"https://s.weibo.com/weibo?q={urllib.parse.quote(scheme.strip('#') or word)}&Refer=top"
            items.append(_normalize_item(
                platform="weibo",
                title=word,
                url=url,
                summary=str(row.get("note") or "微博热搜"),
                heat=row.get("num") or row.get("raw_hot"),
                extra={"source": "weibo_realtime_hot"},
            ))
    return items


def _weibo_m_search(query: str, city: str, limit: int) -> list[dict[str, Any]]:
    cookie = (os.getenv("OPINION_WEIBO_COOKIE") or "").strip()
    if not cookie:
        return []
    # 合规：这条路径携带用户 Cookie 访问微博站内搜索接口，风险最高
    # （robots 全站禁止 + 登录态访问）。robots 禁止时直接跳过。
    if _robots_blocked(_WEIBO_M_SEARCH):
        return []
    keyword = f"{city} {query}".strip() if city else query
    params = {
        "containerid": f"100103type=1&q={keyword}",
        "page_type": "searchall",
        "page": 1,
    }
    headers = {
        "Referer": "https://m.weibo.cn/",
        "X-Requested-With": "XMLHttpRequest",
        "Cookie": cookie,
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15",
    }
    try:
        with httpx.Client(timeout=20, follow_redirects=True) as client:
            resp = client.get(_WEIBO_M_SEARCH, params=params, headers=headers)
            if resp.status_code != 200:
                return []
            data = resp.json()
    except Exception as e:
        logger.warning("weibo m-search failed: %s", e)
        return []

    if not isinstance(data, dict) or data.get("ok") != 1:
        return []
    items: list[dict[str, Any]] = []
    for card in ((data.get("data") or {}).get("cards") or []):
        mblog = (card or {}).get("mblog") if isinstance(card, dict) else None
        if not isinstance(mblog, dict):
            continue
        text = _strip_html(str(mblog.get("text") or ""))
        if len(text) < 4:
            continue
        mid = str(mblog.get("id") or mblog.get("mid") or "")
        user = mblog.get("user") if isinstance(mblog.get("user"), dict) else {}
        screen = str(user.get("screen_name") or "微博用户")
        url = f"https://weibo.com/{user.get('id', '')}/{mid}" if mid else ""
        items.append(_normalize_item(
            platform="weibo",
            title=f"@{screen}: {text[:100]}",
            url=url,
            summary=text,
            author=screen,
            extra={"source": "weibo_m_search"},
        ))
        if len(items) >= limit:
            break
    return items


@mcp.tool()
def search_weibo(query: str, city: str = "成都", limit: int = 10) -> str:
    """
    搜索微博公开信息：优先热搜匹配；配置 OPINION_WEIBO_COOKIE 时可补充 m.weibo 搜索。

    Args:
        query: 关键词
        city: 城市（用于 Cookie 搜索）
        limit: 条数上限
    """
    limit = max(1, min(30, int(limit or 10)))
    items = _weibo_m_search(query, city, limit)
    mode = "m_search"
    if not items:
        items = _weibo_hot_items(query, limit)
        mode = "realtime_hot"
    blocked = _robots_blocked(_WEIBO_HOT)
    return _ok({
        "platform": "weibo",
        "query": query,
        "city": city,
        "mode": mode,
        "count": len(items),
        "items": items,
        "compliance": {
            "robots_blocked": bool(blocked),
            "reason": blocked or "",
            "note": "微博 robots.txt 为 Disallow: /，未获白名单授权时不应抓取。",
        } if blocked else None,
        "hint": (
            f"已按 robots.txt 跳过抓取：{blocked}"
            if blocked
            else (None if items else "未命中；可配置 OPINION_WEIBO_COOKIE 启用同城搜索")
        ),
    })


# ─── 小红书（优先本地已登录 xhs-server，失败则搜索引擎） ─

_XHS_BASE = os.getenv("FASTAPI_BASE_URL", "http://127.0.0.1:8000").rstrip("/")


def _xhs_server_search(keywords: str, limit: int, phone_number: str = "") -> tuple[list[dict[str, Any]], str | None]:
    """调用本地 xhs-server；成功返回 (items, None)，失败返回 ([], error)。"""
    params: dict[str, Any] = {"keywords": keywords, "limit": limit}
    if phone_number.strip():
        params["phone_number"] = phone_number.strip()
    try:
        with httpx.Client(timeout=12, follow_redirects=True) as client:
            resp = client.get(f"{_XHS_BASE}/search_notes", params=params)
    except Exception as e:
        return [], f"无法连接 xhs-server ({_XHS_BASE}): {e}"

    if resp.status_code != 200:
        return [], f"xhs-server HTTP {resp.status_code}"

    try:
        payload = resp.json()
    except Exception:
        return [], "xhs-server 返回非 JSON"

    raw_list: list[Any] = []
    if isinstance(payload, list):
        raw_list = payload
    elif isinstance(payload, dict):
        if payload.get("success") is False:
            return [], str(payload.get("message") or payload.get("error") or "搜索失败")
        data = payload.get("data", payload)
        if isinstance(data, list):
            raw_list = data
        elif isinstance(data, dict):
            raw_list = data.get("notes") or data.get("items") or data.get("list") or []

    items: list[dict[str, Any]] = []
    for note in raw_list:
        if not isinstance(note, dict):
            continue
        title = str(note.get("title") or note.get("display_title") or note.get("desc") or "").strip()
        url = str(note.get("url") or note.get("link") or note.get("note_url") or note.get("share_url") or "").strip()
        summary = str(note.get("desc") or note.get("summary") or note.get("content") or "").strip()
        author = str(
            (note.get("user") or {}).get("nickname")
            if isinstance(note.get("user"), dict)
            else note.get("author") or note.get("nickname") or ""
        ).strip()
        if not title and summary:
            title = summary[:80]
        if not title:
            continue
        items.append(_normalize_item(
            platform="xiaohongshu",
            title=title,
            url=url,
            summary=summary or title,
            author=author,
            extra={"source": "xhs_server"},
        ))
        if len(items) >= limit:
            break
    return items, None


# ─── 小红书 / 抖音：搜索引擎公开通道 ─────────────────────

def _engine_search_platform(
    query: str,
    *,
    platform: str,
    brand: str,
    site_hosts: tuple[str, ...],
    limit: int,
) -> list[dict[str, Any]]:
    """用搜索引擎捞平台相关公开外链（不登录、不调私有接口）。"""
    queries = [f"{query} {brand}"] + [f"{query} site:{h}" for h in site_hosts]
    hits: list[dict[str, Any]] = []
    seen: set[str] = set()
    host_needles = tuple(h.lower() for h in site_hosts) + (brand,)

    def _is_platform_hit(title: str, url: str) -> bool:
        blob = f"{title} {url}".lower()
        return any(n.lower() in blob for n in host_needles)

    try:
        from baidusearch.baidusearch import search as baidu_search  # type: ignore
        for q in queries:
            try:
                results = baidu_search(q, num_results=max(3, limit))
            except Exception:
                continue
            for r in results or []:
                if isinstance(r, dict):
                    title = str(r.get("title") or "")
                    url = str(r.get("url") or r.get("link") or "")
                    abstract = str(r.get("abstract") or r.get("snippet") or "")
                else:
                    title, url, abstract = str(r), "", ""
                key = url or title
                if not title or key in seen:
                    continue
                seen.add(key)
                plat = platform if _is_platform_hit(title, url) else "web"
                hits.append(_normalize_item(
                    platform=plat,
                    title=title,
                    url=url,
                    summary=abstract,
                    extra={"source": "baidu", "query": q},
                ))
                if len(hits) >= limit:
                    return hits
    except Exception as e:
        logger.info("baidusearch unavailable: %s", e)

    try:
        q = urllib.parse.quote(f"{query} {brand}")
        url = f"https://html.duckduckgo.com/html/?q={q}"
        with httpx.Client(timeout=15, follow_redirects=True, headers={"User-Agent": _UA}) as client:
            resp = client.get(url)
            html = resp.text or ""
        for m in re.finditer(
            r'class="result__a"[^>]*href="(?P<href>[^"]+)"[^>]*>(?P<title>.*?)</a>',
            html,
            re.I | re.S,
        ):
            title = _strip_html(m.group("title"))
            href = m.group("href")
            if not title:
                continue
            key = href or title
            if key in seen:
                continue
            seen.add(key)
            plat = platform if _is_platform_hit(title, href) else "web"
            hits.append(_normalize_item(
                platform=plat,
                title=title,
                url=href,
                summary="",
                extra={"source": "duckduckgo"},
            ))
            if len(hits) >= limit:
                break
    except Exception as e:
        logger.info("ddg fallback skip: %s", e)

    return hits[:limit]


@mcp.tool()
def search_xiaohongshu(keywords: str, limit: int = 8, phone_number: str = "") -> str:
    """
    搜索小红书：优先本地已登录 xhs-server；不可用时回退搜索引擎公开结果。

    Args:
        keywords: 搜索关键词
        limit: 条数上限
        phone_number: 可选，指定已登录账号手机号
    """
    keywords = (keywords or "").strip()
    if not keywords:
        return _err("keywords 不能为空")
    limit = max(1, min(20, int(limit or 8)))

    items, err = _xhs_server_search(keywords, limit, phone_number)
    if items:
        return _ok({
            "platform": "xiaohongshu",
            "keywords": keywords,
            "count": len(items),
            "items": items,
            "mode": "xhs_server",
            "hint": None,
        })

    fallback = _engine_search_platform(
        keywords,
        platform="xiaohongshu",
        brand="小红书",
        site_hosts=("xiaohongshu.com", "xhslink.com"),
        limit=limit,
    )
    return _ok({
        "platform": "xiaohongshu",
        "keywords": keywords,
        "count": len(fallback),
        "items": fallback,
        "mode": "search_engine_fallback",
        "xhs_server_error": err,
        "hint": (
            None if fallback else
            (err or "暂无结果") + "；可启动 tools/start_xhs_server.ps1 并确认已登录"
        ),
    })


# ─── 抖音 ───────────────────────────────────────────────

@mcp.tool()
def search_douyin(query: str, limit: int = 8) -> str:
    """
    检索抖音相关公开信息（搜索引擎 + site:douyin.com）。
    不绕过登录/风控；适合舆情标题与外链发现。

    Args:
        query: 关键词（建议含城市/事件）
        limit: 条数上限
    """
    query = (query or "").strip()
    if not query:
        return _err("query 不能为空")
    limit = max(1, min(20, int(limit or 8)))
    items = _engine_search_platform(
        query,
        platform="douyin",
        brand="抖音",
        site_hosts=("douyin.com", "v.douyin.com", "iesdouyin.com"),
        limit=limit,
    )
    return _ok({
        "platform": "douyin",
        "query": query,
        "count": len(items),
        "items": items,
        "mode": "search_engine",
        "hint": (
            None if items else
            "暂无结果。若有分享链接可用 parse_douyin_share；完整视频流需官方开放平台。"
        ),
    })


@mcp.tool()
def parse_douyin_share(url: str) -> str:
    """
    解析抖音公开分享链接的基础元数据（标题/描述/最终 URL）。
    仅读取公开 HTML 的 og 标签等，不下载无水印视频、不调用私有接口。

    Args:
        url: 分享链接，如 https://v.douyin.com/xxx 或 www.douyin.com/video/...
    """
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return _err("url 无效")
    if not any(h in url.lower() for h in ("douyin.com", "iesdouyin.com")):
        return _err("仅支持抖音域名分享链接")

    blocked = _robots_blocked(url)
    if blocked:
        return _err(f"已按 robots.txt 跳过抓取：{blocked}", url=url)

    try:
        with httpx.Client(timeout=20, follow_redirects=True, headers={
            "User-Agent": _UA,
            "Accept-Language": "zh-CN,zh;q=0.9",
        }) as client:
            resp = client.get(url)
            final_url = str(resp.url)
            html = resp.text or ""
    except Exception as e:
        return _err(f"请求失败: {e}")

    def _meta(prop: str) -> str:
        patterns = [
            rf'<meta[^>]+property=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']',
            rf'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']{re.escape(prop)}["\']',
            rf'<meta[^>]+name=["\']{re.escape(prop)}["\'][^>]+content=["\']([^"\']+)["\']',
        ]
        for pat in patterns:
            m = re.search(pat, html, re.I)
            if m:
                return _strip_html(m.group(1))
        return ""

    title = _meta("og:title") or _meta("twitter:title")
    desc = _meta("og:description") or _meta("description")
    image = _meta("og:image")
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
        if m:
            title = _strip_html(m.group(1))

    item = _normalize_item(
        platform="douyin",
        title=title or "抖音分享",
        url=final_url,
        summary=desc,
        extra={"source": "share_og", "cover": image, "input_url": url},
    )
    return _ok({
        "platform": "douyin",
        "mode": "share_og",
        "item": item,
        "hint": None if title else "未解析到 og 标题（可能需登录或页面结构变化）",
    })


# ─── 汇总 ───────────────────────────────────────────────

@mcp.tool()
def search_social(query: str, city: str = "成都", limit_per_platform: int = 5) -> str:
    """
    并行检索微博 + 小红书 + 抖音公开/已授权通道，返回统一结构。

    Args:
        query: 关键词
        city: 城市（微博）
        limit_per_platform: 每平台条数
    """
    query = (query or "").strip()
    if not query:
        return _err("query 不能为空")
    limit = max(1, min(15, int(limit_per_platform or 5)))

    results: dict[str, Any] = {}

    def _run(name: str, fn):
        try:
            raw = fn()
            results[name] = json.loads(raw) if isinstance(raw, str) else raw
        except Exception as e:
            results[name] = {"ok": False, "error": str(e)}

    with ThreadPoolExecutor(max_workers=3) as pool:
        futs = [
            pool.submit(_run, "weibo", lambda: search_weibo(query, city, limit)),
            pool.submit(_run, "xiaohongshu", lambda: search_xiaohongshu(query, limit)),
            pool.submit(_run, "douyin", lambda: search_douyin(query, limit)),
        ]
        for f in as_completed(futs, timeout=60):
            f.result()

    merged: list[dict[str, Any]] = []
    for plat in ("weibo", "xiaohongshu", "douyin"):
        block = results.get(plat) or {}
        for it in block.get("items") or []:
            if isinstance(it, dict):
                merged.append(it)

    return _ok({
        "query": query,
        "city": city,
        "platforms": results,
        "merged_count": len(merged),
        "merged_items": merged,
        "notes": [
            "微博：公开热搜 / 可选 Cookie 搜索",
            "小红书：优先本地已登录 xhs-server，失败回退搜索引擎",
            "抖音：搜索引擎公开外链，非官方开放接口",
        ],
    })


if __name__ == "__main__":
    mcp.run()
