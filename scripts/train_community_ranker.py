# -*- coding: utf-8 -*-
"""离线训练社区精排模型。

样本：events 中 impress 为曝光，view/like/reply 为正样本（加权）。
输出默认 JSON 线性权重；若安装了 lightgbm 且 --lgbm，则落盘 Booster。

用法：
  python scripts/train_community_ranker.py
  python scripts/train_community_ranker.py --lgbm
  python scripts/train_community_ranker.py --out workspace/models/community_ranker.json
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import COMMUNITY_RANKER_PATH, WORKSPACE  # noqa: E402
from services import community_feed_v3 as v3  # noqa: E402
from services import local_community as lc  # noqa: E402


LABEL_WEIGHT = {"view": 1.0, "like": 3.0, "reply": 4.0, "not_interested": -2.0}


def _build_samples(days: int = 30):
    lc.init_db()
    since = lc._now() - max(1, days) * 86400
    with lc._conn() as con:
        events = con.execute(
            "SELECT user_id, post_id, event_type, created_at FROM events "
            "WHERE created_at>=? AND user_id IS NOT NULL AND post_id IS NOT NULL",
            (since,),
        ).fetchall()
        posts = {
            int(r["id"]): dict(r)
            for r in con.execute(
                "SELECT p.*, (SELECT COUNT(*) FROM replies r WHERE r.post_id=p.id) AS reply_count "
                "FROM posts p"
            ).fetchall()
        }
        prefs_all = defaultdict(dict)
        for r in con.execute("SELECT user_id, category, score FROM user_category_pref"):
            prefs_all[int(r["user_id"])][str(r["category"])] = float(r["score"] or 0)

    # 用户×帖：曝光集合与正样本
    impressed = defaultdict(set)
    positives = defaultdict(dict)  # (uid,pid) -> weight
    for e in events:
        uid, pid = e["user_id"], e["post_id"]
        if uid is None or pid is None:
            continue
        et = e["event_type"] or ""
        if et == "impress":
            impressed[int(uid)].add(int(pid))
        elif et in LABEL_WEIGHT:
            key = (int(uid), int(pid))
            positives[key] = max(positives.get(key, 0.0), float(LABEL_WEIGHT[et]))

    X: list = []
    y: list = []
    w: list = []
    for (uid, pid), weight in positives.items():
        post = posts.get(pid)
        if not post:
            continue
        # 归一化偏好
        raw = prefs_all.get(uid) or {}
        prefs = {}
        if raw:
            mx = max(raw.values()) or 1.0
            prefs = {k: max(0.0, v) / mx for k, v in raw.items()}
        feats = v3.build_features(
            {
                "hot_score": float(post.get("hot_score") or 0),
                "like_count": post.get("like_count") or 0,
                "reply_count": post.get("reply_count") or 0,
                "view_count": post.get("view_count") or 0,
                "created_at": post.get("created_at") or lc._now(),
                "post_type": post.get("post_type") or "question",
                "attachment_name": post.get("attachment_name") or "",
                "project_link": post.get("project_link") or "",
                "body": post.get("body") or "",
                "category": post.get("category") or "其他",
            },
            prefs=prefs,
            sources={"hot", "pref"},
            author_fans=0,
            user_activity=0.3,
            not_interested=weight < 0,
        )
        row = [float(feats.get(n, 0.0)) for n in v3.FEATURE_NAMES]
        X.append(row)
        y.append(1 if weight > 0 else 0)
        w.append(abs(weight))

        # 负样本：同用户曝光但无互动
        negs = list(impressed.get(uid, set()) - {pid})
        random.shuffle(negs)
        for npid in negs[:2]:
            npost = posts.get(npid)
            if not npost:
                continue
            nfeats = v3.build_features(
                {
                    "hot_score": float(npost.get("hot_score") or 0),
                    "like_count": npost.get("like_count") or 0,
                    "reply_count": npost.get("reply_count") or 0,
                    "view_count": npost.get("view_count") or 0,
                    "created_at": npost.get("created_at") or lc._now(),
                    "post_type": npost.get("post_type") or "question",
                    "attachment_name": npost.get("attachment_name") or "",
                    "project_link": npost.get("project_link") or "",
                    "body": npost.get("body") or "",
                    "category": npost.get("category") or "其他",
                },
                prefs=prefs,
                sources={"hot"},
                author_fans=0,
                user_activity=0.3,
                not_interested=False,
            )
            X.append([float(nfeats.get(n, 0.0)) for n in v3.FEATURE_NAMES])
            y.append(0)
            w.append(1.0)

    return X, y, w


def _train_linear(X, y, w, steps: int = 800, lr: float = 0.05):
    """纯 Python logistic 回归（加权）。"""
    dim = len(v3.FEATURE_NAMES)
    weights = [0.0] * dim
    bias = 0.0
    if not X:
        return dict(v3._DEFAULT_WEIGHTS)

    for _ in range(steps):
        for i in range(len(X)):
            z = bias + sum(weights[j] * X[i][j] for j in range(dim))
            p = 1.0 / (1.0 + math.exp(-max(-20.0, min(20.0, z))))
            err = (p - y[i]) * w[i]
            bias -= lr * err
            for j in range(dim):
                weights[j] -= lr * err * X[i][j]
        lr *= 0.995

    out = {"bias": bias}
    for j, name in enumerate(v3.FEATURE_NAMES):
        out[name] = weights[j]
    # 与默认混合，避免样本过少过拟合
    blended = dict(v3._DEFAULT_WEIGHTS)
    for k, v in out.items():
        blended[k] = 0.35 * float(v3._DEFAULT_WEIGHTS.get(k, 0.0)) + 0.65 * float(v)
    return blended


def _train_lgbm(X, y, w, out_path: Path):
    import lightgbm as lgb  # type: ignore

    train = lgb.Dataset(X, label=y, weight=w, feature_name=list(v3.FEATURE_NAMES))
    params = {
        "objective": "binary",
        "metric": "auc",
        "learning_rate": 0.08,
        "num_leaves": 31,
        "min_data_in_leaf": 5,
        "verbosity": -1,
    }
    booster = lgb.train(params, train, num_boost_round=80)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    booster.save_model(str(out_path))
    return out_path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--lgbm", action="store_true", help="训练 LightGBM（需已安装）")
    ap.add_argument("--out", type=str, default="", help="输出路径")
    args = ap.parse_args()

    X, y, w = _build_samples(days=args.days)
    print(f"samples={len(X)} positives={sum(y)} negatives={len(y)-sum(y)}")

    if args.lgbm:
        out = Path(args.out or (Path(WORKSPACE) / "models" / "community_ranker.txt"))
        try:
            path = _train_lgbm(X, y, w, out)
            print(f"saved lightgbm -> {path}")
            return
        except ImportError:
            print("lightgbm 未安装，回退 JSON 线性权重")
        except Exception as e:
            print(f"lightgbm 训练失败: {e}，回退 JSON")

    out = Path(args.out or COMMUNITY_RANKER_PATH)
    if len(X) < 8:
        weights = dict(v3._DEFAULT_WEIGHTS)
        print("样本不足，写出默认权重")
    else:
        weights = _train_linear(X, y, w)
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "version": "linear_trained_v1",
        "feature_names": list(v3.FEATURE_NAMES),
        "weights": weights,
        "samples": len(X),
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"saved linear -> {out}")


if __name__ == "__main__":
    main()
