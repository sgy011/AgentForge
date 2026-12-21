# -*- coding: utf-8 -*-
"""社区推荐三期：多路召回 → 特征精排 → 多样性（供 local_community 调用）。"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from config import (
    COMMUNITY_PREF_WEIGHT,
    COMMUNITY_RANKER_PATH,
    COMMUNITY_RECALL_MERGE,
    COMMUNITY_RECALL_PER_CHANNEL,
)

FEATURE_NAMES = [
    "hot_score",
    "log_like",
    "log_reply",
    "log_view",
    "age_h",
    "is_project",
    "has_attach",
    "body_len_norm",
    "pref_match",
    "author_fans_norm",
    "user_activity_norm",
    "hour_sin",
    "hour_cos",
    "is_weekend",
    "src_hot",
    "src_pref",
    "src_cf",
    "src_follow_ext",
    "not_interested",
]

# 无训练模型时的默认线性权重（启发式，可被 JSON 覆盖）
_DEFAULT_WEIGHTS = {
    "bias": 0.0,
    "hot_score": 1.0,
    "log_like": 0.15,
    "log_reply": 0.25,
    "log_view": 0.05,
    "age_h": -0.02,
    "is_project": 0.2,
    "has_attach": 0.1,
    "body_len_norm": 0.05,
    "pref_match": 0.9,
    "author_fans_norm": 0.15,
    "user_activity_norm": 0.05,
    "hour_sin": 0.0,
    "hour_cos": 0.0,
    "is_weekend": 0.05,
    "src_hot": 0.1,
    "src_pref": 0.25,
    "src_cf": 0.35,
    "src_follow_ext": 0.3,
    "not_interested": -3.0,
}

_ranker_cache: Dict[str, Any] = {"mtime": None, "model": None}


def _now() -> int:
    return int(time.time())


def _log1p(x: float) -> float:
    return math.log1p(max(0.0, float(x)))


def load_ranker(path: Optional[str] = None) -> Dict[str, Any]:
    """加载精排模型：优先 LightGBM .txt；否则 JSON 线性权重。"""
    p = Path(path or COMMUNITY_RANKER_PATH)
    mtime = p.stat().st_mtime if p.is_file() else None
    if _ranker_cache["model"] is not None and _ranker_cache["mtime"] == mtime:
        return _ranker_cache["model"]

    model: Dict[str, Any] = {
        "type": "linear",
        "weights": dict(_DEFAULT_WEIGHTS),
        "path": str(p),
    }
    if p.is_file():
        if p.suffix.lower() in (".txt", ".model") or p.name.endswith(".lgb.txt"):
            try:
                import lightgbm as lgb  # type: ignore

                booster = lgb.Booster(model_file=str(p))
                model = {"type": "lightgbm", "booster": booster, "path": str(p)}
            except Exception:
                pass
        if model["type"] == "linear":
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("weights"):
                    w = dict(_DEFAULT_WEIGHTS)
                    w.update({k: float(v) for k, v in data["weights"].items()})
                    model = {
                        "type": "linear",
                        "weights": w,
                        "path": str(p),
                        "version": data.get("version") or "linear_v1",
                    }
            except Exception:
                pass

    _ranker_cache["mtime"] = mtime
    _ranker_cache["model"] = model
    return model


def score_features(feats: Dict[str, float], model: Optional[Dict[str, Any]] = None) -> float:
    m = model or load_ranker()
    if m.get("type") == "lightgbm" and m.get("booster") is not None:
        try:
            row = [float(feats.get(n, 0.0)) for n in FEATURE_NAMES]
            pred = m["booster"].predict([row])
            return float(pred[0])
        except Exception:
            pass
    w = m.get("weights") or _DEFAULT_WEIGHTS
    s = float(w.get("bias", 0.0))
    for name in FEATURE_NAMES:
        s += float(w.get(name, 0.0)) * float(feats.get(name, 0.0))
    return s


def build_features(
    post: Dict[str, Any],
    *,
    prefs: Dict[str, float],
    sources: Set[str],
    author_fans: int,
    user_activity: float,
    not_interested: bool,
    now_ts: Optional[int] = None,
) -> Dict[str, float]:
    ts = int(now_ts or _now())
    created = int(post.get("created_at") or ts)
    age_h = max(0.0, (ts - created) / 3600.0)
    body = post.get("body") or post.get("content") or ""
    body_len = len(body)
    lt = time.localtime(ts)
    hour = float(lt.tm_hour)
    is_weekend = 1.0 if lt.tm_wday >= 5 else 0.0
    cat = post.get("category") or "其他"
    pref = float(prefs.get(cat, 0.0))
    alpha = max(0.0, min(1.0, COMMUNITY_PREF_WEIGHT))
    return {
        "hot_score": float(post.get("hot_score") or 0.0),
        "log_like": _log1p(post.get("like_count") or 0),
        "log_reply": _log1p(post.get("reply_count") or 0),
        "log_view": _log1p(post.get("view_count") or 0),
        "age_h": age_h,
        "is_project": 1.0 if (post.get("post_type") == "project") else 0.0,
        "has_attach": 1.0
        if (post.get("attachment_name") or post.get("project_link"))
        else 0.0,
        "body_len_norm": min(1.0, body_len / 2000.0),
        "pref_match": pref * (0.5 + 0.5 * alpha),
        "author_fans_norm": min(1.0, _log1p(author_fans) / 5.0),
        "user_activity_norm": min(1.0, float(user_activity)),
        "hour_sin": math.sin(2 * math.pi * hour / 24.0),
        "hour_cos": math.cos(2 * math.pi * hour / 24.0),
        "is_weekend": is_weekend,
        "src_hot": 1.0 if "hot" in sources else 0.0,
        "src_pref": 1.0 if "pref" in sources else 0.0,
        "src_cf": 1.0 if "cf" in sources else 0.0,
        "src_follow_ext": 1.0 if "follow_ext" in sources else 0.0,
        "not_interested": 1.0 if not_interested else 0.0,
    }


def _apply_filters(
    where: List[str],
    params: List[Any],
    category: Optional[str],
    post_type: Optional[str],
) -> None:
    where.append("COALESCE(p.hidden,0)=0")
    if category and category not in ("", "全部"):
        where.append("p.category=?")
        params.append(category)
    if post_type and post_type not in ("", "all", "全部"):
        where.append("p.post_type=?")
        params.append(post_type)


def recall_hot(
    con,
    *,
    hours: int,
    limit: int,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
) -> List[int]:
    since = _now() - max(1, hours) * 3600
    where: List[str] = ["p.created_at>=?"]
    params: List[Any] = [since]
    _apply_filters(where, params, category, post_type)
    sql = (
        "SELECT p.id FROM posts p WHERE "
        + " AND ".join(where)
        + " ORDER BY COALESCE(p.hot_score,0) DESC, p.id DESC LIMIT ?"
    )
    params.append(max(1, limit))
    return [int(r[0]) for r in con.execute(sql, params).fetchall()]


def recall_pref(
    con,
    *,
    top_categories: List[str],
    limit: int,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
) -> List[int]:
    cats = [c for c in top_categories if c and c != "全部"]
    if category and category not in ("", "全部"):
        cats = [category]
    if not cats:
        return []
    where: List[str] = [
        f"p.category IN ({','.join('?' * len(cats))})",
    ]
    params: List[Any] = list(cats)
    _apply_filters(where, params, None, post_type)
    sql = (
        "SELECT p.id FROM posts p WHERE "
        + " AND ".join(where)
        + " ORDER BY p.created_at DESC LIMIT ?"
    )
    params.append(max(1, limit))
    return [int(r[0]) for r in con.execute(sql, params).fetchall()]


def recall_item_cf(
    con,
    *,
    user_id: int,
    limit: int,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
) -> List[int]:
    """简易 item-CF：我赞过的帖 → 其他用户也赞过 → 他们还赞的帖。"""
    liked = [
        int(r[0])
        for r in con.execute(
            "SELECT post_id FROM post_likes WHERE user_id=? ORDER BY created_at DESC LIMIT 40",
            (int(user_id),),
        ).fetchall()
    ]
    if not liked:
        return []
    ph = ",".join("?" * len(liked))
    peers = [
        int(r[0])
        for r in con.execute(
            f"SELECT DISTINCT user_id FROM post_likes "
            f"WHERE post_id IN ({ph}) AND user_id<>? LIMIT 80",
            (*liked, int(user_id)),
        ).fetchall()
    ]
    if not peers:
        return []
    ph_u = ",".join("?" * len(peers))
    where: List[str] = [
        f"pl.user_id IN ({ph_u})",
        f"pl.post_id NOT IN ({ph})",
        "COALESCE(p.hidden,0)=0",
        "NOT EXISTS (SELECT 1 FROM post_likes ml WHERE ml.user_id=? AND ml.post_id=p.id)",
    ]
    params: List[Any] = [*peers, *liked, int(user_id)]
    if category and category not in ("", "全部"):
        where.append("p.category=?")
        params.append(category)
    if post_type and post_type not in ("", "all", "全部"):
        where.append("p.post_type=?")
        params.append(post_type)
    sql = (
        "SELECT p.id, COUNT(*) AS c FROM post_likes pl "
        "JOIN posts p ON p.id=pl.post_id WHERE "
        + " AND ".join(where)
        + " GROUP BY p.id ORDER BY c DESC, p.id DESC LIMIT ?"
    )
    params.append(max(1, limit))
    return [int(r[0]) for r in con.execute(sql, params).fetchall()]


def recall_follow_ext(
    con,
    *,
    user_id: int,
    limit: int,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
) -> List[int]:
    """关注扩展：关注的人赞过/回复过，但作者本人未关注。"""
    followees = [
        int(r[0])
        for r in con.execute(
            "SELECT followee_id FROM follows WHERE follower_id=?",
            (int(user_id),),
        ).fetchall()
    ]
    if not followees:
        return []
    ph = ",".join("?" * len(followees))
    where: List[str] = [
        f"(EXISTS (SELECT 1 FROM post_likes pl WHERE pl.post_id=p.id AND pl.user_id IN ({ph}))"
        f" OR EXISTS (SELECT 1 FROM replies rp WHERE rp.post_id=p.id AND rp.user_id IN ({ph})))",
        "COALESCE(p.hidden,0)=0",
        "p.user_id IS NOT NULL",
        f"p.user_id NOT IN ({ph})",
        "NOT EXISTS (SELECT 1 FROM follows f2 WHERE f2.follower_id=? AND f2.followee_id=p.user_id)",
    ]
    params: List[Any] = [*followees, *followees, *followees, int(user_id)]
    if category and category not in ("", "全部"):
        where.append("p.category=?")
        params.append(category)
    if post_type and post_type not in ("", "all", "全部"):
        where.append("p.post_type=?")
        params.append(post_type)
    sql = (
        "SELECT p.id FROM posts p WHERE "
        + " AND ".join(where)
        + " ORDER BY COALESCE(p.hot_score,0) DESC, p.id DESC LIMIT ?"
    )
    params.append(max(1, limit))
    return [int(r[0]) for r in con.execute(sql, params).fetchall()]


def multi_recall(
    con,
    *,
    user_id: Optional[int],
    prefs: Dict[str, float],
    category: Optional[str] = None,
    post_type: Optional[str] = None,
    per_channel: Optional[int] = None,
    merge_limit: Optional[int] = None,
) -> Tuple[List[int], Dict[int, Set[str]]]:
    """多路召回合并；返回有序 id 列表与来源标记。"""
    n = max(10, int(per_channel or COMMUNITY_RECALL_PER_CHANNEL))
    merge_n = max(n, int(merge_limit or COMMUNITY_RECALL_MERGE))
    sources: Dict[int, Set[str]] = {}

    def add(ids: List[int], tag: str) -> None:
        for i in ids:
            sources.setdefault(int(i), set()).add(tag)

    add(recall_hot(con, hours=24, limit=n, category=category, post_type=post_type), "hot")
    add(recall_hot(con, hours=72, limit=max(20, n // 2), category=category, post_type=post_type), "hot")

    if prefs:
        top_cats = sorted(prefs.keys(), key=lambda c: prefs[c], reverse=True)[:5]
        add(
            recall_pref(
                con,
                top_categories=top_cats,
                limit=n,
                category=category,
                post_type=post_type,
            ),
            "pref",
        )
    if user_id:
        add(
            recall_item_cf(
                con, user_id=int(user_id), limit=n, category=category, post_type=post_type
            ),
            "cf",
        )
        add(
            recall_follow_ext(
                con, user_id=int(user_id), limit=n, category=category, post_type=post_type
            ),
            "follow_ext",
        )

    # 冷启动兜底：再取一批全局热门
    if len(sources) < merge_n // 4:
        add(
            recall_hot(con, hours=24 * 30, limit=n, category=category, post_type=post_type),
            "hot",
        )

    # 排序启发：多路命中优先
    ordered = sorted(
        sources.keys(),
        key=lambda pid: (-len(sources[pid]), -pid),
    )
    return ordered[:merge_n], sources


def user_context(con, user_id: Optional[int]) -> Dict[str, Any]:
    if not user_id:
        return {"activity": 0.0, "not_interested": set(), "author_fans": {}}
    uid = int(user_id)
    likes = int(
        con.execute(
            "SELECT COUNT(*) FROM post_likes WHERE user_id=?", (uid,)
        ).fetchone()[0]
    )
    replies = int(
        con.execute(
            "SELECT COUNT(*) FROM replies WHERE user_id=?", (uid,)
        ).fetchone()[0]
    )
    follows = int(
        con.execute(
            "SELECT COUNT(*) FROM follows WHERE follower_id=?", (uid,)
        ).fetchone()[0]
    )
    activity = min(1.0, (likes + 2 * replies + follows) / 30.0)
    neg = {
        int(r[0])
        for r in con.execute(
            "SELECT post_id FROM user_not_interested WHERE user_id=?",
            (uid,),
        ).fetchall()
    }
    return {"activity": activity, "not_interested": neg, "author_fans": {}}


def author_fan_counts(con, author_ids: List[Optional[int]]) -> Dict[int, int]:
    ids = sorted({int(a) for a in author_ids if a is not None})
    if not ids:
        return {}
    ph = ",".join("?" * len(ids))
    rows = con.execute(
        f"SELECT followee_id, COUNT(*) AS c FROM follows "
        f"WHERE followee_id IN ({ph}) GROUP BY followee_id",
        ids,
    ).fetchall()
    return {int(r[0]): int(r[1]) for r in rows}
