# -*- coding: utf-8 -*-
"""今日 AI 动态：日期/内容评分 + 用户兴趣 / 相近用户群体重排。"""
from __future__ import annotations

import logging
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

CN_TZ = timezone(timedelta(hours=8), name="CST")

# 社区类目 → 资讯类目（用于兴趣对齐）
_COMMUNITY_TO_NEWS: Dict[str, Tuple[str, ...]] = {
    "机器学习": ("research_paper", "community_hot"),
    "深度学习": ("research_paper", "product_release", "opensource"),
    "自然语言处理": ("research_paper", "product_release", "community_hot"),
    "计算机视觉": ("research_paper", "product_release"),
    "强化学习": ("research_paper", "opensource"),
    "数据挖掘": ("research_paper", "community_hot"),
    "知识图谱": ("research_paper", "opensource"),
    "语音识别": ("product_release", "research_paper"),
    "推荐系统": ("research_paper", "product_release"),
    "大模型与AIGC": ("product_release", "research_paper", "opensource", "funding", "community_hot"),
    "实训交流": ("community_hot", "opensource"),
    "其他": ("community_hot",),
}

_NEWS_CAT_ALIASES = {
    "产品发布": "product_release",
    "研究论文": "research_paper",
    "融资商业": "funding",
    "开源项目": "opensource",
    "监管政策": "regulation",
    "社区热点": "community_hot",
}

# 标题关键词 → 资讯类目加权（补社区偏好）
_TITLE_INTEREST_RULES: List[Tuple[str, re.Pattern]] = [
    ("product_release", re.compile(r"(?i)发布|上线|推出|开源|GPT|Claude|Gemini|DeepSeek|Qwen|模型")),
    ("research_paper", re.compile(r"(?i)论文|研究|arxiv|benchmark|评测|Oral|EMNLP|NeurIPS|ICLR")),
    ("funding", re.compile(r"融资|估值|IPO|收购|投资|收购")),
    ("regulation", re.compile(r"监管|政策|法案|合规|禁令")),
    ("opensource", re.compile(r"(?i)开源|GitHub|Hugging\s*Face|仓库")),
]


def _now_cn() -> datetime:
    return datetime.now(CN_TZ)


def _parse_dt(raw: str) -> Optional[datetime]:
    s = (raw or "").strip()
    if not s:
        return None
    try:
        from email.utils import parsedate_to_datetime

        dt = parsedate_to_datetime(s)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=CN_TZ)
            return dt.astimezone(CN_TZ)
    except Exception:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=CN_TZ)
        return dt.astimezone(CN_TZ)
    except Exception:
        return None


def freshness_score(published: str = "", date: str = "") -> float:
    """越新越高：0~1。优先 published，否则用 date（YYYY-MM-DD）。"""
    dt = _parse_dt(published)
    if dt is None and date:
        try:
            dt = datetime.strptime(date[:10], "%Y-%m-%d").replace(tzinfo=CN_TZ)
        except Exception:
            dt = None
    if dt is None:
        return 0.45  # 未知时间中性分
    hours = max(0.0, (_now_cn() - dt).total_seconds() / 3600.0)
    # 24h 内接近 1，72h 约 0.35，之后缓降
    return float(math.exp(-hours / 36.0))


def content_score(item: Dict[str, Any]) -> float:
    """内容质量启发分 0~1：摘要完整度、标题信息量、热度、权威源。"""
    title = str(item.get("title") or "")
    summary = str(item.get("summary") or item.get("detail") or item.get("content") or "")
    heat = float(item.get("heat") or 0)
    source = str(item.get("source") or "")
    url = str(item.get("url") or "")

    score = 0.25
    # 标题长度适中
    tl = len(title.strip())
    if 12 <= tl <= 80:
        score += 0.15
    elif tl > 8:
        score += 0.08
    # 摘要
    sl = len(summary.strip())
    if sl >= 80:
        score += 0.22
    elif sl >= 30:
        score += 0.12
    # 热度（深度搜索/HN 点赞等）
    if heat > 0:
        score += min(0.18, math.log1p(heat) / 12.0)
    # 权威中文源微加成
    if source in ("新智元", "量子位", "钛媒体", "IT之家"):
        score += 0.08
    if "aiera.com.cn" in url or "qbitai.com" in url:
        score += 0.04
    # AI 强信号
    if re.search(r"(?i)GPT|Claude|Gemini|LLM|大模型|OpenAI|Anthropic", title + summary):
        score += 0.08
    return float(min(1.0, score))


def base_rank_score(item: Dict[str, Any]) -> float:
    """入库/列表默认分：日期 55% + 内容 45%。"""
    fresh = freshness_score(
        str(item.get("published") or item.get("time") or ""),
        str(item.get("date") or ""),
    )
    cont = content_score(item)
    return 0.55 * fresh + 0.45 * cont


def _norm_news_cat(cat: str) -> str:
    c = (cat or "").strip()
    if c in _NEWS_CAT_ALIASES:
        return _NEWS_CAT_ALIASES[c]
    if c in (
        "product_release",
        "research_paper",
        "funding",
        "opensource",
        "regulation",
        "community_hot",
    ):
        return c
    return "community_hot"


def community_prefs_to_news_prefs(comm_prefs: Dict[str, float]) -> Dict[str, float]:
    """把社区类目偏好映射到资讯类目权重。"""
    out: Dict[str, float] = {}
    for cat, w in (comm_prefs or {}).items():
        if cat == "全部" or w <= 0:
            continue
        for news_cat in _COMMUNITY_TO_NEWS.get(cat, ("community_hot",)):
            out[news_cat] = out.get(news_cat, 0.0) + float(w)
    if not out:
        return {}
    mx = max(out.values()) or 1.0
    return {k: v / mx for k, v in out.items()}


def get_user_news_prefs(user_id: Optional[int]) -> Dict[str, float]:
    if not user_id:
        return {}
    try:
        from services.local_community import get_category_prefs

        return community_prefs_to_news_prefs(get_category_prefs(int(user_id)))
    except Exception as e:
        logger.debug("load user prefs failed: %s", e)
        return {}


def _load_all_category_prefs() -> Dict[int, Dict[str, float]]:
    try:
        from services.local_community import COMMUNITY_DB
        import sqlite3

        con = sqlite3.connect(str(COMMUNITY_DB), timeout=15)
        con.row_factory = sqlite3.Row
        try:
            rows = con.execute(
                "SELECT user_id, category, score FROM user_category_pref"
            ).fetchall()
        finally:
            con.close()
    except Exception as e:
        logger.debug("category prefs load failed: %s", e)
        return {}
    by_user: Dict[int, Dict[str, float]] = {}
    for r in rows:
        uid = int(r["user_id"])
        by_user.setdefault(uid, {})[str(r["category"])] = float(r["score"] or 0)
    return by_user


def _norm_pref_vec(d: Dict[str, float]) -> Dict[str, float]:
    if not d:
        return {}
    mx = max(d.values()) or 1.0
    return {k: v / mx for k, v in d.items() if k != "全部"}


def similar_users_category_prefs(user_id: Optional[int], *, top_k: int = 8) -> Dict[str, float]:
    """相近用户的社区类目偏好（未映射到资讯类目）。"""
    if not user_id:
        return {}
    by_user = _load_all_category_prefs()
    me = by_user.get(int(user_id)) or {}
    if not me or len(by_user) < 2:
        return {}
    me_v = _norm_pref_vec(me)
    keys = set(me_v)
    for d in by_user.values():
        keys.update(_norm_pref_vec(d).keys())

    def cos(a: Dict[str, float], b: Dict[str, float]) -> float:
        bv = _norm_pref_vec(b)
        dot = sum(a.get(k, 0.0) * bv.get(k, 0.0) for k in keys)
        na = math.sqrt(sum(v * v for v in a.values())) or 1.0
        nb = math.sqrt(sum(v * v for v in bv.values())) or 1.0
        return dot / (na * nb)

    peers: List[Tuple[float, int]] = []
    for uid, prefs in by_user.items():
        if uid == int(user_id):
            continue
        sim = cos(me_v, prefs)
        if sim >= 0.25:
            peers.append((sim, uid))
    peers.sort(reverse=True)
    peers = peers[: max(1, min(top_k, 20))]
    if not peers:
        return {}
    acc: Dict[str, float] = {}
    wsum = 0.0
    for sim, uid in peers:
        for k, v in _norm_pref_vec(by_user[uid]).items():
            acc[k] = acc.get(k, 0.0) + sim * v
        wsum += sim
    if wsum <= 0 or not acc:
        return {}
    acc = {k: v / wsum for k, v in acc.items()}
    mx = max(acc.values()) or 1.0
    return {k: v / mx for k, v in acc.items()}


def similar_users_news_prefs(user_id: Optional[int], *, top_k: int = 8) -> Dict[str, float]:
    """取偏好向量相近的用户，聚合他们的资讯类目兴趣。"""
    peers = similar_users_category_prefs(user_id, top_k=top_k)
    if not peers:
        return {}
    return community_prefs_to_news_prefs(peers)


def blended_community_prefs(user_id: Optional[int]) -> Dict[str, float]:
    """个人社区偏好 70% + 相近用户 30%。"""
    if not user_id:
        return {}
    try:
        from services.local_community import get_category_prefs

        me = _norm_pref_vec(get_category_prefs(int(user_id)))
    except Exception:
        me = {}
    peers = similar_users_category_prefs(user_id)
    return blend_prefs(me, peers)


def blend_prefs(user: Dict[str, float], peers: Dict[str, float]) -> Dict[str, float]:
    """个人 70% + 相近群体 30%。"""
    keys = set(user) | set(peers)
    if not keys:
        return {}
    out = {k: 0.7 * user.get(k, 0.0) + 0.3 * peers.get(k, 0.0) for k in keys}
    mx = max(out.values()) or 1.0
    return {k: v / mx for k, v in out.items()}


def interest_boost(item: Dict[str, Any], prefs: Dict[str, float]) -> float:
    if not prefs:
        return 0.0
    cat = _norm_news_cat(str(item.get("category") or item.get("category_zh") or ""))
    boost = 0.55 * float(prefs.get(cat, 0.0))
    title = str(item.get("title") or "")
    body = str(item.get("summary") or "")
    blob = title + " " + body
    for news_cat, rx in _TITLE_INTEREST_RULES:
        if prefs.get(news_cat, 0) > 0.15 and rx.search(blob):
            boost += 0.12 * prefs[news_cat]
    return float(min(0.85, boost))


def select_by_score(
    items: List[Dict[str, Any]],
    *,
    limit: int,
    prefs: Optional[Dict[str, float]] = None,
    max_per_source: int = 8,
) -> List[Dict[str, Any]]:
    """按 base+兴趣分排序，并限制单源占比，避免一家独占。"""
    lim = max(1, min(int(limit or 30), 80))
    prefs = prefs or {}
    scored: List[Tuple[float, Dict[str, Any]]] = []
    for it in items:
        base = float(it.get("score_base") or 0.0)
        if base <= 0:
            base = base_rank_score(it)
        total = base + interest_boost(it, prefs)
        row = dict(it)
        row["score_base"] = round(base, 4)
        row["score"] = round(total, 4)
        scored.append((total, row))
    scored.sort(key=lambda x: (-x[0], str(x[1].get("title") or "")))

    out: List[Dict[str, Any]] = []
    seen_title: set = set()
    src_count: Dict[str, int] = {}
    # 两轮：先受 max_per_source 约束，不够再放宽
    for cap in (max_per_source, max_per_source * 2, 99):
        if len(out) >= lim:
            break
        for _sc, row in scored:
            if len(out) >= lim:
                break
            title = str(row.get("title") or "").strip().lower()
            if not title or title in seen_title:
                continue
            src = str(row.get("source") or "") or "_"
            if src_count.get(src, 0) >= cap:
                continue
            seen_title.add(title)
            src_count[src] = src_count.get(src, 0) + 1
            out.append(row)
    return out


def rank_for_user(
    articles: List[Dict[str, Any]],
    *,
    user_id: Optional[int] = None,
    limit: int = 30,
) -> Dict[str, Any]:
    """对候选资讯做个性化重排。返回 articles + 调试元信息。"""
    user_prefs = get_user_news_prefs(user_id)
    peer_prefs = similar_users_news_prefs(user_id) if user_id else {}
    prefs = blend_prefs(user_prefs, peer_prefs)
    ranked = select_by_score(list(articles or []), limit=limit, prefs=prefs)
    return {
        "articles": ranked,
        "personalized": bool(user_id and prefs),
        "pref_cats": sorted(prefs.keys(), key=lambda k: -prefs[k])[:5],
        "has_peer_signal": bool(peer_prefs),
    }
