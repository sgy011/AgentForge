# -*- coding: utf-8 -*-
"""专栏个性化订阅：公众号（仅 we-mp-rss）+ RSS。

每人独立订阅与时间线；正文默认外链阅读，本地只存标题/摘要/链接。
公众号文章只经由自建 WeRSS（rachelos/we-mp-rss）定时采集后的 RSS/API 提供。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urljoin, urlparse
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
_USER_AGENT = (
    "Mozilla/5.0 (compatible; AgentForge-WikiSub/1.0; +local; research)"
)
SOURCE_WECHAT = "wechat"
SOURCE_RSS = "rss"
SOURCE_DIGEST = "digest"
DAILY_AI_FEED = "builtin:daily-ai"
ALLOWED_SOURCES = (SOURCE_WECHAT, SOURCE_RSS, SOURCE_DIGEST)
MAX_SUBS_PER_USER = int(os.getenv("WIKI_SUB_MAX_PER_USER") or "20")
FETCH_COOLDOWN_SEC = int(os.getenv("WIKI_SUB_FETCH_COOLDOWN") or "1800")  # 30min
WECHAT_MAX_PER_FETCH = int(os.getenv("WIKI_SUB_WECHAT_LIMIT") or "12")

# 专栏推荐 RSS：公开官网/博客 feed（无需 WeRSS 扫码）。
# tags 对齐社区兴趣类目，用于个性化 Top5。
CURATED_RSS_FEEDS: List[Dict[str, Any]] = [
    {
        "name": "今日 AI 动态",
        "feed_url": DAILY_AI_FEED,
        "blurb": "仅收录当日要闻中与人工智能相关的条目（含 Tavily 深度搜索），不拉取公众号全部文章",
        "tags": ["大模型与AIGC", "机器学习", "其他"],
        "source_type": SOURCE_DIGEST,
    },
    {
        "name": "量子位",
        "feed_url": "https://www.qbitai.com/feed",
        "blurb": "AI 产业与研究快讯（同名公众号）",
        "tags": ["大模型与AIGC", "深度学习", "机器学习"],
    },
    {
        "name": "新智元",
        "feed_url": "https://www.aiera.com.cn/feed",
        "blurb": "AI 前沿资讯（同名公众号 / aiera）",
        "tags": ["大模型与AIGC", "深度学习", "机器学习"],
    },
    {
        "name": "机器之心",
        "feed_url": "https://wechat2rss.xlab.app/feed/51e92aad2728acdd1fda7314be32b16639353001.xml",
        "blurb": "人工智能专业媒体（公众号）",
        "tags": ["大模型与AIGC", "机器学习", "深度学习"],
    },
    {
        "name": "阮一峰的网络日志",
        "feed_url": "https://www.ruanyifeng.com/blog/atom.xml",
        "blurb": "编程与科技周刊（学习向，可作教程类订阅）",
        "tags": ["实训交流", "其他"],
    },
    {
        "name": "雷峰网",
        "feed_url": "https://www.leiphone.com/feed",
        "blurb": "智能硬件与 AI 产业报道",
        "tags": ["大模型与AIGC", "其他"],
    },
    {
        "name": "InfoQ 中文",
        "feed_url": "https://www.infoq.cn/feed",
        "blurb": "软件架构与工程实践",
        "tags": ["实训交流", "其他"],
    },
    {
        "name": "IT之家",
        "feed_url": "https://www.ithome.com/rss/",
        "blurb": "数码与科技资讯",
        "tags": ["其他", "实训交流"],
    },
    {
        "name": "开源中国",
        "feed_url": "https://www.oschina.net/news/rss",
        "blurb": "开源软件与开发者资讯",
        "tags": ["实训交流", "其他"],
    },
    {
        "name": "博客园",
        "feed_url": "https://www.cnblogs.com/rss",
        "blurb": "中文技术博客园精选",
        "tags": ["实训交流", "其他"],
    },
    {
        "name": "Hugging Face Blog",
        "feed_url": "https://huggingface.co/blog/feed.xml",
        "blurb": "开源模型、工具与教程",
        "tags": ["大模型与AIGC", "实训交流", "自然语言处理"],
    },
    {
        "name": "Google DeepMind",
        "feed_url": "https://deepmind.google/blog/rss.xml",
        "blurb": "DeepMind 研究博客",
        "tags": ["深度学习", "强化学习", "机器学习"],
    },
    {
        "name": "Google Research",
        "feed_url": "https://research.google/blog/rss/",
        "blurb": "谷歌研究院博客",
        "tags": ["机器学习", "深度学习", "计算机视觉"],
    },
    {
        "name": "Berkeley BAIR",
        "feed_url": "https://bair.berkeley.edu/blog/feed.xml",
        "blurb": "伯克利人工智能研究博客",
        "tags": ["强化学习", "机器学习", "深度学习"],
    },
    {
        "name": "OpenAI",
        "feed_url": "https://openai.com/blog/rss.xml",
        "blurb": "OpenAI 官方博客",
        "tags": ["大模型与AIGC", "自然语言处理"],
    },
    {
        "name": "Meta AI",
        "feed_url": "https://ai.meta.com/blog/rss/",
        "blurb": "Meta AI 研究与产品动态",
        "tags": ["大模型与AIGC", "计算机视觉", "自然语言处理"],
    },
    {
        "name": "Microsoft Research",
        "feed_url": "https://www.microsoft.com/en-us/research/feed/",
        "blurb": "微软研究院博客",
        "tags": ["机器学习", "自然语言处理", "知识图谱"],
    },
    {
        "name": "Solidot",
        "feed_url": "https://www.solidot.org/index.rss",
        "blurb": "科技资讯聚合",
        "tags": ["其他", "实训交流"],
    },
    {
        "name": "少数派",
        "feed_url": "https://sspai.com/feed",
        "blurb": "效率工具与数字生活",
        "tags": ["实训交流", "其他"],
    },
]


def curated_rss_catalog() -> List[Dict[str, Any]]:
    """返回推荐 RSS 列表（供首页一键订阅）。"""
    out: List[Dict[str, Any]] = []
    seen = set()
    for row in CURATED_RSS_FEEDS:
        url = (row.get("feed_url") or "").strip()
        name = (row.get("name") or "").strip()
        if not url or not name or url in seen:
            continue
        seen.add(url)
        tags = [str(t).strip() for t in (row.get("tags") or []) if str(t).strip()]
        out.append(
            {
                "name": name,
                "feed_url": url,
                "blurb": (row.get("blurb") or "").strip(),
                "source_type": (row.get("source_type") or SOURCE_RSS),
                "tags": tags,
            }
        )
    return out


def curated_rss_url_set() -> set:
    return {str(x.get("feed_url") or "").strip() for x in curated_rss_catalog() if x.get("feed_url")}


def _user_interest_prefs(user_id: Optional[int]) -> Dict[str, float]:
    if not user_id:
        return {}
    try:
        from services.ai_news_rank import blended_community_prefs

        return dict(blended_community_prefs(int(user_id)) or {})
    except Exception as e:
        logger.warning("interest prefs: %s", e)
        return {}


def _score_feed_for_prefs(feed: Dict[str, Any], prefs: Dict[str, float]) -> float:
    if not prefs:
        return 0.0
    tags = {str(t) for t in (feed.get("tags") or [])}
    blob = f"{feed.get('name') or ''} {feed.get('blurb') or ''} {' '.join(tags)}".lower()
    score = 0.0
    for cat, w in prefs.items():
        ww = float(w or 0)
        if ww <= 0:
            continue
        if cat in tags:
            score += ww * 2.2
        elif cat and cat.lower() in blob:
            score += ww * 0.8
    return score


def recommend_rss_for_user(
    user_id: Optional[int],
    *,
    limit: int = 5,
    subscribed_urls: Optional[set] = None,
) -> Dict[str, Any]:
    """按社区兴趣偏好推荐最多 limit 个 RSS（默认 5）。"""
    lim = max(1, min(int(limit or 5), 12))
    prefs = _user_interest_prefs(user_id)
    pref_cats = sorted(prefs.keys(), key=lambda k: -prefs[k])[:5]
    taken = set(subscribed_urls or set())
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for row in curated_rss_catalog():
        url = row["feed_url"]
        if url in taken:
            continue
        sc = _score_feed_for_prefs(row, prefs)
        scored.append((sc, row))
    scored.sort(key=lambda x: (-x[0], str(x[1].get("name") or "")))
    # 无兴趣信号时按目录顺序取前 lim 个
    if not prefs or all(sc <= 0 for sc, _ in scored):
        picks = [dict(r) for _sc, r in scored[:lim]]
        for p in picks:
            p["subscribed"] = False
            p["reason"] = "精选推荐"
        return {
            "items": picks,
            "pref_cats": pref_cats,
            "personalized": False,
        }
    picks = []
    for sc, row in scored[:lim]:
        item = dict(row)
        item["subscribed"] = False
        item["score"] = round(float(sc), 4)
        hit = [t for t in (row.get("tags") or []) if t in prefs]
        item["reason"] = ("匹配兴趣：" + "、".join(hit[:3])) if hit else "综合推荐"
        picks.append(item)
    return {"items": picks, "pref_cats": pref_cats, "personalized": True}


def _subscription_sets(user_id: Optional[int]) -> Tuple[set, set]:
    subscribed_urls: set = set()
    subscribed_wechat: set = set()
    if not user_id:
        return subscribed_urls, subscribed_wechat
    try:
        for s in (list_subscriptions(int(user_id)).get("subscriptions") or []):
            st = (s.get("source_type") or "").strip()
            if st == SOURCE_RSS:
                cfg = s.get("config") if isinstance(s.get("config"), dict) else {}
                u = str((cfg or {}).get("feed_url") or "").strip()
                if u:
                    subscribed_urls.add(u)
            elif st == SOURCE_WECHAT:
                subscribed_wechat.add(_norm_key(str(s.get("name") or "")))
    except Exception:
        pass
    return subscribed_urls, subscribed_wechat


def list_supported_sources(
    user_id: Optional[int] = None,
    *,
    include_wechat: bool = True,
    limit_wechat: int = 40,
) -> Dict[str, Any]:
    """平台支持的全部可订阅源：精选 RSS 目录 + WeRSS 已收录公众号。"""
    subscribed_urls, subscribed_wechat = _subscription_sets(user_id)
    items: List[Dict[str, Any]] = []
    for row in curated_rss_catalog():
        items.append(
            {
                "source_type": SOURCE_RSS,
                "name": row["name"],
                "feed_url": row["feed_url"],
                "blurb": row.get("blurb") or "",
                "tags": list(row.get("tags") or []),
                "exists": True,
                "subscribable": True,
                "subscribed": row["feed_url"] in subscribed_urls,
                "backend": "catalog",
            }
        )
    wechat_n = 0
    if include_wechat and wemprss_configured():
        try:
            for mp in list_wemprss_mps(kw="", limit=max(1, min(int(limit_wechat), 100))):
                name = (mp.get("mp_name") or "").strip()
                if not name:
                    continue
                items.append(
                    {
                        "source_type": SOURCE_WECHAT,
                        "name": name,
                        "feed_url": mp.get("feed_url") or "",
                        "blurb": "平台已收录的公众号",
                        "tags": ["公众号"],
                        "exists": True,
                        "subscribable": True,
                        "subscribed": _norm_key(name) in subscribed_wechat,
                        "backend": "we-mp-rss",
                        "mp_id": str(mp.get("id") or ""),
                    }
                )
                wechat_n += 1
        except Exception as e:
            logger.warning("list supported wechat: %s", e)
    return {
        "ok": True,
        "items": items,
        "rss_count": len(curated_rss_catalog()),
        "wechat_count": wechat_n,
        "wechat_backend": "we-mp-rss" if wemprss_configured() else "unset",
    }


def search_sources(
    query: str,
    *,
    user_id: Optional[int] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """查找平台支持的订阅：空关键词返回全部目录；有关键词则筛选 RSS + WeRSS。"""
    q = (query or "").strip()
    # 空查询浏览目录时默认放宽；有关键词时默认 12
    if limit is None:
        lim = 80 if not q else 12
    else:
        lim = int(limit)
    lim = max(1, min(lim, 80))
    # 空查询 = 浏览平台支持的全部源
    if not q:
        all_src = list_supported_sources(user_id, include_wechat=True, limit_wechat=40)
        items = (all_src.get("items") or [])[:lim]
        return {
            "ok": True,
            "query": "",
            "exists": bool(items),
            "results": items,
            "browse": True,
            "wechat_backend": all_src.get("wechat_backend") or "unset",
            "empty_hint": "" if items else "暂无平台支持的订阅源。",
        }
    q_low = q.lower()
    subscribed_urls, subscribed_wechat = _subscription_sets(user_id)

    results: List[Dict[str, Any]] = []
    for row in curated_rss_catalog():
        blob = f"{row.get('name')} {row.get('blurb')} {' '.join(row.get('tags') or [])}".lower()
        if q_low not in blob and q_low not in (row.get("feed_url") or "").lower():
            continue
        results.append(
            {
                "source_type": SOURCE_RSS,
                "name": row["name"],
                "feed_url": row["feed_url"],
                "blurb": row.get("blurb") or "",
                "exists": True,
                "subscribable": True,
                "subscribed": row["feed_url"] in subscribed_urls,
                "backend": "catalog",
            }
        )
        if len(results) >= lim:
            break

    wechat_hits: List[Dict[str, Any]] = []
    if wemprss_configured() and len(results) < lim:
        try:
            exact = resolve_wemprss_mp(q)
            cands = [exact] if exact else []
            if not cands:
                cands = list_wemprss_mps(kw=q, limit=min(20, lim))
            seen_ids = set()
            for mp in cands:
                if not mp:
                    continue
                mid = str(mp.get("id") or "")
                if mid and mid in seen_ids:
                    continue
                if mid:
                    seen_ids.add(mid)
                name = (mp.get("mp_name") or "").strip()
                if not name:
                    continue
                wechat_hits.append(
                    {
                        "source_type": SOURCE_WECHAT,
                        "name": name,
                        "feed_url": mp.get("feed_url") or "",
                        "blurb": "平台已收录的公众号",
                        "exists": True,
                        "subscribable": True,
                        "subscribed": _norm_key(name) in subscribed_wechat,
                        "backend": "we-mp-rss",
                        "mp_id": mid,
                    }
                )
                if len(results) + len(wechat_hits) >= lim:
                    break
        except Exception as e:
            logger.warning("search wechat: %s", e)

    results.extend(wechat_hits)
    exists = bool(results)
    return {
        "ok": True,
        "query": q,
        "exists": exists,
        "results": results[:lim],
        "browse": False,
        "wechat_backend": "we-mp-rss" if wemprss_configured() else "unset",
        "empty_hint": (
            ""
            if exists
            else (
                "平台未收录该源。"
                + (
                    "可换关键词，或确认该公众号是否已在平台 WeRSS 中添加。"
                    if wemprss_configured()
                    else "当前可搜索精选 RSS；公众号需先配置 WeRSS。"
                )
            )
        ),
    }


def wemprss_base() -> str:
    """WeRSS 服务根地址，如 http://127.0.0.1:8001；空则未启用。"""
    return (
        os.getenv("WE_MP_RSS_BASE")
        or os.getenv("WIKI_SUB_WEMPRSS_BASE")
        or ""
    ).strip().rstrip("/")


def wemprss_configured() -> bool:
    return bool(wemprss_base())


def _wemprss_headers(*, accept: str = "application/json") -> Dict[str, str]:
    h = {
        "User-Agent": _USER_AGENT,
        "Accept": accept,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
    }
    ak = (os.getenv("WE_MP_RSS_AK") or os.getenv("WE_MP_RSS_ACCESS_KEY") or "").strip()
    sk = (os.getenv("WE_MP_RSS_SK") or os.getenv("WE_MP_RSS_SECRET_KEY") or "").strip()
    if ak and sk:
        h["Authorization"] = f"AK-SK {ak}:{sk}"
    return h


def _db_path() -> Path:
    try:
        from config import WORKSPACE

        root = Path(WORKSPACE)
    except Exception:
        root = Path(__file__).resolve().parent.parent / "workspace"
    root.mkdir(parents=True, exist_ok=True)
    return root / "wiki_subscriptions.db"


def _conn() -> sqlite3.Connection:
    con = sqlite3.connect(str(_db_path()), timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init_db() -> None:
    with _LOCK:
        con = _conn()
        try:
            con.executescript(
                """
                CREATE TABLE IF NOT EXISTS subscriptions (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  user_id INTEGER NOT NULL,
                  source_type TEXT NOT NULL,
                  name TEXT NOT NULL,
                  query_key TEXT NOT NULL,
                  config_json TEXT NOT NULL DEFAULT '{}',
                  enabled INTEGER NOT NULL DEFAULT 1,
                  created_at INTEGER NOT NULL,
                  last_fetch_at INTEGER NOT NULL DEFAULT 0,
                  last_error TEXT NOT NULL DEFAULT '',
                  UNIQUE(user_id, source_type, query_key)
                );
                CREATE TABLE IF NOT EXISTS feed_items (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  user_id INTEGER NOT NULL,
                  subscription_id INTEGER NOT NULL,
                  title TEXT NOT NULL,
                  url TEXT NOT NULL,
                  summary TEXT NOT NULL DEFAULT '',
                  account_name TEXT NOT NULL DEFAULT '',
                  published_at TEXT NOT NULL DEFAULT '',
                  fetched_at INTEGER NOT NULL,
                  dedupe_key TEXT NOT NULL,
                  UNIQUE(user_id, dedupe_key),
                  FOREIGN KEY(subscription_id) REFERENCES subscriptions(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_sub_user ON subscriptions(user_id);
                CREATE INDEX IF NOT EXISTS idx_feed_user_time ON feed_items(user_id, fetched_at DESC);
                """
            )
            con.commit()
        finally:
            con.close()


def _now() -> int:
    return int(time.time())


def _norm_key(text: str) -> str:
    s = re.sub(r"\s+", "", (text or "").strip().lower())
    return s[:120]


def _norm_account(text: str) -> str:
    """公众号名归一：去空白、常见后缀，便于严格比对。"""
    s = _norm_key(text)
    for suf in ("公众号", "官方公众号", "订阅号", "服务号", "官方"):
        if s.endswith(suf) and len(s) > len(suf) + 1:
            s = s[: -len(suf)]
    return s


def is_same_wechat_account(subscribed: str, article_account: str) -> bool:
    """是否为「对应公众号」：归一后全等（禁止关键词模糊兜底）。"""
    a = _norm_account(subscribed)
    b = _norm_account(article_account)
    return bool(a) and bool(b) and a == b


def _dedupe_key(url: str, title: str) -> str:
    u = (url or "").strip().lower()
    if u:
        try:
            p = urlparse(u)
            host = (p.netloc or "").lower().removeprefix("www.")
            path = (p.path or "").rstrip("/")
            q = p.query
            # 微信文链常带变化参数，尽量用 path + 关键 id
            m = re.search(r"[?&](__biz=[^&]+).*?(mid=\d+).*?(idx=\d+)", q)
            if m:
                return hashlib.sha1(f"{host}|{m.group(0)}".encode()).hexdigest()[:40]
            return hashlib.sha1(f"{host}{path}".encode()).hexdigest()[:40]
        except Exception:
            return hashlib.sha1(u.encode()).hexdigest()[:40]
    return hashlib.sha1((title or "").strip().encode()).hexdigest()[:40]


def _http_get(url: str, *, timeout: float = 25.0, accept: str = "text/html,*/*") -> bytes:
    req = Request(
        url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": accept,
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.5",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _strip_tags(html: str) -> str:
    t = re.sub(r"(?is)<script.*?>.*?</script>", " ", html or "")
    t = re.sub(r"(?is)<style.*?>.*?</style>", " ", t)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = unescape(t)
    return re.sub(r"\s+", " ", t).strip()


# ---------------------------------------------------------------------------
# WeChat via Sogou public search (best-effort)
# ---------------------------------------------------------------------------

def _parse_sogou_weixin_articles(html: str) -> List[Dict[str, str]]:
    """解析搜狗微信文章搜索结果页（结构偶发变更，失败则空列表）。"""
    out: List[Dict[str, str]] = []
    # 每条结果常见为 <li> ... <h3><a href="...">title</a></h3> ... account ... 
    blocks = re.findall(r"(?is)<li[^>]*>.*?</li>", html or "")
    for blk in blocks:
        if "txt-box" not in blk and "account" not in blk and "news-list" not in html:
            # 仍尝试解析含文章链的块
            if "mp.weixin.qq.com" not in blk and "weixin.qq.com" not in blk and "/link?url=" not in blk:
                continue
        am = re.search(
            r'(?is)<h3[^>]*>\s*<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
            blk,
        )
        if not am:
            am = re.search(
                r'(?is)<a[^>]+href=["\']([^"\']+)["\'][^>]*uigs=["\']article_title["\'][^>]*>(.*?)</a>',
                blk,
            )
        if not am:
            continue
        href = unescape(am.group(1).strip())
        title = _strip_tags(am.group(2))
        if not title or len(title) < 4:
            continue
        # 搜狗跳转链 → 尽量保留（打开时由浏览器跟随）
        if href.startswith("//"):
            href = "https:" + href
        elif href.startswith("/"):
            href = urljoin("https://weixin.sogou.com", href)
        summ_m = re.search(r'(?is)<p[^>]*class=["\'][^"\']*txt-info[^"\']*["\'][^>]*>(.*?)</p>', blk)
        summary = _strip_tags(summ_m.group(1)) if summ_m else ""
        acc_m = re.search(
            r'(?is)<a[^>]*class=["\'][^"\']*account[^"\']*["\'][^>]*>(.*?)</a>',
            blk,
        )
        if not acc_m:
            acc_m = re.search(r'(?is)account["\'][^>]*>(.*?)</a>', blk)
        account = _strip_tags(acc_m.group(1)) if acc_m else ""
        time_m = re.search(r'(?is)<span[^>]*class=["\'][^"\']*s2[^"\']*["\'][^>]*>(.*?)</span>', blk)
        published = _strip_tags(time_m.group(1)) if time_m else ""
        out.append(
            {
                "title": title[:300],
                "url": href[:2000],
                "summary": summary[:800],
                "account_name": account[:120],
                "published_at": published[:64],
            }
        )
    # 去重同 url/title
    seen = set()
    uniq: List[Dict[str, str]] = []
    for it in out:
        k = _dedupe_key(it["url"], it["title"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(it)
    return uniq


def _parse_sogou_account_names(html: str) -> List[str]:
    """解析搜狗 type=1 公众号搜索，得到候选正式名称。"""
    names: List[str] = []
    for m in re.finditer(
        r'(?is)<p[^>]*class=["\'][^"\']*tit[^"\']*["\'][^>]*>\s*<a[^>]+>(.*?)</a>',
        html or "",
    ):
        n = _strip_tags(m.group(1))
        if n and n not in names:
            names.append(n[:120])
    for m in re.finditer(
        r'(?is)<a[^>]+uigs=["\']account_name_\d+["\'][^>]*>(.*?)</a>',
        html or "",
    ):
        n = _strip_tags(m.group(1))
        if n and n not in names:
            names.append(n[:120])
    return names


def resolve_wechat_account_name(account_name: str) -> str:
    """用搜狗公众号搜索校准名称（取与输入严格匹配或首个高相似结果）。"""
    name = (account_name or "").strip()
    if not name:
        return ""
    try:
        url = "https://weixin.sogou.com/weixin?type=1&ie=utf8&query=" + quote(name)
        html = _http_get(url, timeout=22.0).decode("utf-8", errors="ignore")
        cands = _parse_sogou_account_names(html)
    except Exception as e:
        logger.info("resolve wechat account failed: %s", e)
        return name
    for c in cands:
        if is_same_wechat_account(name, c):
            return c
    # 输入过短时不盲目采用第一候选，避免订错号
    if cands and _norm_account(name) and _norm_account(name) in _norm_account(cands[0]):
        if is_same_wechat_account(name, cands[0]) or _norm_account(cands[0]) == _norm_account(name):
            return cands[0]
    return name


def _filter_by_account(items: List[Dict[str, str]], account_name: str) -> List[Dict[str, str]]:
    return [it for it in items if is_same_wechat_account(account_name, it.get("account_name") or "")]


def fetch_wechat_via_sogou(account_name: str, *, limit: int = WECHAT_MAX_PER_FETCH) -> List[Dict[str, str]]:
    """搜狗文章搜索 + 账号名严格过滤，只保留「对应公众号」的文章。"""
    name = (account_name or "").strip()
    if not name:
        return []
    canonical = resolve_wechat_account_name(name) or name
    # 用校准名与原名各搜若干页，再严格过滤
    queries = []
    for q in (canonical, name):
        q = (q or "").strip()
        if q and q not in queries:
            queries.append(q)
    collected: List[Dict[str, str]] = []
    seen = set()
    pages = max(1, min(int(os.getenv("WIKI_SUB_SOGOU_PAGES") or "3"), 5))
    for q in queries:
        for page in range(1, pages + 1):
            url = (
                "https://weixin.sogou.com/weixin?type=2&ie=utf8&query="
                + quote(q)
                + f"&page={page}"
            )
            try:
                html = _http_get(url, timeout=28.0).decode("utf-8", errors="ignore")
            except Exception as e:
                logger.warning("sogou page fetch failed q=%s page=%s: %s", q, page, e)
                break
            batch = _parse_sogou_weixin_articles(html)
            if not batch:
                break
            for it in batch:
                # 统一标成校准名，便于展示
                if is_same_wechat_account(canonical, it.get("account_name") or "") or is_same_wechat_account(
                    name, it.get("account_name") or ""
                ):
                    it = dict(it)
                    it["account_name"] = canonical
                    k = _dedupe_key(it["url"], it["title"])
                    if k in seen:
                        continue
                    seen.add(k)
                    collected.append(it)
            if len(collected) >= limit:
                break
            time.sleep(0.35)  # 礼貌间隔，降低封禁概率
        if len(collected) >= limit:
            break
    return collected[: max(1, min(limit, 30))]


# ---------------------------------------------------------------------------
# WeChat via we-mp-rss (WeRSS) — preferred for daily-updated MP feeds
# ---------------------------------------------------------------------------

def _wemprss_http_get(url: str, *, timeout: float = 28.0, accept: str = "application/json") -> bytes:
    req = Request(url, headers=_wemprss_headers(accept=accept))
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _wemprss_unwrap(payload: Any) -> Any:
    if isinstance(payload, dict) and "data" in payload and (
        payload.get("code") in (0, "0", None) or "list" in (payload.get("data") or {})
    ):
        return payload.get("data")
    return payload


def list_wemprss_mps(*, kw: str = "", limit: int = 50, offset: int = 0) -> List[Dict[str, str]]:
    """列出 WeRSS 已订阅公众号：GET /api/v1/wx/mps。"""
    base = wemprss_base()
    if not base:
        return []
    q = (
        f"{base}/api/v1/wx/mps?limit={max(1, min(int(limit), 100))}"
        f"&offset={max(0, int(offset))}"
    )
    if (kw or "").strip():
        q += "&kw=" + quote((kw or "").strip())
    raw = _wemprss_http_get(q, timeout=25.0)
    data = _wemprss_unwrap(json.loads(raw.decode("utf-8", errors="ignore") or "{}"))
    rows = []
    if isinstance(data, dict):
        rows = data.get("list") or data.get("items") or data.get("feeds") or []
    elif isinstance(data, list):
        rows = data
    out: List[Dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        mp_id = str(row.get("id") or row.get("mp_id") or "").strip()
        name = str(row.get("mp_name") or row.get("name") or row.get("title") or "").strip()
        if not mp_id or not name:
            continue
        out.append(
            {
                "id": mp_id,
                "mp_name": name[:120],
                "mp_intro": str(row.get("mp_intro") or row.get("description") or "")[:300],
                "feed_url": f"{base}/rss/{mp_id}",
            }
        )
    return out


def resolve_wemprss_mp(account_name: str) -> Optional[Dict[str, str]]:
    """在 WeRSS 已订阅列表中按公众号名严格匹配。"""
    name = (account_name or "").strip()
    if not name or not wemprss_configured():
        return None
    try:
        cands = list_wemprss_mps(kw=name, limit=50)
    except Exception as e:
        logger.info("wemprss list mps failed: %s", e)
        return None
    for c in cands:
        if is_same_wechat_account(name, c.get("mp_name") or ""):
            return c
    # 无 kw 命中时再扫一页全量（小实例常用）
    if not cands:
        try:
            cands = list_wemprss_mps(kw="", limit=100)
        except Exception:
            return None
        for c in cands:
            if is_same_wechat_account(name, c.get("mp_name") or ""):
                return c
    return None


def wemprss_feed_url(mp_id: str) -> str:
    base = wemprss_base()
    mid = (mp_id or "").strip()
    if not base or not mid:
        return ""
    return f"{base}/rss/{mid}"


def fetch_wechat_via_wemprss(
    account_name: str,
    *,
    limit: int = WECHAT_MAX_PER_FETCH,
    feed_id: str = "",
    feed_url: str = "",
) -> List[Dict[str, str]]:
    """从 we-mp-rss 拉取对应公众号 RSS（由其定时任务每日更新）。"""
    if not wemprss_configured():
        return []
    name = (account_name or "").strip()
    mid = (feed_id or "").strip()
    url = (feed_url or "").strip()
    if not url:
        if not mid:
            hit = resolve_wemprss_mp(name) if name else None
            if not hit:
                return []
            mid = hit["id"]
            name = hit.get("mp_name") or name
            url = hit.get("feed_url") or wemprss_feed_url(mid)
        else:
            url = wemprss_feed_url(mid)
    if not url.startswith("http"):
        return []
    # 触发 WeRSS 刷新后再读：/rss/{id}/fresh（失败则直接读缓存）
    try:
        fresh = url.rstrip("/") + "/fresh"
        _wemprss_http_get(
            fresh,
            timeout=20.0,
            accept="application/xml,application/rss+xml,application/json,*/*",
        )
    except Exception:
        pass
    try:
        raw = _wemprss_http_get(
            url,
            timeout=28.0,
            accept="application/atom+xml,application/rss+xml,application/xml,*/*",
        )
    except Exception as e:
        logger.warning("wemprss rss fetch failed %s: %s", url, e)
        return []
    try:
        from services.ai_kb_monitor import _parse_rss_or_atom

        parsed = _parse_rss_or_atom(raw)
    except Exception as e:
        logger.warning("wemprss rss parse failed: %s", e)
        return []
    display = name or ""
    out: List[Dict[str, str]] = []
    for it in parsed[: max(1, min(limit, 40))]:
        title = str(it.get("title") or "").strip()
        link = str(it.get("url") or "").strip()
        if not title or not link:
            continue
        out.append(
            {
                "title": title[:300],
                "url": link[:2000],
                "summary": str(it.get("summary") or "")[:800],
                "account_name": display[:120],
                "published_at": str(it.get("published") or "")[:64],
            }
        )
    return out


def list_wemprss_daily_feeds(*, limit: int = 30) -> List[Dict[str, str]]:
    """供每日 AI 资讯聚合：返回 WeRSS 中已订阅公众号的 RSS 源列表。"""
    if not wemprss_configured():
        return []
    flag = (os.getenv("WE_MP_RSS_DAILY") or "1").strip().lower()
    if flag in ("0", "false", "no", "off"):
        return []
    try:
        mps = list_wemprss_mps(kw="", limit=max(1, min(int(limit), 100)))
    except Exception as e:
        logger.warning("wemprss daily feeds: %s", e)
        return []
    return [{"name": m["mp_name"], "url": m["feed_url"]} for m in mps if m.get("feed_url")]


def fetch_wechat_via_apify(account_name: str, *, limit: int = WECHAT_MAX_PER_FETCH) -> List[Dict[str, str]]:
    """可选：APIFY_TOKEN + APIFY_WECHAT_ACTOR；结果同样按账号名严格过滤。"""
    token = (os.getenv("APIFY_TOKEN") or os.getenv("APIFY_API_TOKEN") or "").strip()
    actor = (os.getenv("APIFY_WECHAT_ACTOR") or "scrapewise/wechat-articles").strip()
    if not token:
        return []
    name = (account_name or "").strip()
    if not name:
        return []
    actor_id = actor.replace("/", "~")
    endpoint = (
        f"https://api.apify.com/v2/acts/{actor_id}/run-sync-get-dataset-items"
        f"?token={quote(token)}&timeout=120"
    )
    payload = json.dumps(
        {
            "queries": [name],
            "includeContent": False,
            "maxResultsPerQuery": max(1, min(max(limit * 3, 20), 80)),
            "publishTime": "month",
            "onlyNew": False,
        },
        ensure_ascii=False,
    ).encode("utf-8")
    req = Request(
        endpoint,
        data=payload,
        headers={
            "User-Agent": _USER_AGENT,
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
        method="POST",
    )
    with urlopen(req, timeout=130.0) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore") or "[]")
    if not isinstance(data, list):
        return []
    out: List[Dict[str, str]] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        url = str(
            row.get("url")
            or row.get("articleUrl")
            or row.get("link")
            or ""
        ).strip()
        if not title or not url:
            continue
        acc = str(
            row.get("accountName") or row.get("account") or row.get("author") or ""
        ).strip()
        out.append(
            {
                "title": title[:300],
                "url": url[:2000],
                "summary": str(row.get("digest") or row.get("summary") or row.get("snippet") or "")[:800],
                "account_name": acc[:120],
                "published_at": str(row.get("publishDate") or row.get("publishedAt") or row.get("date") or "")[:64],
            }
        )
    matched = _filter_by_account(out, name)
    # Apify 若未返回账号字段，不把「无账号」结果冒充为目标号
    return matched[: max(1, min(limit, 30))]


def fetch_wechat_articles(
    account_name: str,
    *,
    limit: int = WECHAT_MAX_PER_FETCH,
    feed_id: str = "",
    feed_url: str = "",
) -> Tuple[List[Dict[str, str]], str]:
    """返回 (items, backend_used)。公众号仅走 we-mp-rss，不再使用 Apify / 搜狗。"""
    name = (account_name or "").strip()
    if not wemprss_configured():
        return [], "未配置 WE_MP_RSS_BASE：公众号订阅仅支持 we-mp-rss"
    try:
        items = fetch_wechat_via_wemprss(
            name, limit=limit, feed_id=feed_id, feed_url=feed_url
        )
        if items:
            return items, "we-mp-rss"
        return [], (
            "we-mp-rss: 未在 WeRSS 中找到该公众号或其 RSS 为空"
            "（请先在 WeRSS 扫码授权并订阅该号）"
        )
    except Exception as e:
        logger.warning("wechat we-mp-rss fetch failed: %s", e)
        return [], f"we-mp-rss: {e}"


# ---------------------------------------------------------------------------
# RSS
# ---------------------------------------------------------------------------

def fetch_daily_ai_items(*, limit: int = 30) -> List[Dict[str, str]]:
    """当日要闻里已筛过的人工智能条目，不展开任一公众号的全量文章。"""
    from services.ai_wiki_browse import daily_news

    data = daily_news(limit=max(1, min(int(limit or 30), 40)), refresh=False)
    out: List[Dict[str, str]] = []
    for art in data.get("articles") or []:
        title = str(art.get("title") or "").strip()
        url = str(art.get("url") or "").strip()
        if not title or not url.startswith("http"):
            continue
        src = str(art.get("source") or "").strip()
        summary = str(art.get("summary") or "").strip()
        if src and src not in summary:
            summary = (src + " · " + summary).strip(" ·")
        out.append(
            {
                "title": title[:300],
                "url": url[:2000],
                "summary": summary[:800],
                "account_name": src[:120],
                "published_at": str(art.get("date") or "")[:64],
            }
        )
    return out


def fetch_rss_items(feed_url: str, *, limit: int = 20) -> List[Dict[str, str]]:
    from services.ai_kb_monitor import _parse_rss_or_atom

    url = (feed_url or "").strip()
    if not url.startswith("http"):
        return []
    raw = _http_get(url, timeout=25.0, accept="application/atom+xml,application/rss+xml,application/xml,*/*")
    items = _parse_rss_or_atom(raw)
    out: List[Dict[str, str]] = []
    for it in items[: max(1, min(limit, 40))]:
        out.append(
            {
                "title": str(it.get("title") or "")[:300],
                "url": str(it.get("url") or "")[:2000],
                "summary": str(it.get("summary") or "")[:800],
                "account_name": "",
                "published_at": str(it.get("published") or "")[:64],
            }
        )
    return [x for x in out if x["title"] and x["url"]]


# ---------------------------------------------------------------------------
# CRUD + refresh
# ---------------------------------------------------------------------------

def add_subscription(
    user_id: int,
    *,
    source_type: str,
    name: str,
    feed_url: str = "",
) -> Dict[str, Any]:
    init_db()
    uid = int(user_id)
    st = (source_type or "").strip().lower()
    if st not in ALLOWED_SOURCES:
        return {"ok": False, "error": "不支持的信源类型（wechat / rss）"}
    display = (name or "").strip()
    if st == SOURCE_WECHAT:
        if not display:
            return {"ok": False, "error": "请填写公众号名称"}
        input_name = display
        if not wemprss_configured():
            return {
                "ok": False,
                "error": "未配置 WE_MP_RSS_BASE：公众号订阅仅支持 we-mp-rss",
            }
        mp = None
        try:
            mp = resolve_wemprss_mp(display)
        except Exception as e:
            return {"ok": False, "error": f"连接 WeRSS 失败：{e}"}
        if not mp:
            return {
                "ok": False,
                "error": "WeRSS 中未找到该公众号，请先在 WeRSS 扫码授权并添加订阅后再试",
            }
        display = mp.get("mp_name") or display
        cfg = {
            "account_name": display,
            "input_name": input_name,
            "mp_id": mp.get("id") or "",
            "feed_url": mp.get("feed_url") or "",
            "backend": "we-mp-rss",
        }
        qkey = _norm_key(display)
    elif st == SOURCE_DIGEST or (feed_url or "").strip() == DAILY_AI_FEED:
        url = DAILY_AI_FEED
        display = "今日 AI 动态"
        qkey = _norm_key(url)
        cfg = {"feed_url": url, "scope": "ai-related-only"}
        st = SOURCE_DIGEST
    else:
        # 不允许用户随意粘贴 RSS：仅允许专栏推荐目录中的源
        url = (feed_url or "").strip()
        if not url.startswith("http"):
            return {"ok": False, "error": "请从「推荐 RSS」中一键订阅"}
        allowed = curated_rss_url_set()
        if url not in allowed:
            return {
                "ok": False,
                "error": "不支持自定义 RSS，请从「推荐 RSS」中选择订阅",
            }
        # 用目录里的规范名称
        for row in curated_rss_catalog():
            if row.get("feed_url") == url:
                display = row.get("name") or display or urlparse(url).netloc or "RSS"
                break
        else:
            display = display if name and not name.startswith("http") else (urlparse(url).netloc or "RSS")
        qkey = _norm_key(url)
        cfg = {"feed_url": url}
    with _LOCK:
        con = _conn()
        try:
            n = con.execute(
                "SELECT COUNT(*) AS c FROM subscriptions WHERE user_id=?",
                (uid,),
            ).fetchone()["c"]
            if int(n) >= MAX_SUBS_PER_USER:
                return {"ok": False, "error": f"最多订阅 {MAX_SUBS_PER_USER} 个信源"}
            now = _now()
            try:
                cur = con.execute(
                    "INSERT INTO subscriptions"
                    "(user_id, source_type, name, query_key, config_json, enabled, created_at)"
                    " VALUES (?,?,?,?,?,1,?)",
                    (uid, st, display[:120], qkey, json.dumps(cfg, ensure_ascii=False), now),
                )
                con.commit()
                sub_id = int(cur.lastrowid)
            except sqlite3.IntegrityError:
                return {"ok": False, "error": "已订阅该信源"}
        finally:
            con.close()
    # 首次立即拉取（失败也保留订阅）
    refresh = refresh_subscription(uid, sub_id, force=True)
    return {
        "ok": True,
        "subscription": get_subscription(uid, sub_id),
        "refresh": refresh,
    }


def list_subscriptions(user_id: int) -> Dict[str, Any]:
    init_db()
    uid = int(user_id)
    con = _conn()
    try:
        rows = con.execute(
            "SELECT * FROM subscriptions WHERE user_id=? ORDER BY id DESC",
            (uid,),
        ).fetchall()
    finally:
        con.close()
    return {"ok": True, "subscriptions": [_sub_row(r) for r in rows]}


def get_subscription(user_id: int, sub_id: int) -> Optional[Dict[str, Any]]:
    init_db()
    con = _conn()
    try:
        row = con.execute(
            "SELECT * FROM subscriptions WHERE user_id=? AND id=?",
            (int(user_id), int(sub_id)),
        ).fetchone()
    finally:
        con.close()
    return _sub_row(row) if row else None


def delete_subscription(user_id: int, sub_id: int) -> Dict[str, Any]:
    init_db()
    with _LOCK:
        con = _conn()
        try:
            cur = con.execute(
                "DELETE FROM subscriptions WHERE user_id=? AND id=?",
                (int(user_id), int(sub_id)),
            )
            con.execute(
                "DELETE FROM feed_items WHERE user_id=? AND subscription_id=?",
                (int(user_id), int(sub_id)),
            )
            con.commit()
            n = cur.rowcount
        finally:
            con.close()
    return {"ok": True, "deleted": int(n or 0)}


def _sub_row(row: sqlite3.Row) -> Dict[str, Any]:
    cfg = {}
    try:
        cfg = json.loads(row["config_json"] or "{}")
    except Exception:
        cfg = {}
    return {
        "id": int(row["id"]),
        "user_id": int(row["user_id"]),
        "source_type": row["source_type"],
        "name": row["name"],
        "config": cfg,
        "enabled": bool(row["enabled"]),
        "created_at": int(row["created_at"] or 0),
        "last_fetch_at": int(row["last_fetch_at"] or 0),
        "last_error": row["last_error"] or "",
    }


def list_feed(user_id: int, *, limit: int = 40, subscription_id: Optional[int] = None) -> Dict[str, Any]:
    init_db()
    uid = int(user_id)
    lim = max(1, min(int(limit or 40), 100))
    con = _conn()
    try:
        if subscription_id:
            rows = con.execute(
                "SELECT f.*, s.name AS source_name, s.source_type AS source_type"
                " FROM feed_items f JOIN subscriptions s ON s.id=f.subscription_id"
                " WHERE f.user_id=? AND f.subscription_id=?"
                " ORDER BY f.fetched_at DESC, f.id DESC LIMIT ?",
                (uid, int(subscription_id), lim),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT f.*, s.name AS source_name, s.source_type AS source_type"
                " FROM feed_items f JOIN subscriptions s ON s.id=f.subscription_id"
                " WHERE f.user_id=?"
                " ORDER BY f.fetched_at DESC, f.id DESC LIMIT ?",
                (uid, lim),
            ).fetchall()
    finally:
        con.close()
    items = []
    for r in rows:
        items.append(
            {
                "id": int(r["id"]),
                "subscription_id": int(r["subscription_id"]),
                "source_name": r["source_name"],
                "source_type": r["source_type"],
                "title": r["title"],
                "url": r["url"],
                "summary": r["summary"],
                "account_name": r["account_name"],
                "published_at": r["published_at"],
                "fetched_at": int(r["fetched_at"] or 0),
            }
        )
    return {"ok": True, "items": items, "count": len(items)}


def _save_feed_items(user_id: int, sub_id: int, items: List[Dict[str, str]]) -> int:
    uid = int(user_id)
    sid = int(sub_id)
    now = _now()
    added = 0
    with _LOCK:
        con = _conn()
        try:
            for it in items:
                title = (it.get("title") or "").strip()
                url = (it.get("url") or "").strip()
                if not title or not url:
                    continue
                dk = _dedupe_key(url, title)
                try:
                    con.execute(
                        "INSERT INTO feed_items"
                        "(user_id, subscription_id, title, url, summary, account_name,"
                        " published_at, fetched_at, dedupe_key)"
                        " VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            uid,
                            sid,
                            title[:300],
                            url[:2000],
                            (it.get("summary") or "")[:800],
                            (it.get("account_name") or "")[:120],
                            (it.get("published_at") or "")[:64],
                            now,
                            dk,
                        ),
                    )
                    added += 1
                except sqlite3.IntegrityError:
                    continue
            con.execute(
                "UPDATE subscriptions SET last_fetch_at=?, last_error='' WHERE id=? AND user_id=?",
                (now, sid, uid),
            )
            con.commit()
        finally:
            con.close()
    return added


def _set_sub_error(user_id: int, sub_id: int, err: str) -> None:
    with _LOCK:
        con = _conn()
        try:
            con.execute(
                "UPDATE subscriptions SET last_fetch_at=?, last_error=? WHERE id=? AND user_id=?",
                (_now(), (err or "")[:500], int(sub_id), int(user_id)),
            )
            con.commit()
        finally:
            con.close()


def refresh_subscription(
    user_id: int,
    sub_id: int,
    *,
    force: bool = False,
) -> Dict[str, Any]:
    init_db()
    sub = get_subscription(user_id, sub_id)
    if not sub:
        return {"ok": False, "error": "订阅不存在"}
    if not force and sub["last_fetch_at"] and (_now() - int(sub["last_fetch_at"])) < FETCH_COOLDOWN_SEC:
        return {
            "ok": True,
            "skipped": True,
            "reason": "cooldown",
            "added": 0,
            "subscription": sub,
        }
    st = sub["source_type"]
    cfg = sub.get("config") or {}
    try:
        if st == SOURCE_WECHAT:
            account = str(cfg.get("account_name") or sub["name"])
            items, backend = fetch_wechat_articles(
                account,
                feed_id=str(cfg.get("mp_id") or ""),
                feed_url=str(cfg.get("feed_url") or ""),
            )
            # 首次命中 WeRSS 时回写 mp_id，后续刷新直连
            if items and backend == "we-mp-rss" and not cfg.get("mp_id"):
                try:
                    hit = resolve_wemprss_mp(account)
                    if hit:
                        cfg = dict(cfg)
                        cfg["mp_id"] = hit.get("id") or ""
                        cfg["feed_url"] = hit.get("feed_url") or ""
                        cfg["backend"] = "we-mp-rss"
                        with _LOCK:
                            con = _conn()
                            try:
                                con.execute(
                                    "UPDATE subscriptions SET config_json=? WHERE id=? AND user_id=?",
                                    (
                                        json.dumps(cfg, ensure_ascii=False),
                                        int(sub_id),
                                        int(user_id),
                                    ),
                                )
                                con.commit()
                            finally:
                                con.close()
                except Exception as e:
                    logger.info("persist wemprss mp_id failed: %s", e)
            if not items:
                msg = (
                    backend
                    if backend and ("未找到" in backend or "we-mp-rss" in backend)
                    else (
                        "未匹配到该公众号文章。请确认 WeRSS 已订阅该号并完成扫码授权后重试。"
                    )
                )
                _set_sub_error(user_id, sub_id, msg)
                return {"ok": False, "error": msg, "backend": backend, "added": 0}
            added = _save_feed_items(user_id, sub_id, items)
            return {
                "ok": True,
                "added": added,
                "fetched": len(items),
                "backend": backend,
                "subscription": get_subscription(user_id, sub_id),
            }
        if st == SOURCE_DIGEST or str(cfg.get("feed_url") or "") == DAILY_AI_FEED:
            items = fetch_daily_ai_items(limit=30)
            if not items:
                _set_sub_error(user_id, sub_id, "今日 AI 动态暂无条目")
                return {"ok": False, "error": "今日 AI 动态暂无条目", "added": 0}
            added = _save_feed_items(user_id, sub_id, items)
            return {
                "ok": True,
                "added": added,
                "fetched": len(items),
                "backend": "daily-ai",
                "subscription": get_subscription(user_id, sub_id),
            }
        if st == SOURCE_RSS:
            feed_url = str(cfg.get("feed_url") or "")
            # 目录换过地址时，按名称对齐到当前精选源
            for row in curated_rss_catalog():
                if row.get("name") == sub.get("name") and row.get("feed_url") and row["feed_url"] != feed_url:
                    feed_url = row["feed_url"]
                    cfg = dict(cfg)
                    cfg["feed_url"] = feed_url
                    with _LOCK:
                        con = _conn()
                        try:
                            con.execute(
                                "UPDATE subscriptions SET config_json=? WHERE id=? AND user_id=?",
                                (json.dumps(cfg, ensure_ascii=False), int(sub_id), int(user_id)),
                            )
                            con.commit()
                        finally:
                            con.close()
                    break
            items = fetch_rss_items(feed_url)
            if not items:
                _set_sub_error(user_id, sub_id, "RSS 无条目或拉取失败")
                return {"ok": False, "error": "RSS 无条目或拉取失败", "added": 0}
            added = _save_feed_items(user_id, sub_id, items)
            return {
                "ok": True,
                "added": added,
                "fetched": len(items),
                "backend": "rss",
                "subscription": get_subscription(user_id, sub_id),
            }
        return {"ok": False, "error": "未知信源类型"}
    except Exception as e:
        logger.exception("refresh subscription failed")
        _set_sub_error(user_id, sub_id, str(e))
        return {"ok": False, "error": str(e), "added": 0}


def refresh_all(user_id: int, *, force: bool = False) -> Dict[str, Any]:
    subs = list_subscriptions(user_id).get("subscriptions") or []
    results = []
    total_added = 0
    for s in subs:
        if not s.get("enabled", True):
            continue
        r = refresh_subscription(user_id, int(s["id"]), force=force)
        results.append({"id": s["id"], "name": s["name"], **{k: r.get(k) for k in ("ok", "added", "error", "skipped", "backend")}})
        total_added += int(r.get("added") or 0)
    return {"ok": True, "added": total_added, "results": results}


def home_bundle(user_id: Optional[int], *, feed_limit: int = 20) -> Dict[str, Any]:
    """首页「我的订阅」区块数据；未登录只返回引导。推荐固定 5 个 + 平台支持目录。"""
    if not user_id:
        rec = recommend_rss_for_user(None, limit=5)
        supported = list_supported_sources(None, include_wechat=True)
        return {
            "ok": True,
            "logged_in": False,
            "subscriptions": [],
            "items": [],
            "suggested_rss": rec.get("items") or [],
            "supported_sources": supported.get("items") or [],
            "pref_cats": rec.get("pref_cats") or [],
            "personalized": False,
            "hint": "登录后可按兴趣推荐，也可查找并订阅平台已支持的源。",
            "wechat_backend": supported.get("wechat_backend") or "unset",
        }
    init_db()
    # 打开首页时轻量刷新（遵守冷却）
    try:
        refresh_all(int(user_id), force=False)
    except Exception as e:
        logger.warning("home refresh_all: %s", e)
    subs = list_subscriptions(int(user_id))
    feed = list_feed(int(user_id), limit=feed_limit)
    subscribed_urls: set = set()
    for s in subs.get("subscriptions") or []:
        if (s.get("source_type") or "") != SOURCE_RSS:
            continue
        cfg = s.get("config") if isinstance(s.get("config"), dict) else {}
        u = str((cfg or {}).get("feed_url") or s.get("feed_url") or "").strip()
        if u:
            subscribed_urls.add(u)
    rec = recommend_rss_for_user(int(user_id), limit=5, subscribed_urls=subscribed_urls)
    supported = list_supported_sources(int(user_id), include_wechat=True)
    return {
        "ok": True,
        "logged_in": True,
        "subscriptions": subs.get("subscriptions") or [],
        "items": feed.get("items") or [],
        "suggested_rss": rec.get("items") or [],
        "supported_sources": supported.get("items") or [],
        "pref_cats": rec.get("pref_cats") or [],
        "personalized": bool(rec.get("personalized")),
        "max_subs": MAX_SUBS_PER_USER,
        "wechat_backend": "we-mp-rss" if wemprss_configured() else "unset",
        "wemprss_base": wemprss_base() if wemprss_configured() else "",
    }
