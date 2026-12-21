#!/usr/bin/env python
# coding=utf-8
"""
合规直连源抓取：腾讯新闻成都频道、本地媒体门户、政务固定入口、
微博成都同城、微博实时热搜。

原则（参考主流站点 robots / 服务协议）：
- 识别 User-Agent，遵守 Crawl-delay（默认间隔 ≥1.2s）
- 抓取前检查 robots.txt；对门户公开榜单仅用其同源 companion JSON / 列表页公开链接
- 不绕过登录墙；仅返回标题/热度/公开 URL，不做全站爬取
- 微博实时热点门户：https://s.weibo.com/top/summary?cate=realtimehot
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
import urllib.parse
import urllib.robotparser
from datetime import datetime
from typing import Any

import httpx

logger = logging.getLogger("opinion-alert.sources")

_UA = os.getenv(
    "OPINION_CRAWL_USER_AGENT",
    "Co-Sight-OpinionBot/1.0 (+https://github.com/; municipal-opinion-monitor)",
)
# weibo.com robots Crawl-delay: 1 → 默认不低于 1.2s
_MIN_INTERVAL = max(1.0, float(os.getenv("OPINION_CRAWL_MIN_INTERVAL", "1.2") or "1.2"))
_DEFAULT_DIRECT_LIMIT = max(1, min(50, int(os.getenv("OPINION_DIRECT_SOURCE_LIMIT", "20") or "20")))
_ENABLE_QQ = os.getenv("OPINION_DIRECT_QQ", "true").strip().lower() in ("1", "true", "yes", "on")
_ENABLE_WEIBO = os.getenv("OPINION_DIRECT_WEIBO", "true").strip().lower() in ("1", "true", "yes", "on")
_ENABLE_WEIBO_HOT = os.getenv("OPINION_DIRECT_WEIBO_HOT", "true").strip().lower() in ("1", "true", "yes", "on")
_ENABLE_LOCAL_MEDIA = os.getenv("OPINION_DIRECT_LOCAL_MEDIA", "true").strip().lower() in ("1", "true", "yes", "on")
_ENABLE_GOV_PORTALS = os.getenv("OPINION_DIRECT_GOV_PORTALS", "true").strip().lower() in ("1", "true", "yes", "on")

_last_fetch: dict[str, float] = {}
_robots_cache: dict[str, tuple[float, urllib.robotparser.RobotFileParser | None]] = {}
_ROBOTS_TTL = 3600.0

_QQ_API = "https://r.inews.qq.com/gw/event/pc_hot_ranking_list"
_WEIBO_HOT = "https://weibo.com/ajax/statuses/hot_band"
_WEIBO_TOPIC = "https://weibo.com/ajax/statuses/topic_band"
_WEIBO_HOT_SEARCH = "https://weibo.com/ajax/side/hotSearch"
_WEIBO_M_SEARCH = "https://m.weibo.cn/api/container/getIndex"
_WEIBO_REALTIME_PORTAL = "https://s.weibo.com/top/summary?cate=realtimehot"

_SKIP_QQ_TYPES = {"560", "525"}

# 门户页允许的 companion API（页面自身调用的公开 JSON，低频监测）
_PORTAL_API_RULES: dict[str, dict[str, Any]] = {
    "qq_chengdu": {
        "portal_host": "news.qq.com",
        "portal_path": "/d/chengdu",
        "api_hosts": {"r.inews.qq.com", "i.news.qq.com"},
        "api_prefixes": ("/gw/event/", "/web_feed/"),
    },
    "weibo_chengdu": {
        "portal_host": "weibo.com",
        "portal_path": "/chengdu",
        "api_hosts": {"weibo.com", "m.weibo.cn"},
        "api_prefixes": ("/ajax/statuses/hot_band", "/ajax/statuses/topic_band", "/api/container/getIndex"),
    },
    # 实时热搜榜：门户页 s.weibo.com/top/summary?cate=realtimehot 同源公开 JSON
    "weibo_realtime_hot": {
        "portal_host": "s.weibo.com",
        "portal_path": "/top/summary",
        "api_hosts": {"weibo.com", "s.weibo.com"},
        "api_prefixes": ("/ajax/side/hotSearch", "/ajax/statuses/hot_band", "/top/summary"),
    },
}
# ⚠️ 合规整改（2026-10-08）：本开关原默认 `true`，语义是「即便 robots.txt 判定禁止，
# 也放行门户页同源的公开热榜 JSON」。这属于**明知禁止仍抓取**，正是判例
# （新浪微博诉超级星饭团案 (2017)京0108民初24512号）认定「主观恶意」的关键事实。
# 现改为**默认 false**：robots 说不能抓就不抓。确需放行的部署须显式设
# OPINION_PORTAL_API_RELAX=1 并自行承担合规判断。
# 详见 docs/crawl_compliance_audit.md §2.4。
_RELAX_PORTAL_API = os.getenv("OPINION_PORTAL_API_RELAX", "false").strip().lower() in ("1", "true", "yes", "on")
_WEIBO_PORTAL_KEYS = frozenset({"weibo_chengdu", "weibo_realtime_hot"})


def _rate_wait(host: str) -> None:
    now = time.monotonic()
    last = _last_fetch.get(host, 0.0)
    gap = _MIN_INTERVAL - (now - last)
    if gap > 0:
        time.sleep(gap)
    _last_fetch[host] = time.monotonic()


def _portal_entry_allowed(portal_key: str) -> bool:
    rule = _PORTAL_API_RULES.get(portal_key)
    if not rule:
        return False
    portal_url = f"https://{rule['portal_host']}{rule['portal_path']}"
    parsed = urllib.parse.urlparse(portal_url)
    host = parsed.netloc.lower()
    now = time.monotonic()
    cached = _robots_cache.get(host)
    if cached and now - cached[0] < _ROBOTS_TTL:
        rp = cached[1]
    else:
        rp = urllib.robotparser.RobotFileParser()
        robots_url = f"{parsed.scheme}://{host}/robots.txt"
        try:
            _rate_wait(host)
            with httpx.Client(timeout=12, follow_redirects=True) as client:
                resp = client.get(robots_url, headers={"User-Agent": _UA})
                if resp.status_code >= 400:
                    rp = None
                else:
                    rp.parse(resp.text.splitlines())
        except Exception:
            rp = None
        _robots_cache[host] = (now, rp)
    if rp is None or rp.can_fetch(_UA, portal_url):
        return True
    # 微博对通用 UA 多为 Disallow:/；显式开启时仅访问门户页同源的公开热榜 JSON（低频）
    weibo_ok = _ENABLE_WEIBO if portal_key == "weibo_chengdu" else _ENABLE_WEIBO_HOT
    return bool(_RELAX_PORTAL_API and portal_key in _WEIBO_PORTAL_KEYS and weibo_ok)


def _portal_api_allowed(url: str, portal_key: str) -> bool:
    if not _RELAX_PORTAL_API:
        return False
    rule = _PORTAL_API_RULES.get(portal_key)
    if not rule:
        return False
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path or "/"
    if host not in rule["api_hosts"]:
        return False
    if not any(path.startswith(p) for p in rule["api_prefixes"]):
        return False
    portal_url = f"https://{rule['portal_host']}{rule['portal_path']}"
    return _portal_entry_allowed(portal_key)


def _robots_allowed(url: str, *, portal_key: str = "") -> bool:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return False
    host = parsed.netloc.lower()
    now = time.monotonic()
    cached = _robots_cache.get(host)
    if cached and now - cached[0] < _ROBOTS_TTL:
        rp = cached[1]
    else:
        rp = urllib.robotparser.RobotFileParser()
        robots_url = f"{parsed.scheme}://{host}/robots.txt"
        try:
            _rate_wait(host)
            with httpx.Client(timeout=12, follow_redirects=True) as client:
                resp = client.get(robots_url, headers={"User-Agent": _UA})
                if resp.status_code >= 400:
                    rp = None
                else:
                    rp.parse(resp.text.splitlines())
        except Exception as e:
            logger.debug("robots fetch failed %s: %s", host, e)
            rp = None
        _robots_cache[host] = (now, rp)
    if rp is None:
        return True
    allowed = rp.can_fetch(_UA, url)
    if allowed:
        return True
    if portal_key and _portal_api_allowed(url, portal_key):
        return True
    return False


def _http_get_json(
    url: str,
    *,
    params: dict | None = None,
    headers: dict | None = None,
    portal_key: str = "",
) -> dict | list | None:
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.lower()
    if not _robots_allowed(url, portal_key=portal_key):
        logger.info("robots disallow: %s", url)
        return None
    hdrs = {"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9", "Accept": "application/json, text/plain, */*"}
    if headers:
        hdrs.update(headers)
    try:
        _rate_wait(host)
        with httpx.Client(timeout=20, follow_redirects=True, headers=hdrs) as client:
            resp = client.get(url, params=params)
            resp.raise_for_status()
            if not resp.text.strip():
                return None
            return resp.json()
    except Exception as e:
        logger.warning("fetch failed %s: %s", url, e)
        return None


def _parse_qq_article_date(article_id: str) -> str | None:
    m = re.match(r"(\d{4})(\d{2})(\d{2})", article_id or "")
    if not m:
        return None
    y, mo, d = m.groups()
    try:
        return datetime(int(y), int(mo), int(d)).strftime("%Y-%m-%d")
    except ValueError:
        return None


def _tokenize(text: str) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    parts = re.split(r"[\s,，、/|+]+", text)
    out: list[str] = []
    for p in parts:
        p = p.strip()
        if len(p) >= 2:
            out.append(p)
    return out


def _is_broad_query(query: str) -> bool:
    q = (query or "").strip()
    if not q or len(q) <= 8:
        return True
    hints = ("舆情", "热点", "监测", "预警", "同城", "最新", "今日", "24小时")
    return any(h in q for h in hints)


def _matches_profile_city(text: str, profile: dict[str, Any], url: str = "") -> bool:
    blob = f"{text} {url}".lower()
    for alias in profile.get("aliases") or []:
        if alias and alias.lower() in blob:
            return True
    province = profile.get("province") or ""
    if province and province in text:
        return True
    return False


def _matches_query(text: str, query: str, profile: dict[str, Any], *, from_local_feed: bool = False) -> bool:
    blob = (text or "").strip()
    if not blob:
        return False
    if _is_broad_query(query):
        if from_local_feed:
            return True
        return _matches_profile_city(blob, profile)
    tokens = _tokenize(query)
    if any(t in blob for t in tokens):
        return True
    if from_local_feed and _matches_profile_city(blob, profile):
        return True
    return False


def _matches_social_portal_query(text: str, query: str, profile: dict[str, Any]) -> bool:
    """微博门户热榜：宽泛监测时取热榜条目，具体主题时再按关键词过滤。"""
    if _is_broad_query(query):
        return True
    return _matches_query(text, query, profile)


def _qq_portal_url(profile: dict[str, Any]) -> str:
    ds = profile.get("direct_sources") or {}
    return str(ds.get("qq_news_portal") or f"https://news.qq.com/d/{profile.get('code', 'chengdu')}")


def _weibo_portal_url(profile: dict[str, Any]) -> str:
    ds = profile.get("direct_sources") or {}
    return str(ds.get("weibo_city") or "https://weibo.com/chengdu")


def fetch_qq_chengdu_feed(
    query: str,
    profile: dict[str, Any],
    hours: int = 24,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """腾讯新闻成都频道（news.qq.com/d/chengdu）公开 API。"""
    target = max(1, min(50, int(limit or _DEFAULT_DIRECT_LIMIT)))
    meta: dict[str, Any] = {
        "source": "qq_chengdu_portal",
        "portal_url": _qq_portal_url(profile),
        "status": "disabled",
        "engines": [],
    }
    if not _ENABLE_QQ:
        meta["status"] = "disabled_by_env"
        return [], meta

    portal = meta["portal_url"]
    if not _portal_entry_allowed("qq_chengdu"):
        meta["status"] = "robots_disallow"
        return [], meta

    adcode = str(profile.get("adcode") or "510100")
    newslist: list[dict] = []
    offset = 0
    page_size = max(25, target + 5)
    has_more = True
    while len(newslist) < target + 10 and has_more and offset < 120:
        payload = _http_get_json(
            _QQ_API,
            params={"local_id": adcode, "offset": offset, "page_size": page_size},
            headers={"Referer": portal},
            portal_key="qq_chengdu",
        )
        if not isinstance(payload, dict):
            if offset == 0:
                meta["status"] = "fetch_failed"
                return [], meta
            break
        batch: list[dict] = []
        has_more = False
        for block in payload.get("idlist") or []:
            if not isinstance(block, dict):
                continue
            batch.extend(block.get("newslist") or [])
            if int(block.get("has_more") or 0):
                has_more = True
        if not batch:
            break
        newslist.extend(batch)
        if not has_more or len(batch) < page_size:
            break
        offset += page_size

    hits: list[dict[str, Any]] = []
    for item in newslist:
        if not isinstance(item, dict):
            continue
        if str(item.get("articletype") or "") in _SKIP_QQ_TYPES:
            continue
        title = str(item.get("title") or item.get("longtitle") or "").strip()
        url = str(item.get("url") or item.get("surl") or "").strip()
        if not title or len(title) < 4:
            continue
        if not _matches_query(title, query, profile, from_local_feed=True):
            continue
        pub = _parse_qq_article_date(str(item.get("id") or ""))
        snippet = str(item.get("intro") or item.get("abstract") or "")[:400]
        hits.append({
            "title": title,
            "url": url or f"https://view.inews.qq.com/a/{item.get('id', '')}",
            "snippet": snippet,
            "published_at": pub,
            "search_engine": "qq_chengdu_portal",
        })
        if len(hits) >= target:
            break

    meta["status"] = "ok" if hits else "empty"
    meta["engines"] = ["qq_chengdu_portal"] if hits else []
    meta["raw_count"] = len(newslist)
    meta["matched_count"] = len(hits)
    meta["target_limit"] = target
    return hits[:target], meta


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def _fetch_weibo_m_search(query: str, city: str, limit: int) -> list[dict[str, Any]]:
    cookie = (os.getenv("OPINION_WEIBO_COOKIE") or "").strip()
    if not cookie:
        return []
    keyword = f"{city} {query}".strip()
    containerid = f"100103type=1&q={keyword}"
    params = {
        "containerid": containerid,
        "page_type": "searchall",
        "page": 1,
    }
    headers = {
        "Referer": "https://m.weibo.cn/",
        "X-Requested-With": "XMLHttpRequest",
        "Cookie": cookie,
        "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15",
    }
    if not _robots_allowed(_WEIBO_M_SEARCH, portal_key="weibo_chengdu"):
        return []
    try:
        _rate_wait("m.weibo.cn")
        with httpx.Client(timeout=20, follow_redirects=True) as client:
            resp = client.get(_WEIBO_M_SEARCH, params=params, headers=headers)
            if resp.status_code != 200:
                return []
            data = resp.json()
    except Exception as e:
        logger.debug("weibo m-search skip: %s", e)
        return []

    if not isinstance(data, dict) or data.get("ok") != 1:
        return []

    hits: list[dict[str, Any]] = []
    cards = (data.get("data") or {}).get("cards") or []
    for card in cards:
        mblog = (card or {}).get("mblog") if isinstance(card, dict) else None
        if not isinstance(mblog, dict):
            continue
        text = _strip_html(str(mblog.get("text") or ""))
        if len(text) < 4:
            continue
        mid = str(mblog.get("id") or mblog.get("mid") or "")
        user = (mblog.get("user") or {}) if isinstance(mblog.get("user"), dict) else {}
        screen = str(user.get("screen_name") or "微博用户")
        title = text[:120] if len(text) > 120 else text
        url = f"https://weibo.com/{user.get('id', '')}/{mid}" if mid else _weibo_portal_url({"code": "chengdu"})
        created = str(mblog.get("created_at") or "")
        hits.append({
            "title": f"@{screen}: {title}",
            "url": url,
            "snippet": text[:400],
            "published_at": created,
            "search_engine": "weibo_m_search",
        })
        if len(hits) >= limit:
            break
    return hits


def fetch_weibo_chengdu_feed(
    query: str,
    profile: dict[str, Any],
    hours: int = 24,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """微博成都同城（weibo.com/chengdu）公开热榜 + 可选 Cookie 搜索。"""
    target = max(1, min(50, int(limit or _DEFAULT_DIRECT_LIMIT)))
    meta: dict[str, Any] = {
        "source": "weibo_chengdu_portal",
        "portal_url": _weibo_portal_url(profile),
        "status": "disabled",
        "engines": [],
    }
    if not _ENABLE_WEIBO:
        meta["status"] = "disabled_by_env"
        return [], meta

    portal = meta["portal_url"]
    if not _portal_entry_allowed("weibo_chengdu"):
        meta["status"] = "robots_disallow"
        return [], meta

    headers = {"Referer": portal}
    hits: list[dict[str, Any]] = []
    engines: set[str] = set()

    hot = _http_get_json(_WEIBO_HOT, headers=headers, portal_key="weibo_chengdu")
    if isinstance(hot, dict):
        for band in (hot.get("data") or {}).get("band_list") or []:
            if not isinstance(band, dict):
                continue
            word = str(band.get("word") or band.get("note") or "").strip()
            if not word or not _matches_social_portal_query(word, query, profile):
                continue
            scheme = str(band.get("word_scheme") or word)
            q = urllib.parse.quote(scheme.strip("#") or word)
            hits.append({
                "title": word,
                "url": f"https://s.weibo.com/weibo?q={q}&Refer=top",
                "snippet": str(band.get("note") or band.get("category") or "微博热搜")[:400],
                "search_engine": "weibo_hot_band",
            })
            engines.add("weibo_hot_band")
            if len(hits) >= target:
                break

    if len(hits) < target:
        topic = _http_get_json(_WEIBO_TOPIC, headers=headers, portal_key="weibo_chengdu")
        if isinstance(topic, dict):
            for row in (topic.get("data") or {}).get("statuses") or []:
                if not isinstance(row, dict):
                    continue
                word = str(row.get("topic") or row.get("summary") or "").strip()
                if not word or not _matches_social_portal_query(word, query, profile):
                    continue
                q = urllib.parse.quote(word)
                mention = row.get("mention")
                snippet = f"讨论量 {mention}" if mention else "微博话题榜"
                hits.append({
                    "title": word,
                    "url": f"https://s.weibo.com/weibo?q={q}&Refer=top",
                    "snippet": snippet[:400],
                    "search_engine": "weibo_topic_band",
                })
                engines.add("weibo_topic_band")
                if len(hits) >= target:
                    break

    if len(hits) < target:
        m_hits = _fetch_weibo_m_search(query, profile.get("name") or "成都", target - len(hits))
        if m_hits:
            hits.extend(m_hits)
            engines.add("weibo_m_search")

    # 去重
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for h in hits:
        key = h["title"][:40]
        if key in seen:
            continue
        seen.add(key)
        deduped.append(h)

    meta["status"] = "ok" if deduped else "empty"
    meta["engines"] = sorted(engines)
    meta["matched_count"] = len(deduped)
    meta["target_limit"] = target
    meta["cookie_search"] = bool(os.getenv("OPINION_WEIBO_COOKIE"))
    return deduped[:target], meta


def _weibo_topic_url(word: str, word_scheme: str = "") -> str:
    scheme = (word_scheme or word or "").strip()
    q = urllib.parse.quote(scheme.strip("#") or word)
    return f"https://s.weibo.com/weibo?q={q}&Refer=top"


def fetch_weibo_realtime_hot(
    query: str,
    profile: dict[str, Any],
    hours: int = 24,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """微博实时热搜榜（门户 https://s.weibo.com/top/summary?cate=realtimehot）。

    合规要点：
    - 先校验 robots / 门户入口；仅请求页面同源公开 JSON（ajax/side/hotSearch）
    - 遵守 Crawl-delay（OPINION_CRAWL_MIN_INTERVAL，默认 ≥1.2s）
    - 不登录、不抓评论全文；仅标题/热度/公开检索 URL
    """
    _ = hours  # 热搜为实时榜，时间窗用于上游标注
    target = max(1, min(50, int(limit or _DEFAULT_DIRECT_LIMIT)))
    meta: dict[str, Any] = {
        "source": "weibo_realtime_hot",
        "portal_url": _WEIBO_REALTIME_PORTAL,
        "status": "disabled",
        "engines": [],
        "compliance": {
            "robots_checked": True,
            "crawl_delay_sec": _MIN_INTERVAL,
            "login_required": False,
            "fields": ["title", "heat", "public_url"],
        },
    }
    if not (_ENABLE_WEIBO and _ENABLE_WEIBO_HOT):
        meta["status"] = "disabled_by_env"
        return [], meta

    if not _portal_entry_allowed("weibo_realtime_hot"):
        meta["status"] = "robots_disallow"
        return [], meta

    headers = {
        "Referer": _WEIBO_REALTIME_PORTAL,
        "Accept": "application/json, text/plain, */*",
    }
    payload = _http_get_json(
        _WEIBO_HOT_SEARCH,
        headers=headers,
        portal_key="weibo_realtime_hot",
    )
    # 兜底：同门户常用的 hot_band 接口
    if not isinstance(payload, dict) or not ((payload.get("data") or {}).get("realtime")):
        band = _http_get_json(
            _WEIBO_HOT,
            headers=headers,
            portal_key="weibo_realtime_hot",
        )
        if isinstance(band, dict):
            payload = {
                "ok": 1,
                "data": {
                    "realtime": (band.get("data") or {}).get("band_list") or [],
                    "hotgov": (band.get("data") or {}).get("hotgov"),
                },
            }

    if not isinstance(payload, dict):
        meta["status"] = "fetch_failed"
        return [], meta

    data = payload.get("data") or {}
    rows: list[dict] = []
    if isinstance(data.get("hotgov"), dict):
        rows.append(data["hotgov"])
    for item in data.get("hotgovs") or []:
        if isinstance(item, dict):
            rows.append(item)
    for item in data.get("realtime") or []:
        if isinstance(item, dict):
            rows.append(item)

    hits: list[dict[str, Any]] = []
    seen: set[str] = set()
    for band in rows:
        word = str(band.get("word") or band.get("note") or band.get("name") or "").strip()
        word = word.strip("#")
        if not word or len(word) < 2:
            continue
        if not _matches_social_portal_query(word, query, profile):
            continue
        key = word[:40]
        if key in seen:
            continue
        seen.add(key)
        scheme = str(band.get("word_scheme") or word)
        heat = band.get("num") or band.get("raw_hot") or band.get("rank")
        label = str(band.get("label_name") or band.get("icon_desc") or band.get("small_icon_desc") or "").strip()
        pos = band.get("realpos") or band.get("rank") or band.get("pos")
        snippet_parts = ["微博实时热搜"]
        if pos is not None:
            snippet_parts.append(f"排名 {pos}")
        if heat is not None:
            snippet_parts.append(f"热度 {heat}")
        if label:
            snippet_parts.append(label)
        hits.append({
            "title": word,
            "url": _weibo_topic_url(word, scheme),
            "snippet": " · ".join(snippet_parts)[:400],
            "published_at": datetime.now().strftime("%Y-%m-%d"),
            "search_engine": "weibo_realtime_hot",
            "heat_hint": heat,
            "rank": pos,
        })
        if len(hits) >= target:
            break

    meta["status"] = "ok" if hits else "empty"
    meta["engines"] = ["weibo_realtime_hot"] if hits else []
    meta["raw_count"] = len(rows)
    meta["matched_count"] = len(hits)
    meta["target_limit"] = target
    return hits, meta


# ─── 本地媒体 / 政务门户 HTML 列表（公开首页链） ─────────────

_DEFAULT_LOCAL_MEDIA: list[dict[str, Any]] = [
    {
        "id": "thecover",
        "name": "封面新闻",
        "list_url": "https://www.thecover.cn/",
        "link_pattern": r"/news/",
        "engine": "local_thecover",
    },
    {
        "id": "scol_cbgc",
        "name": "川观新闻",
        "list_url": "https://cbgc.scol.com.cn/",
        "link_pattern": r"/news/\d+",
        "engine": "local_scol",
    },
    {
        "id": "scol_sichuan",
        "name": "四川在线",
        "list_url": "https://sichuan.scol.com.cn/",
        "link_pattern": r"\.shtml|/scnews/|/news/",
        "engine": "local_sichuan_scol",
    },
]

_DEFAULT_GOV_PORTALS: list[dict[str, Any]] = [
    {
        "id": "yjt_sc",
        "name": "四川省应急管理厅",
        "list_url": "https://yjt.sc.gov.cn/",
        "link_pattern": r"\.shtml|/content|/sc/",
        "engine": "gov_yjt_sc",
    },
    {
        "id": "sc_gov",
        "name": "四川省人民政府",
        "list_url": "https://www.sc.gov.cn/",
        "link_pattern": r"\.shtml",
        "engine": "gov_sc_gov",
    },
]


def _http_get_html(url: str) -> str | None:
    parsed = urllib.parse.urlparse(url)
    host = parsed.netloc.lower()
    if not _robots_allowed(url):
        logger.info("robots disallow html: %s", url)
        return None
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    }
    try:
        _rate_wait(host)
        with httpx.Client(timeout=18, follow_redirects=True, headers=headers) as client:
            resp = client.get(url)
            if resp.status_code >= 400:
                return None
            return resp.text
    except Exception as e:
        logger.warning("html fetch failed %s: %s", url, e)
        return None


def _extract_list_links(
    html: str,
    list_url: str,
    link_pattern: str,
    limit: int = 20,
) -> list[dict[str, str]]:
    try:
        from bs4 import BeautifulSoup
    except ImportError:
        logger.warning("BeautifulSoup missing; skip html portal parse")
        return []
    soup = BeautifulSoup(html or "", "html.parser")
    pat = re.compile(link_pattern)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        title = re.sub(r"\s+", " ", (a.get_text() or "").strip())
        href = str(a.get("href") or "").strip()
        if len(title) < 10 or not href:
            continue
        if href.startswith(("javascript:", "mailto:", "#")):
            continue
        if not pat.search(href):
            continue
        full = urllib.parse.urljoin(list_url, href)
        key = title[:40]
        if key in seen:
            continue
        seen.add(key)
        out.append({"title": title[:200], "url": full, "snippet": title[:400]})
        if len(out) >= limit:
            break
    return out


def _portal_configs(profile: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    ds = profile.get("direct_sources") or {}
    if kind == "local_media":
        custom = ds.get("local_media_portals") or profile.get("local_media_portals")
        return list(custom) if custom else list(_DEFAULT_LOCAL_MEDIA)
    custom = ds.get("gov_portals") or profile.get("gov_portals")
    return list(custom) if custom else list(_DEFAULT_GOV_PORTALS)


def _fetch_configured_portals(
    query: str,
    profile: dict[str, Any],
    *,
    kind: str,
    limit: int,
    from_local_feed: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    portals = _portal_configs(profile, kind)
    meta: dict[str, Any] = {
        "source": f"{kind}_portals",
        "status": "disabled",
        "engines": [],
        "portals": {},
    }
    enabled = _ENABLE_LOCAL_MEDIA if kind == "local_media" else _ENABLE_GOV_PORTALS
    if not enabled:
        meta["status"] = "disabled_by_env"
        return [], meta

    per_portal = max(3, (limit + max(1, len(portals)) - 1) // max(1, len(portals)))
    hits: list[dict[str, Any]] = []
    engines: set[str] = set()
    for cfg in portals:
        if not isinstance(cfg, dict):
            continue
        pid = str(cfg.get("id") or cfg.get("name") or "portal")
        name = str(cfg.get("name") or pid)
        list_url = str(cfg.get("list_url") or "").strip()
        pattern = str(cfg.get("link_pattern") or r"/news/|\.shtml|\.html")
        engine = str(cfg.get("engine") or f"{kind}_{pid}")
        pmeta: dict[str, Any] = {"name": name, "list_url": list_url, "status": "skip"}
        if not list_url:
            meta["portals"][pid] = pmeta
            continue
        html = _http_get_html(list_url)
        if not html:
            pmeta["status"] = "fetch_failed"
            meta["portals"][pid] = pmeta
            continue
        rows = _extract_list_links(html, list_url, pattern, limit=per_portal + 8)
        matched_n = 0
        for row in rows:
            title = row["title"]
            if not _matches_query(title, query, profile, from_local_feed=from_local_feed):
                # 政务门户：宽泛问句也收官方通报标题；否则要求城市/主题命中
                if kind == "gov" and _is_broad_query(query):
                    pass
                elif kind == "local_media" and _matches_profile_city(title, profile, row.get("url", "")):
                    pass
                else:
                    continue
            hits.append({
                "title": title,
                "url": row["url"],
                "snippet": f"{name} · {row.get('snippet') or title}"[:400],
                "published_at": datetime.now().strftime("%Y-%m-%d"),
                "search_engine": engine,
                "portal_name": name,
            })
            engines.add(engine)
            matched_n += 1
            if matched_n >= per_portal:
                break
        pmeta["status"] = "ok" if matched_n else "empty"
        pmeta["matched"] = matched_n
        pmeta["raw"] = len(rows)
        meta["portals"][pid] = pmeta
        if len(hits) >= limit:
            break

    # 去重
    seen: set[str] = set()
    deduped: list[dict[str, Any]] = []
    for h in hits:
        key = h["title"][:40]
        if key in seen:
            continue
        seen.add(key)
        deduped.append(h)

    meta["status"] = "ok" if deduped else "empty"
    meta["engines"] = sorted(engines)
    meta["matched_count"] = len(deduped)
    meta["target_limit"] = limit
    return deduped[:limit], meta


def fetch_local_media_feeds(
    query: str,
    profile: dict[str, Any],
    hours: int = 24,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """本地媒体 L0：封面新闻 / 川观 / 四川在线等公开首页列表。"""
    _ = hours
    target = max(1, min(50, int(limit or _DEFAULT_DIRECT_LIMIT)))
    return _fetch_configured_portals(
        query, profile, kind="local_media", limit=target, from_local_feed=True,
    )


def fetch_gov_portal_feeds(
    query: str,
    profile: dict[str, Any],
    hours: int = 48,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """政务固定入口 L0：省应急厅 / 省政府等公开首页与要闻列表。"""
    _ = hours
    target = max(1, min(50, int(limit or _DEFAULT_DIRECT_LIMIT)))
    return _fetch_configured_portals(
        query, profile, kind="gov", limit=target, from_local_feed=False,
    )


def social_channel_health() -> dict[str, Any]:
    """社交三通道可用性快检（不抛异常）。"""
    xhs_base = (os.getenv("FASTAPI_BASE_URL") or "http://127.0.0.1:8000").rstrip("/")
    health: dict[str, Any] = {
        "weibo_hot": _ENABLE_WEIBO and _ENABLE_WEIBO_HOT,
        "weibo_city": _ENABLE_WEIBO,
        "weibo_cookie": bool((os.getenv("OPINION_WEIBO_COOKIE") or "").strip()),
        "social_media_env": os.getenv("OPINION_USE_SOCIAL_MEDIA", "true"),
        "xhs_server": xhs_base,
        "xhs_server_up": False,
        "hints": [],
    }
    try:
        with httpx.Client(timeout=3) as client:
            r = client.get(f"{xhs_base}/docs")
            health["xhs_server_up"] = r.status_code < 500
    except Exception:
        health["xhs_server_up"] = False
    if not health["weibo_cookie"]:
        health["hints"].append("配置 OPINION_WEIBO_COOKIE 可启用微博同城 m.weibo 搜索")
    if not health["xhs_server_up"]:
        health["hints"].append(
            f"启动 xhs-server（{xhs_base}）可提升小红书命中；未启动时走搜索引擎兜底"
        )
    return health
