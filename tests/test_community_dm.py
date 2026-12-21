# -*- coding: utf-8 -*-
"""社区私信：会话、发送、已读、权限。"""
from __future__ import annotations

import pytest


@pytest.fixture()
def community(tmp_path, monkeypatch):
    from services import local_community as lc

    monkeypatch.setattr(lc, "COMMUNITY_DB", tmp_path / "community.db")
    monkeypatch.setattr(lc, "ATTACH_DIR", tmp_path / "attach")
    (tmp_path / "attach").mkdir()
    lc.init_db()
    return lc


def test_dm_thread_and_message(community):
    lc = community
    # 发帖留下显示名
    lc.create_post(user_id=1, author="Alice", title="a", body="b", category="其他")
    lc.create_post(user_id=2, author="Bob", title="c", body="d", category="其他")

    thread = lc.get_or_create_dm_thread(1, 2)
    assert thread["peer_id"] == 2
    assert thread["peer_name"] == "Bob"

    msg = lc.send_dm_message(thread["id"], 1, "你好")
    assert msg["body"] == "你好"
    assert msg["mine"] is True

    data = lc.list_dm_messages(thread["id"], 2)
    assert len(data["messages"]) == 1
    assert data["messages"][0]["mine"] is False
    assert data["peer_id"] == 1

    badge = lc.me_badge(2)
    assert badge["dm_unread"] >= 1
    assert badge["notif_unread"] >= 1  # dm 通知

    lc.mark_dm_thread_read(thread["id"], 2)
    badge2 = lc.me_badge(2)
    assert badge2["dm_unread"] == 0


def test_dm_allow_off(community):
    lc = community
    lc.create_post(user_id=1, author="Alice", title="a", body="b", category="其他")
    lc.create_post(user_id=2, author="Bob", title="c", body="d", category="其他")
    lc.update_user_settings(2, {"allow_dm": "off"})
    with pytest.raises(ValueError, match="关闭"):
        lc.get_or_create_dm_thread(1, 2)


def test_dm_followers_only(community):
    lc = community
    lc.create_post(user_id=1, author="Alice", title="a", body="b", category="其他")
    lc.create_post(user_id=2, author="Bob", title="c", body="d", category="其他")
    lc.update_user_settings(2, {"allow_dm": "followers"})
    with pytest.raises(ValueError):
        lc.get_or_create_dm_thread(1, 2)
    # Bob 关注 Alice 后，Alice 可私信 Bob
    lc.follow_user(2, 1)
    thread = lc.get_or_create_dm_thread(1, 2)
    assert thread["id"] > 0


def test_cannot_dm_self(community):
    lc = community
    ok, err = lc.can_send_dm(1, 1)
    assert not ok
