# -*- coding: utf-8 -*-
"""社区搜索：FTS5 优先，不可用时回落 LIKE。"""
from __future__ import annotations

import pytest


@pytest.fixture()
def community_db(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    from services import local_community as lc

    # 重新绑定路径
    lc.COMMUNITY_DB = tmp_path / "community.db"
    lc.ATTACH_DIR = tmp_path / "community_attachments"
    lc.init_db()
    return lc


def test_fts_query_string_escapes_and_or():
    from services.local_community import _fts_query_string

    assert _fts_query_string("注意力") == '"注意力"'
    q = _fts_query_string("RAG 检索")
    assert '"RAG"' in q and '"检索"' in q and " OR " in q


def test_list_posts_keyword_hits_title(community_db):
    lc = community_db
    pid = lc.create_post(
        user_id=1,
        author="alice",
        title="BM25 与混合检索入门",
        body="无关闲聊内容",
        category="机器学习",
    )
    lc.create_post(
        user_id=2,
        author="bob",
        title="今日天气",
        body="出去玩",
        category="其他",
    )
    posts, total = lc.list_posts(keyword="BM25")
    assert total >= 1
    ids = {int(p["id"]) for p in posts}
    assert pid in ids
    assert posts[0].get("search_mode") in ("fts5", "like")


def test_list_posts_keyword_hits_body(community_db):
    lc = community_db
    pid = lc.create_post(
        user_id=1,
        author="alice",
        title="提问",
        body="请教一下 FlashAttention 的实现细节",
        category="深度学习",
    )
    posts, total = lc.list_posts(keyword="FlashAttention")
    assert total >= 1
    assert any(int(p["id"]) == pid for p in posts)


def test_delete_removes_fts_row(community_db):
    lc = community_db
    pid = lc.create_post(
        user_id=1,
        author="alice",
        title="临时可删帖 UniqueXYZ99",
        body="body",
    )
    assert lc.delete_post(pid, user_id=1) is True
    posts, total = lc.list_posts(keyword="UniqueXYZ99")
    assert total == 0
    assert all(int(p["id"]) != pid for p in posts)


def test_seed_flag_on_create(community_db):
    lc = community_db
    pid = lc.create_post(
        user_id=1,
        author="seed",
        title="演示种子帖",
        body="勿计入互评",
        is_seed=True,
    )
    post = lc.get_post(pid)
    assert post and post.get("is_seed") is True
