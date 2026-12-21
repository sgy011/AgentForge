# -*- coding: utf-8 -*-
"""自建「今日 AI 动态」聚合（上游静态源停更时的兜底）。

背景：首页动态原本只依赖 `fuxin9257/ai-news-daily` 这一个第三方静态仓；
该仓一旦停更（manifest.latest 落后于当天），首页就会长期停在上一次有数据的日期。
本模块用**公开、免费、无需 Key** 的信源自建当日聚合，输出与 ai-news-daily 的
day 结构完全兼容（可直接落盘为 data/{date}.js 并被现有缓存读取）。

信源（2026-10-12 用户要求改版）：
- **深度搜索**（主）：Tavily + 百度（`tools/ai_news_search.py`）
- 中文科技媒体 RSS（量子位 / IT之家 / 新智元 aiera.com.cn）
- 钛媒体 AI 快讯（复用 tools.tmtpost_news）

> ⚠️ **Hacker News 已移除**（2026-10-12）：原先 HN 独占 30 条里的 19 条且全英文，
> 中文用户看到的「今日 AI 动态」六成是英文社区帖。用户要求改用深度搜索取材。

每条输出「标题 + ~150 字中文总结 + 原文链接」（总结由 `tools/ai_news_summary` 生成）。
列表筛选：宽召回后按「日期新鲜度 + 内容质量」评分；登录用户在阅读页再按社区兴趣 /
相近用户偏好重排（`services/ai_news_rank.py`）。失败时静默返回空，由调用方回退旧数据。
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse
from urllib.request import Request, urlopen

logger = logging.getLogger(__name__)

CN_TZ = timezone(timedelta(hours=8), name="CST")
# 只收最近 N 小时的内容，避免把陈旧条目伪装成「今日」
FRESH_HOURS = 40
USER_AGENT = "Mozilla/5.0 (compatible; AgentForge-AI-News/1.0; +local; research)"
# 每日动态默认条数 / 硬上限（与 ai_news_daily、ai_wiki_browse 保持一致）
DAILY_NEWS_DEFAULT = 30
DAILY_NEWS_MAX = 60
_MAX_DIGEST = DAILY_NEWS_MAX

# 中文科技媒体 RSS（公开 feed）
# 合规注意：InfoQ 中国站 robots.txt 明确写有 `Disallow: /feed/`，
# 原 `https://www.infoq.cn/feed` 已移除（见 docs/crawl_compliance_audit.md V1）。
# 机器之心：`/rss`、`/rss.xml` 均 302 到付费的 `/data-service`，公开 RSS 已停服
# （实测 2026-10-08），故一并移除，避免每次抓取都失败并污染日志。
# IT之家（2026-10-12 新增）：`https://www.ithome.com/rss/` 实测 200 / text/xml，
# 返回 60 条、pubDate 精确到分钟；robots.txt 的 `User-Agent: *` 段未 Disallow 该路径
# （已过 core.crawl_robots.robots_allows 验证）。AI 相关命中率约 30%（60 条中 18 条），
# 可显著改善「英文源占三分之二」的结构问题。
_CN_FEEDS: List[Dict[str, str]] = [
    {"name": "量子位", "url": "https://www.qbitai.com/feed"},
    {"name": "IT之家", "url": "https://www.ithome.com/rss/"},
    # 新智元官网（2026-10-12）：https://aiera.com.cn/ ；WordPress 公开 /feed
    # robots.txt 仅 Disallow /wp-admin/，Allow feed；实测 200 / application/rss+xml
    {"name": "新智元", "url": "https://aiera.com.cn/feed"},
]

_AI_TOKEN_RE = re.compile(
    r"(?i)\b(ai|a\.i\.|llm|gpts?|chatgpt|openai|anthropic|claude|gemini|deepseek|qwen|"
    r"llama|mistral|agent|agents|agentic|rag|mcp|diffusion|transformer|multimodal|"
    r"reinforcement|neural|machine\s*learning|deep\s*learning|nvidia|gpu|inference)\b"
)
_CN_AI_RE = re.compile(
    r"人工智能|大模型|智能体|多模态|深度学习|机器学习|神经网络|算法模型|训练|推理|"
    r"开源模型|语料|算力|具身智能|自动驾驶|生成式"
)
_REJECT_RE = re.compile(
    r"(?i)\b(ai\s*(?:art|drawing)\s*(?:lawsuit|detector)|job\s*interview|"
    r"leetcode|crypto\s*scam)\b"
)

_CATEGORY_RULES: List[tuple] = [
    ("funding", re.compile(r"融资|收购|估值|IPO|上市|投资|募资|funding|raises?|acquisition|acquires")),
    (
        "regulation",
        re.compile(r"监管|法案|合规|政策|条例|诉讼|禁令|regulation|policy|lawsuit|ban|antitrust"),
    ),
    (
        "research_paper",
        re.compile(r"论文|研究|实验|基准|评测|paper|research|benchmark|arxiv|study\s+finds"),
    ),
    (
        "product_release",
        re.compile(
            r"发布|上线|推出|开源|内测|公测|更新|版本|launch(?:es|ed)?|release[sd]?|"
            r"open[- ]?sourc|introduc|unveil|ships?"
        ),
    ),
]

_CATEGORY_ZH = {
    "product_release": "产品发布",
    "research_paper": "研究论文",
    "funding": "融资商业",
    "opensource": "开源项目",
    "regulation": "监管政策",
    "community_hot": "社区热点",
}


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def _now_cn() -> datetime:
    return datetime.now(CN_TZ)


def today_cn() -> str:
    return _now_cn().strftime("%Y-%m-%d")


def _is_fresh(published: str, *, hours: int = FRESH_HOURS) -> bool:
    """按发布时间判断是否新鲜；解析失败时放行（RSS 时间格式乱）。"""
    raw = (published or "").strip()
    if not raw:
        return True
    dt: Optional[datetime] = None
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(raw)
    except Exception:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except Exception:
            dt = None
    if dt is None:
        return True
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CN_TZ)
    return (_now_cn() - dt.astimezone(CN_TZ)) <= timedelta(hours=hours)


def _strip_html(text: str) -> str:
    s = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text or "")
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = re.sub(r"&nbsp;?", " ", s)
    s = re.sub(r"&amp;", "&", s)
    s = re.sub(r"&lt;", "<", s)
    s = re.sub(r"&gt;", ">", s)
    s = re.sub(r"&quot;", '"', s)
    s = re.sub(r"&#39;", "'", s)
    return re.sub(r"\s+", " ", s).strip()


def _http_get(url: str, *, timeout: float = 12.0) -> bytes:
    req = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
            "Connection": "close",
        },
    )
    with urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _robots_ok(url: str) -> bool:
    """抓取前的 robots 校验（合规审计后新增，统一走 core.crawl_robots）。"""
    try:
        from core.crawl_robots import robots_allows

        ok, reason = robots_allows(url, user_agent=USER_AGENT)
        if not ok:
            logger.warning("robots 拒绝抓取 %s: %s", url, reason)
        return ok
    except Exception as e:
        # 校验器本身异常时保守放行，避免整条资讯链路瘫痪（异常已在内部记录）
        logger.debug("robots check error for %s: %s", url, e)
        return True


def _looks_ai(title: str, body: str = "") -> bool:
    blob = f"{title}\n{body}"
    if _REJECT_RE.search(blob):
        return False
    return bool(_AI_TOKEN_RE.search(blob) or _CN_AI_RE.search(blob))


def _categorize(title: str, body: str = "") -> str:
    blob = f"{title} {body}"
    for key, rx in _CATEGORY_RULES:
        if rx.search(blob):
            return key
    return "community_hot"


def _host(url: str) -> str:
    try:
        return (urlparse(url or "").netloc or "").lower().lstrip("www.")
    except Exception:
        return ""


# --------------------------------------------------------------------------- #
# 信源
# --------------------------------------------------------------------------- #
def fetch_hn_ai(*, limit: int = 6, hours: int = FRESH_HOURS) -> List[Dict[str, Any]]:
    """Hacker News 近 N 小时高热 AI 讨论（Algolia 公开 API，无 Key）。

    ⚠️ **已停用**（2026-10-12）：用户要求改用深度搜索取材，本函数保留仅为
    兼容旧调用/离线对照，**不在 `build_today_digest` 的默认链路上**。
    """
    since = int(time.time()) - int(hours * 3600)
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for query in ("AI", "LLM"):
        url = (
            "https://hn.algolia.com/api/v1/search_by_date"
            f"?tags=story&query={query}&numericFilters=created_at_i>{since},points>15"
            "&hitsPerPage=40"
        )
        try:
            data = json.loads(_http_get(url, timeout=12).decode("utf-8", "replace"))
        except Exception as e:
            logger.warning("hn fetch failed (%s): %s", query, e)
            continue
        for hit in data.get("hits") or []:
            title = (hit.get("title") or "").strip()
            link = (hit.get("url") or "").strip() or (
                f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
            )
            if not title or not link:
                continue
            if not _AI_TOKEN_RE.search(title):
                continue
            key = title.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(
                {
                    "title": title,
                    "url": link,
                    "summary": (hit.get("story_text") or "").strip()[:400],
                    "published": hit.get("created_at") or "",
                    "source": "Hacker News",
                    "heat": int(hit.get("points") or 0),
                }
            )
    out.sort(key=lambda x: -int(x.get("heat") or 0))
    return out[:limit]


def fetch_deep_search_ai(*, limit: int = 20) -> List[Dict[str, Any]]:
    """深度搜索信源（Tavily + 百度），替代原 Hacker News。

    失败时返回空列表（由 `build_today_digest` 用其余信源兜底），不抛异常。
    """
    try:
        from tools.ai_news_search import fetch_deep_search_ai as _impl

        return _impl(limit=limit)
    except Exception as e:  # noqa: BLE001
        logger.warning("深度搜索信源失败: %s", e)
        return []


def _cn_feed_list() -> List[Dict[str, str]]:
    """静态中文媒体 + 可选 we-mp-rss 公众号 RSS（每日更新）。"""
    feeds = list(_CN_FEEDS)
    try:
        from services.wiki_subscriptions import list_wemprss_daily_feeds

        for f in list_wemprss_daily_feeds(limit=40) or []:
            name = (f.get("name") or "").strip()
            url = (f.get("url") or "").strip()
            if not name or not url.startswith("http"):
                continue
            if any((x.get("url") or "") == url for x in feeds):
                continue
            feeds.append({"name": f"公众号·{name}", "url": url})
    except Exception as e:  # noqa: BLE001
        logger.debug("wemprss daily feeds skipped: %s", e)
    return feeds


def fetch_cn_media(*, limit: int = 6, hours: int = FRESH_HOURS) -> List[Dict[str, Any]]:
    """中文科技媒体 RSS（量子位 / IT之家 / 新智元）+ 可选 WeRSS 公众号，各 feed 并行均摊合并。"""
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
    from concurrent.futures import as_completed

    feed_list = _cn_feed_list()
    n_feeds = max(1, len(feed_list))
    # 每源均摊，避免量子位等先返回的源占满名额、新源永远进不了列表
    per_feed = max(3, (int(limit) + n_feeds - 1) // n_feeds + 1)

    def _one(feed: Dict[str, str]) -> List[Dict[str, Any]]:
        # WeRSS 为自建服务，不走外站 robots 拦截
        is_wemprss = (feed.get("name") or "").startswith("公众号·")
        if not is_wemprss and not _robots_ok(feed["url"]):
            return []
        try:
            if is_wemprss:
                from services.wiki_subscriptions import _wemprss_http_get

                raw = _wemprss_http_get(
                    feed["url"],
                    timeout=12.0,
                    accept="application/atom+xml,application/rss+xml,application/xml,*/*",
                )
            else:
                raw = _http_get(feed["url"], timeout=10)
        except Exception as e:  # noqa: BLE001
            logger.warning("cn feed failed (%s): %s", feed["name"], e)
            return []
        # 部分站点（如机器之心）已停止公开 RSS 并 302 到付费数据服务页，
        # 返回 HTML 而非 XML —— 解析会得到 0 条，这里显式识别并告警，避免误以为「今日无内容」。
        if raw[:200].lstrip()[:1] == b"<" and b"<rss" not in raw[:2000].lower() \
                and b"<feed" not in raw[:2000].lower():
            logger.warning(
                "cn feed 返回非 RSS 内容（可能已停服/重定向）: %s", feed["name"]
            )
            return []
        try:
            from services.ai_kb_monitor import _parse_rss_or_atom

            items = _parse_rss_or_atom(raw)
        except Exception:
            items = []
        got: List[Dict[str, Any]] = []
        for it in items:
            title = (it.get("title") or "").strip()
            link = (it.get("url") or "").strip()
            if not title or not link:
                continue
            summary = _strip_html(it.get("summary") or "")
            # 公众号源默认视为 AI 相关（已在 WeRSS 侧按号筛选）
            if not is_wemprss and not _looks_ai(title, summary):
                continue
            if not _is_fresh(it.get("published") or "", hours=hours):
                continue
            got.append(
                {
                    "title": title,
                    "url": link,
                    "summary": summary[:400],
                    "published": it.get("published") or "",
                    "source": feed["name"],
                    "heat": 0,
                }
            )
            if len(got) >= per_feed:
                break
        return got

    buckets: List[List[Dict[str, Any]]] = []
    ex = ThreadPoolExecutor(max_workers=min(8, n_feeds))
    try:
        futs = [ex.submit(_one, f) for f in feed_list]
        done: Dict[Any, List[Dict[str, Any]]] = {}
        try:
            for fut in as_completed(futs, timeout=14):
                try:
                    done[fut] = fut.result(timeout=1)
                except Exception:
                    done[fut] = []
        except FuturesTimeout:
            logger.warning("cn media 部分 feed 超时，用已返回的结果")
        buckets = [done.get(fut) or [] for fut in futs]
    except Exception as e:  # noqa: BLE001
        logger.warning("cn media parallel failed: %s", e)
    finally:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            ex.shutdown(wait=False)

    # 轮询合并，保证各源都有机会出现在「今日动态」
    out: List[Dict[str, Any]] = []
    seen: set = set()
    idx = [0] * len(buckets)
    while len(out) < limit and any(i < len(b) for i, b in zip(idx, buckets)):
        progress = False
        for bi, bucket in enumerate(buckets):
            while idx[bi] < len(bucket):
                row = bucket[idx[bi]]
                idx[bi] += 1
                key = str(row.get("title") or "").lower()
                if not key or key in seen:
                    continue
                seen.add(key)
                out.append(row)
                progress = True
                break
            if len(out) >= limit:
                break
        if not progress:
            break
    return out[:limit]


def fetch_tmtpost_ai(*, limit: int = 4) -> List[Dict[str, Any]]:
    """钛媒体 AI 快讯（复用已有爬虫，遵守 robots）。"""
    try:
        from tools import tmtpost_news

        crawled = tmtpost_news.crawl_tmtpost_nictation(
            tmtpost_news.DEFAULT_NICTATION_URL,
            limit=max(limit, 5),
            ai_only=True,
            delay_sec=0.5,
        )
    except Exception as e:
        logger.warning("tmtpost fetch failed: %s", e)
        return []
    items = crawled.get("articles") if isinstance(crawled, dict) else []
    out: List[Dict[str, Any]] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        title = (it.get("title") or "").strip()
        link = (it.get("url") or crawled.get("url") if isinstance(crawled, dict) else "") or ""
        if not title or not link:
            continue
        out.append(
            {
                "title": title,
                "url": link,
                "summary": _strip_html(it.get("content") or it.get("summary") or "")[:400],
                "published": (it.get("published") or it.get("time") or "")[:19],
                "source": "钛媒体",
                "heat": 0,
            }
        )
        if len(out) >= limit:
            break
    return out


# --------------------------------------------------------------------------- #
# 组装
# --------------------------------------------------------------------------- #
def _merge(*groups: List[Dict[str, Any]], limit: int = 120) -> List[Dict[str, Any]]:
    """召回合并：来源轮询去重，保留较大候选池供后续「日期+内容」评分筛选。"""
    pools = [[dict(x) for x in g] for g in groups if g]
    order: List[Dict[str, Any]] = []
    while any(pools):
        for pool in pools:
            if pool:
                order.append(pool.pop(0))

    out: List[Dict[str, Any]] = []
    seen_title: set = set()
    host_count: Dict[str, int] = {}
    for cap in (4, 8, 99):
        if len(out) >= limit:
            break
        for item in order:
            if len(out) >= limit:
                break
            title = (item.get("title") or "").strip().lower()
            if not title or title in seen_title:
                continue
            h = _host(item.get("url") or "")
            if h and host_count.get(h, 0) >= cap:
                continue
            seen_title.add(title)
            if h:
                host_count[h] = host_count.get(h, 0) + 1
            out.append(item)
    return out


def _normalize(items: List[Dict[str, Any]], *, date: str) -> List[Dict[str, Any]]:
    from services.ai_news_rank import base_rank_score

    arts: List[Dict[str, Any]] = []
    seen_url: set = set()
    for i, it in enumerate(items, 1):
        url = (it.get("url") or "").strip()
        u = url.lower().rstrip("/")
        if not u or u in seen_url:
            continue
        seen_url.add(u)
        title = (it.get("title") or "").strip()
        summary = _strip_html(it.get("summary") or "")
        cat = _categorize(title, summary)
        published = (it.get("published") or "").strip()
        row = {
            "id": f"self-{date}-{i}",
            "title": title,
            "url": url,
            "source": (it.get("source") or "自建聚合").strip(),
            # 150 字总结（未生成时退化为截断摘要）；下游按字符切，别在这里砍太狠
            "summary": summary[:400],
            "detail": "",
            "content": summary[:400],
            "category": cat,
            "category_zh": _CATEGORY_ZH.get(cat, cat),
            "tags": "",
            "heat": int(it.get("heat") or 0),
            "date": date,
            "time": (published[:19] if published else date),
            "published": published,
        }
        row["score_base"] = round(base_rank_score(row), 4)
        arts.append(row)
    # 先按日期+内容分排序，再由 select 做多样性截断
    arts.sort(key=lambda x: (-float(x.get("score_base") or 0), x.get("title") or ""))
    return arts


def write_day_cache(date: str, day: Dict[str, Any]) -> None:
    """落盘为 ai-news-daily 同格式的 data/{date}.js，供现有缓存通道直接读取。"""
    try:
        from tools import ai_news_daily

        text = (
            "window.NEWS_DATA = window.NEWS_DATA || {};\n"
            f"window.NEWS_DATA['{date}'] = "
            + json.dumps(day, ensure_ascii=False, indent=2)
            + ";\n"
        )
        (ai_news_daily._cache_dir() / f"{date}.js").write_text(text, encoding="utf-8")
    except Exception as e:
        logger.debug("write day cache failed: %s", e)


def build_today_digest(
    *,
    limit: int = 30,
    hours: int = FRESH_HOURS,
    budget_sec: float = 14.0,
    persist: bool = True,
    with_summary: bool = True,
    summary_budget_sec: float = 110.0,
) -> Dict[str, Any]:
    """自建当日动态（多源并行，总耗时受 budget_sec 约束）；信源全失败时返回 ok=False。

    persist=False 时不落盘（用于给上游数据"补条"，结果由调用方合并后再写缓存）。
    with_summary=True 时为每条生成 ~150 字中文总结（`tools.ai_news_summary`）——
    这一步会调 LLM，耗时较长，**只在后台刷新路径上开启**。
    """
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
    from concurrent.futures import as_completed

    date = today_cn()
    lim = max(1, min(int(limit or 30), _MAX_DIGEST))
    # 每源尽量抓够，单源也能凑满目标条数
    per = max(8, lim)

    ex = ThreadPoolExecutor(max_workers=3)
    ds: List[Dict[str, Any]] = []
    cn: List[Dict[str, Any]] = []
    tm: List[Dict[str, Any]] = []
    try:
        futs = {
            # 深度搜索（Tavily + 百度）替代原 Hacker News
            ex.submit(fetch_deep_search_ai, limit=max(per + 6, 20)): "ds",
            ex.submit(fetch_cn_media, limit=per + 2, hours=hours): "cn",
            ex.submit(fetch_tmtpost_ai, limit=max(3, lim // 5)): "tm",
        }
        got: Dict[str, List[Dict[str, Any]]] = {}
        try:
            for fut in as_completed(futs, timeout=max(20.0, float(budget_sec))):
                try:
                    got[futs[fut]] = fut.result(timeout=1) or []
                except Exception:
                    got[futs[fut]] = []
        except FuturesTimeout:
            logger.warning("自建聚合部分信源超时，用已返回结果")
        ds, cn, tm = got.get("ds") or [], got.get("cn") or [], got.get("tm") or []
    finally:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            ex.shutdown(wait=False)

    for grp in (ds, cn, tm):
        for it in grp:
            if not _is_fresh(it.get("published") or "", hours=max(hours, 96)):
                it["_old"] = True
    # 宽召回 → 日期+内容评分筛选（非简单均摊截断）
    merged = _merge(
        [i for i in ds if not i.get("_old")] or ds,
        cn,
        tm,
        limit=max(100, lim * 4),
    )
    pool = _normalize(merged, date=date)
    try:
        from services.ai_news_rank import select_by_score

        arts = select_by_score(pool, limit=max(lim, min(60, lim * 2)), prefs=None, max_per_source=10)
    except Exception as e:  # noqa: BLE001
        logger.warning("评分筛选失败，回退前 N 条: %s", e)
        arts = pool[:lim]

    # 生成 ~150 字总结（失败逐条回退 snippet，不减少条目数）
    if with_summary and arts:
        try:
            from tools.ai_news_summary import summarize_articles

            arts = summarize_articles(arts, budget_sec=summary_budget_sec)
        except Exception as e:  # noqa: BLE001
            logger.warning("摘要环节整体失败（保留原始摘要）: %s", e)

    # 摘要后按分数再截到目标条数（缓存可略多，供个性化重排）
    if len(arts) > max(lim, 45):
        try:
            from services.ai_news_rank import select_by_score

            arts = select_by_score(arts, limit=max(lim, 45), prefs=None, max_per_source=10)
        except Exception:
            arts = arts[: max(lim, 45)]

    if len(arts) < 3:
        return {"ok": False, "error": "自建聚合条目不足", "date": date, "articles": []}
    counts: Dict[str, int] = {}
    for a in arts:
        counts[a["category"]] = counts.get(a["category"], 0) + 1
    sources = sorted({a["source"] for a in arts if a.get("source")})
    day = {
        "date": date,
        "generated_at": _now_cn().isoformat(timespec="seconds"),
        "time_window": f"past_{hours}h",
        "total_count": len(arts),
        "categories": counts,
        "items": arts,
        "source": "self_aggregate",
        "sources": sources,
    }
    if persist:
        write_day_cache(date, day)
    return {
        "ok": True,
        "date": date,
        "generated_at": day["generated_at"],
        "total_count": len(arts),
        "categories": counts,
        "count": len(arts),
        "articles": arts,
        "site": "",
        "self_built": True,
        "stale": False,
        "sources": sources,
        "source": "self_aggregate",
    }
