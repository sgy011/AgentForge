#!/usr/bin/env python
# coding=utf-8
"""
舆情增强工具：事件卡抽取 + 热榜对照。

供 opinion_mcp_server 注册为 MCP 工具，也可独立调用。
"""
from __future__ import annotations

import json
import logging
import re
import urllib.parse
from datetime import datetime
from typing import Any

import httpx

logger = logging.getLogger("opinion-alert.enrich")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_CASUALTY_RE = re.compile(
    r"(?P<dead>\d+)\s*人?(死亡|遇难|身亡)|"
    r"(死亡|遇难|身亡)\s*(?P<dead2>\d+)\s*人?|"
    r"(?P<inj>\d+)\s*人?(受伤|重伤|轻伤)|"
    r"(受伤|重伤)\s*(?P<inj2>\d+)\s*人?|"
    r"(?P<miss>\d+)\s*人?(失踪|失联)|"
    r"造成\s*(?P<dead3>\d+)\s*人死亡"
)
_TIME_PATTERNS = [
    re.compile(r"(20\d{2}[-年/]\d{1,2}[-月/]\d{1,2}日?(?:\s*\d{1,2}[:：]\d{2})?)"),
    re.compile(r"(\d{1,2}月\d{1,2}日(?:\s*\d{1,2}[:：]\d{2})?)"),
    re.compile(r"(今日|昨天|昨晚|今晨|刚刚|近24小时|今天下午|今天上午)"),
]
_LOC_RE = re.compile(
    r"([\u4e00-\u9fa5]{2,12}?(?:市|区|县|镇|街道|路|巷|大道|高速|立交|地铁站|机场|车站|小区|工地|商场|医院))"
)
_OFFICIAL_MARKERS = (
    "官方通报", "警方通报", "应急管理局", "消防救援", "新闻发布会",
    "官方回应", "权威发布", "公安机关", "联合调查", "情况通报",
)
_RUMOR_MARKERS = (
    "辟谣", "不实", "谣言", "网传不实", "系谣言", "假消息", "澄清", "真相",
)
_EVENT_MARKERS = (
    "事故", "火灾", "爆炸", "坍塌", "泄漏", "车祸", "追尾", "坠楼",
    "持刀", "打架", "中毒", "溺水", "突发", "爆料", "伤亡",
)


def _clip(text: str, n: int = 400) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    return t[:n]


def _parse_json_maybe(raw: Any) -> Any:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw))
    except Exception:
        return None


def _extract_times(text: str) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()
    for pat in _TIME_PATTERNS:
        for m in pat.finditer(text or ""):
            val = m.group(1).strip()
            if val and val not in seen:
                seen.add(val)
                found.append(val)
    return found[:5]


def _extract_locations(text: str, city_aliases: list[str] | None = None) -> list[str]:
    aliases = [a for a in (city_aliases or []) if a]
    found: list[str] = []
    seen: set[str] = set()
    for m in _LOC_RE.finditer(text or ""):
        val = m.group(1).strip()
        if len(val) < 2 or val in seen:
            continue
        # 过滤过泛词
        if val in ("中国", "我国", "当地", "现场", "网上", "相关"):
            continue
        seen.add(val)
        found.append(val)
    # 城市别名优先置顶
    prioritized = [x for x in found if any(a in x for a in aliases)]
    rest = [x for x in found if x not in prioritized]
    return (prioritized + rest)[:8]


def _extract_casualties(text: str) -> dict[str, Any]:
    dead = inj = miss = None
    for m in _CASUALTY_RE.finditer(text or ""):
        g = m.groupdict()
        for k, dest in (
            ("dead", "dead"), ("dead2", "dead"), ("dead3", "dead"),
            ("inj", "inj"), ("inj2", "inj"),
            ("miss", "miss"),
        ):
            if g.get(k):
                try:
                    n = int(g[k])
                except ValueError:
                    continue
                if dest == "dead":
                    dead = n if dead is None else max(dead, n)
                elif dest == "inj":
                    inj = n if inj is None else max(inj, n)
                else:
                    miss = n if miss is None else max(miss, n)
    return {
        "deaths": dead,
        "injured": inj,
        "missing": miss,
        "mentioned": any(v is not None for v in (dead, inj, miss)),
    }


def extract_event_card(
    text: str = "",
    title: str = "",
    url: str = "",
    source_name: str = "",
    city: str = "成都",
    city_aliases: list[str] | None = None,
    item_json: str = "",
) -> dict[str, Any]:
    """从标题/摘要/正文抽取结构化事件卡。"""
    item = _parse_json_maybe(item_json)
    if isinstance(item, dict):
        # 兼容 fetch / merge / scan item
        if "fetched_pages" in item:
            pages = item.get("fetched_pages") or []
            ok = [p for p in pages if isinstance(p, dict) and p.get("ok")]
            if ok:
                title = title or str(ok[0].get("title") or "")
                url = url or str(ok[0].get("url") or "")
                text = text or "\n".join(str(p.get("content") or "") for p in ok)
            text = text or str(item.get("combined_text") or "")
        else:
            title = title or str(item.get("title") or "")
            url = url or str(item.get("url") or "")
            source_name = source_name or str(item.get("source_name") or "")
            text = text or str(
                item.get("summary") or item.get("content") or item.get("snippet") or ""
            )
            if item.get("items") and isinstance(item["items"], list) and item["items"]:
                first = item["items"][0]
                if isinstance(first, dict):
                    title = title or str(first.get("title") or "")
                    url = url or str(first.get("url") or "")
                    text = text or str(first.get("summary") or first.get("content") or "")

    aliases = city_aliases or [city, city.replace("市", ""), "蓉城"]
    blob = f"{title}\n{text}".strip()
    times = _extract_times(blob)
    locs = _extract_locations(blob, aliases)
    casualties = _extract_casualties(blob)
    has_official = any(m in blob for m in _OFFICIAL_MARKERS)
    has_rumor = any(m in blob for m in _RUMOR_MARKERS)
    is_eventish = any(m in blob for m in _EVENT_MARKERS) or casualties["mentioned"]

    # 事件性质粗分
    if has_rumor:
        nature = "谣言/澄清类"
    elif any(m in blob for m in ("暴雨", "预警", "强对流", "防汛", "气象台")):
        nature = "气象/灾害预警"
    elif is_eventish:
        nature = "事故/突发事件"
    elif any(m in blob for m in ("投诉", "维权", "曝光")):
        nature = "民生投诉/爆料"
    else:
        nature = "一般资讯"

    city_hit = any(a and a in blob for a in aliases)
    summary = _clip(text or title, 180)
    card = {
        "title": _clip(title or (text[:40] if text else "未命名事件"), 120),
        "url": url,
        "source_name": source_name or "未知来源",
        "event_time_candidates": times,
        "event_time": times[0] if times else "",
        "locations": locs,
        "primary_location": locs[0] if locs else (city if city_hit else ""),
        "casualties": casualties,
        "official_bulletin": has_official,
        "rumor_clarification": has_rumor,
        "city_related": city_hit,
        "city": city,
        "event_nature": nature,
        "summary": summary,
        "extracted_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "confidence": _card_confidence(times, locs, casualties, has_official, is_eventish, city_hit),
    }
    return card


def _card_confidence(
    times: list[str],
    locs: list[str],
    casualties: dict,
    has_official: bool,
    is_eventish: bool,
    city_hit: bool,
) -> str:
    score = 0
    if times:
        score += 2
    if locs:
        score += 2
    if casualties.get("mentioned"):
        score += 2
    if has_official:
        score += 2
    if is_eventish:
        score += 1
    if city_hit:
        score += 1
    if score >= 7:
        return "high"
    if score >= 4:
        return "medium"
    return "low"


def extract_event_cards_batch(
    items: list[dict],
    city: str = "成都",
    city_aliases: list[str] | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    for it in (items or [])[: max(1, min(20, limit))]:
        if not isinstance(it, dict):
            continue
        cards.append(
            extract_event_card(
                title=str(it.get("title") or ""),
                text=str(it.get("summary") or it.get("content") or it.get("snippet") or ""),
                url=str(it.get("url") or ""),
                source_name=str(it.get("source_name") or ""),
                city=city,
                city_aliases=city_aliases,
            )
        )
    return cards


# ─── 热榜对照 ─────────────────────────────────────────────

def _http_get_text(url: str, timeout: float = 15) -> str:
    try:
        with httpx.Client(timeout=timeout, follow_redirects=True, headers={
            "User-Agent": _UA,
            "Accept-Language": "zh-CN,zh;q=0.9",
        }) as client:
            r = client.get(url)
            if r.status_code >= 400:
                return ""
            return r.text
    except Exception as e:
        logger.warning("hotlist fetch failed %s: %s", url, e)
        return ""


def _fetch_baidu_hot(limit: int = 20) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    meta = {"source": "baidu_hot", "status": "empty", "portal": "https://top.baidu.com/board?tab=realtime"}
    html = _http_get_text(meta["portal"])
    items: list[dict[str, Any]] = []
    if not html:
        meta["status"] = "fetch_failed"
        return [], meta
    # 页面内嵌 JSON： "word":"xxx"
    words = re.findall(r'"word"\s*:\s*"([^"\\]{2,80})"', html)
    heats = re.findall(r'"hotScore"\s*:\s*"?(\d+)"?', html)
    seen: set[str] = set()
    for i, w in enumerate(words):
        w = w.strip()
        if not w or w in seen:
            continue
        seen.add(w)
        heat = int(heats[i]) if i < len(heats) and heats[i].isdigit() else None
        items.append({
            "rank": len(items) + 1,
            "title": w,
            "heat": heat,
            "url": f"https://www.baidu.com/s?wd={urllib.parse.quote(w)}",
            "platform": "baidu",
        })
        if len(items) >= limit:
            break
    meta["status"] = "ok" if items else "empty"
    meta["count"] = len(items)
    return items, meta


def _fetch_toutiao_hot(limit: int = 20) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    meta = {
        "source": "toutiao_hot",
        "status": "empty",
        "portal": "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc",
    }
    # 尝试公开 board API
    api = "https://www.toutiao.com/hot-event/hot-board/?origin=toutiao_pc"
    text = _http_get_text(api)
    items: list[dict[str, Any]] = []
    if not text:
        meta["status"] = "fetch_failed"
        return [], meta
    try:
        data = json.loads(text)
        rows = data.get("data") or []
        for row in rows:
            if not isinstance(row, dict):
                continue
            title = str(row.get("Title") or row.get("title") or "").strip()
            if not title:
                continue
            items.append({
                "rank": len(items) + 1,
                "title": title,
                "heat": row.get("HotValue") or row.get("hot_value"),
                "url": str(row.get("Url") or row.get("url") or ""),
                "platform": "toutiao",
            })
            if len(items) >= limit:
                break
    except Exception:
        titles = re.findall(r'"Title"\s*:\s*"([^"\\]{4,80})"', text)
        for t in titles:
            items.append({
                "rank": len(items) + 1,
                "title": t,
                "heat": None,
                "url": "",
                "platform": "toutiao",
            })
            if len(items) >= limit:
                break
    meta["status"] = "ok" if items else "empty"
    meta["count"] = len(items)
    return items, meta


def _fetch_weibo_hot_items(limit: int = 20) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """复用 L0 微博热搜抓取。"""
    try:
        from opinion_source_fetchers import fetch_weibo_realtime_hot
    except ImportError:
        from tools.opinion_source_fetchers import fetch_weibo_realtime_hot

    profile = {"aliases": [], "code": "chengdu", "display_name": "成都", "name": "成都"}
    hits, meta = fetch_weibo_realtime_hot("热点 监测", profile, 24, limit)
    items = []
    for i, h in enumerate(hits[:limit]):
        items.append({
            "rank": h.get("rank") or (i + 1),
            "title": h.get("title") or "",
            "heat": h.get("heat_hint"),
            "url": h.get("url") or "",
            "platform": "weibo",
        })
    return items, {
        "source": "weibo_hot",
        "status": meta.get("status"),
        "portal": meta.get("portal_url"),
        "count": len(items),
    }


def _local_score(title: str, aliases: list[str], event_terms: tuple[str, ...]) -> dict[str, Any]:
    blob = title or ""
    alias_hit = [a for a in aliases if a and a in blob]
    event_hit = [t for t in event_terms if t in blob]
    score = len(alias_hit) * 3 + len(event_hit)
    # 弱相关：四川/盆地等
    if any(x in blob for x in ("四川", "川渝", "盆地")) and not alias_hit:
        score += 1
    return {
        "score": score,
        "alias_hit": alias_hit,
        "event_hit": event_hit,
        "local_related": bool(alias_hit) or (score >= 2 and any(x in blob for x in ("四川", "成都", "蓉"))),
    }


_DEFAULT_EVENT_TERMS = (
    "事故", "火灾", "爆炸", "车祸", "坍塌", "泄漏", "暴雨", "预警",
    "地震", "辟谣", "通报", "伤亡", "突发", "救援",
)


def compare_hotlists(
    city: str = "成都",
    city_aliases: list[str] | None = None,
    limit_per_board: int = 15,
    boards: str = "weibo,baidu,toutiao",
) -> dict[str, Any]:
    """对照微博/百度/头条热榜与目标城市关联度。"""
    aliases = city_aliases or [city, city.replace("市", ""), "蓉城"]
    wanted = {b.strip().lower() for b in (boards or "weibo,baidu,toutiao").split(",") if b.strip()}
    board_results: dict[str, Any] = {}
    all_rows: list[dict[str, Any]] = []

    if "weibo" in wanted:
        items, meta = _fetch_weibo_hot_items(limit_per_board)
        board_results["weibo"] = {"meta": meta, "count": len(items)}
        all_rows.extend(items)
    if "baidu" in wanted:
        items, meta = _fetch_baidu_hot(limit_per_board)
        board_results["baidu"] = {"meta": meta, "count": len(items)}
        all_rows.extend(items)
    if "toutiao" in wanted:
        items, meta = _fetch_toutiao_hot(limit_per_board)
        board_results["toutiao"] = {"meta": meta, "count": len(items)}
        all_rows.extend(items)

    local_related: list[dict[str, Any]] = []
    national_other: list[dict[str, Any]] = []
    for row in all_rows:
        scored = _local_score(str(row.get("title") or ""), aliases, _DEFAULT_EVENT_TERMS)
        enriched = {**row, **scored}
        if scored["local_related"]:
            local_related.append(enriched)
        else:
            national_other.append(enriched)

    local_related.sort(key=lambda x: (-int(x.get("score") or 0), int(x.get("rank") or 99)))
    # 去重标题
    def _dedupe(rows: list[dict]) -> list[dict]:
        seen: set[str] = set()
        out: list[dict] = []
        for r in rows:
            k = str(r.get("title") or "")[:40]
            if not k or k in seen:
                continue
            seen.add(k)
            out.append(r)
        return out

    local_related = _dedupe(local_related)
    national_other = _dedupe(national_other)

    comparison_table = []
    for r in local_related[:10]:
        comparison_table.append({
            "platform": r.get("platform"),
            "rank": r.get("rank"),
            "title": r.get("title"),
            "relation": "本地相关",
            "score": r.get("score"),
            "hits": "、".join((r.get("alias_hit") or []) + (r.get("event_hit") or [])),
        })
    for r in national_other[:8]:
        comparison_table.append({
            "platform": r.get("platform"),
            "rank": r.get("rank"),
            "title": r.get("title"),
            "relation": "全国热/弱相关",
            "score": r.get("score"),
            "hits": "",
        })

    return {
        "city": city,
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "boards": board_results,
        "local_related_count": len(local_related),
        "national_count": len(national_other),
        "local_related": local_related[:15],
        "national_hot": national_other[:20],
        "comparison_table": comparison_table,
        "summary": (
            f"{city}热榜对照：本地相关 {len(local_related)} 条，"
            f"全国热/其它 {len(national_other)} 条；"
            f"看板状态 "
            + "，".join(
                f"{k}={v.get('meta', {}).get('status') or v.get('count')}"
                for k, v in board_results.items()
            )
        ),
    }
