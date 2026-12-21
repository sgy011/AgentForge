# -*- coding: utf-8 -*-
"""推荐 Feed 分页：total 与实际可翻页条数一致，后页不空。"""
from __future__ import annotations

import os
import tempfile
import time
from pathlib import Path

import pytest


@pytest.fixture()
def community_env(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="community_feed_")
    ws = Path(tmp)
    monkeypatch.setenv("AGENT_WORKSPACE", str(ws))
    monkeypatch.setenv("AGENT_AUTH_DB", str(ws / "auth.db"))
    # 强制小召回窗，复现「库多、召回少」
    monkeypatch.setenv("COMMUNITY_RECALL_PER_CHANNEL", "20")
    monkeypatch.setenv("COMMUNITY_RECALL_MERGE", "40")
    monkeypatch.setenv("COMMUNITY_FEED_ALGO", "recall_rank_v1")
    import importlib
    import config
    import services.local_community as lc
    import services.community_feed_v3 as v3

    importlib.reload(config)
    importlib.reload(v3)
    importlib.reload(lc)
    lc.init_db()
    now = int(time.time())
    with lc._conn() as con:
        for i in range(90):
            # 一半很旧，落在热门时间窗外
            created = now - (3600 if i < 25 else 10 * 86400 + i * 60)
            con.execute(
                """
                INSERT INTO posts
                  (user_id, author, title, body, category, post_type,
                   like_count, view_count, hot_score, hidden, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,0,?)
                """,
                (
                    1 + (i % 5),
                    f"u{i%5}",
                    f"title-{i}",
                    f"body-{i}",
                    "机器学习",
                    "question",
                    i % 7,
                    i % 11,
                    float(i % 9),
                    created,
                ),
            )
    yield lc
    try:
        for p in ws.glob("*"):
            p.unlink(missing_ok=True)
        os.rmdir(tmp)
    except Exception:
        pass


def test_recommend_deep_page_not_empty(community_env):
    lc = community_env
    p1 = lc.feed_recommend(page=1, page_size=20)
    assert len(p1["posts"]) == 20
    assert p1["total"] >= 20
    # 翻到接近末页也不应空
    last = max(1, (int(p1["total"]) + 19) // 20)
    deep = lc.feed_recommend(page=last, page_size=20)
    assert len(deep["posts"]) > 0
    assert deep["total"] == p1["total"]
    assert deep["page"] == last


def test_recommend_over_page_clamps(community_env):
    lc = community_env
    r = lc.feed_recommend(page=99, page_size=20)
    assert len(r["posts"]) > 0
    assert r["page"] >= 1
    assert r["page"] <= max(1, (r["total"] + 19) // 20)
