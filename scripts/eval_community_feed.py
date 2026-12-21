# -*- coding: utf-8 -*-
"""社区 Feed 离线评估骨架（计划一）。

用法::

    python scripts/eval_community_feed.py
    python scripts/eval_community_feed.py --limit 40 --json logs/community_feed_eval.json

输出多样性指标：作者覆盖、类目覆盖、作者相邻重复率、类目连击超限率。
有标注文件时可算简易 Precision@K（可选）。
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _diversity_metrics(posts: List[Dict[str, Any]], *, author_gap: int, cat_streak: int) -> Dict[str, Any]:
    n = len(posts) or 1
    authors = [p.get("user_id") for p in posts]
    cats = [p.get("category") or "其他" for p in posts]
    author_adjacent = 0
    for i in range(1, len(authors)):
        window = authors[max(0, i - author_gap) : i]
        if authors[i] is not None and authors[i] in window:
            author_adjacent += 1
    streak_violations = 0
    streak = 0
    last = None
    for c in cats:
        if c == last:
            streak += 1
        else:
            last = c
            streak = 1
        if streak > cat_streak:
            streak_violations += 1
    return {
        "n": len(posts),
        "unique_authors": len({a for a in authors if a is not None}),
        "unique_categories": len(set(cats)),
        "author_coverage": round(len({a for a in authors if a is not None}) / n, 4),
        "category_coverage": round(len(set(cats)) / n, 4),
        "author_adjacent_repeat_rate": round(author_adjacent / max(1, len(posts) - 1), 4)
        if len(posts) > 1
        else 0.0,
        "category_streak_violation_rate": round(streak_violations / n, 4),
        "category_hist": dict(Counter(cats)),
    }


def _precision_at_k(
    posts: List[Dict[str, Any]],
    relevant_ids: Optional[set],
    *,
    k: int,
) -> Optional[float]:
    if not relevant_ids:
        return None
    top = posts[:k]
    if not top:
        return 0.0
    hit = sum(1 for p in top if int(p.get("id") or 0) in relevant_ids)
    return round(hit / len(top), 4)


def main() -> int:
    ap = argparse.ArgumentParser(description="Community feed offline eval skeleton")
    ap.add_argument("--limit", type=int, default=40)
    ap.add_argument("--user-id", type=int, default=0)
    ap.add_argument("--labels", default="", help="可选 JSON：{relevant_post_ids:[...]}")
    ap.add_argument("--json", dest="json_out", default="")
    args = ap.parse_args()

    from config import COMMUNITY_AUTHOR_GAP, COMMUNITY_CATEGORY_STREAK
    from services import local_community as lc

    lc.init_db()
    feed = lc.feed_recommend(
        user_id=int(args.user_id) if args.user_id else None,
        page=1,
        page_size=max(1, min(int(args.limit), 50)),
    )
    posts = feed.get("posts") or []
    metrics = _diversity_metrics(
        posts,
        author_gap=max(1, int(COMMUNITY_AUTHOR_GAP)),
        cat_streak=max(1, int(COMMUNITY_CATEGORY_STREAK)),
    )
    relevant = None
    if args.labels:
        lab = json.loads(Path(args.labels).read_text(encoding="utf-8"))
        relevant = {int(x) for x in (lab.get("relevant_post_ids") or [])}
    p_at = {
        "p@5": _precision_at_k(posts, relevant, k=5),
        "p@10": _precision_at_k(posts, relevant, k=10),
    }
    # 验收阈值：相邻作者重复 < 0.35；类目连击违规 < 0.25（样本够时）
    gates = {
        "author_adjacent_ok": metrics["author_adjacent_repeat_rate"] <= 0.35
        or metrics["n"] < 5,
        "category_streak_ok": metrics["category_streak_violation_rate"] <= 0.25
        or metrics["n"] < 5,
    }
    ok = all(gates.values())
    out: Dict[str, Any] = {
        "ok": ok,
        "algo": feed.get("algo"),
        "corpus_total": feed.get("corpus_total"),
        "diversity": metrics,
        "precision": p_at,
        "gates": gates,
        "post_ids": [int(p["id"]) for p in posts],
    }
    text = json.dumps(out, ensure_ascii=False, indent=2)
    print(text)
    if args.json_out:
        path = Path(args.json_out)
        if not path.is_absolute():
            path = ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print("wrote", path)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
