# -*- coding: utf-8 -*-
"""社区「我的」设置与粉丝列表。"""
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


def test_default_settings(community):
    lc = community
    s = lc.get_user_settings(9)
    assert s["allow_dm"] == "everyone"
    assert s["notif_reply"] is True
    assert s["notif_dm"] is True
    assert s["emoji_recent"] == []
    assert s["emoji_fav"] == []


def test_update_settings(community):
    lc = community
    s = lc.update_user_settings(
        3,
        {
            "allow_dm": "followers",
            "notif_like": False,
            "notif_dm": False,
        },
    )
    assert s["allow_dm"] == "followers"
    assert s["notif_like"] is False
    assert s["notif_dm"] is False
    again = lc.get_user_settings(3)
    assert again == s


def test_emoji_personalization(community):
    lc = community
    s = lc.record_emoji_use(5, "😀")
    assert s["emoji_recent"][0] == "😀"
    s = lc.record_emoji_use(5, "🎉")
    assert s["emoji_recent"][:2] == ["🎉", "😀"]
    s = lc.record_emoji_use(5, "😀")
    assert s["emoji_recent"][:2] == ["😀", "🎉"]
    s = lc.toggle_emoji_fav(5, "🎉")
    assert "🎉" in s["emoji_fav"]
    s = lc.toggle_emoji_fav(5, "🎉")
    assert "🎉" not in s["emoji_fav"]
    s = lc.toggle_emoji_fav(5, "🔥", force=True)
    assert s["emoji_fav"][0] == "🔥"
    s = lc.update_user_settings(5, {"emoji_recent": ["👍", "👍", ""], "emoji_fav": ["❤️"]})
    assert s["emoji_recent"] == ["👍"]
    assert s["emoji_fav"] == ["❤️"]
    s = lc.set_emoji_skin(5, 3)
    assert s["emoji_skin"] == 3
    again = lc.get_user_settings(5)
    assert again["emoji_skin"] == 3
    with pytest.raises(ValueError):
        lc.set_emoji_skin(5, 9)


def test_notif_respects_settings(community):
    lc = community
    lc.create_post(user_id=1, author="Alice", title="t", body="b", category="其他")
    lc.create_post(user_id=2, author="Bob", title="t2", body="b2", category="其他")
    lc.update_user_settings(1, {"notif_follow": False})
    lc.follow_user(2, 1)
    data = lc.list_notifications(1)
    assert all(n["kind"] != "follow" for n in data["items"])


def test_followers_list(community):
    lc = community
    lc.create_post(user_id=1, author="Alice", title="t", body="b", category="其他")
    lc.create_post(user_id=2, author="Bob", title="t2", body="b2", category="其他")
    lc.follow_user(2, 1)
    fans = lc.list_my_followers(1)
    assert len(fans) == 1
    assert fans[0]["user_id"] == 2
    assert fans[0]["following"] is False
    lc.follow_user(1, 2)
    fans2 = lc.list_my_followers(1)
    assert fans2[0]["following"] is True


def test_invalid_allow_dm(community):
    lc = community
    with pytest.raises(ValueError):
        lc.update_user_settings(1, {"allow_dm": "weird"})
