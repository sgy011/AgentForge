# -*- coding: utf-8 -*-
"""社区表情个性化 HTTP 契约：/api/community/me/emoji + settings 合并。"""
from __future__ import annotations

from starlette.testclient import TestClient


def _login(app_module, *, username: str, email: str, pwd: str = "EmojiHttp#2026") -> TestClient:
    from services import auth_bridge, local_auth

    auth_bridge.bootstrap_auth_db()
    local_auth.init_auth_db()
    try:
        local_auth.create_user(username, email, pwd)
    except Exception:
        pass
    c = TestClient(app_module.app)
    r = c.post("/api/auth/login", json={"email": email, "password": pwd})
    assert r.status_code == 200 and r.json().get("ok"), r.text
    tok = c.cookies.get("csrf_token")
    if tok:
        c.headers.update({"X-CSRF-Token": tok})
    return c


def test_emoji_api_requires_login(client):
    r = client.post("/api/community/me/emoji", json={"action": "use", "emoji": "😀"})
    assert r.status_code in (401, 403)


def test_emoji_use_fav_unfav_flow(app_module):
    c = _login(app_module, username="emoji_user", email="emoji_user@example.com")

    bad = c.post("/api/community/me/emoji", json={"action": "nope", "emoji": "😀"})
    assert bad.status_code == 400

    empty = c.post("/api/community/me/emoji", json={"action": "use", "emoji": ""})
    assert empty.status_code == 400

    use1 = c.post("/api/community/me/emoji", json={"action": "use", "emoji": "😀"})
    assert use1.status_code == 200, use1.text
    body1 = use1.json()
    assert body1.get("ok")
    assert body1.get("emoji_recent")[0] == "😀"

    use2 = c.post("/api/community/me/emoji", json={"action": "use", "emoji": "🎉"})
    assert use2.status_code == 200
    recent = use2.json().get("emoji_recent") or []
    assert recent[:2] == ["🎉", "😀"]

    use3 = c.post("/api/community/me/emoji", json={"action": "use", "emoji": "😀"})
    assert (use3.json().get("emoji_recent") or [])[:2] == ["😀", "🎉"]

    fav = c.post("/api/community/me/emoji", json={"action": "fav", "emoji": "🎉"})
    assert fav.status_code == 200
    assert "🎉" in (fav.json().get("emoji_fav") or [])

    unfav = c.post("/api/community/me/emoji", json={"action": "unfav", "emoji": "🎉"})
    assert unfav.status_code == 200
    assert "🎉" not in (unfav.json().get("emoji_fav") or [])

    toggle = c.post("/api/community/me/emoji", json={"action": "toggle_fav", "emoji": "🔥"})
    assert toggle.status_code == 200
    assert "🔥" in (toggle.json().get("emoji_fav") or [])

    skin = c.post("/api/community/me/emoji", json={"action": "skin", "skin": 2})
    assert skin.status_code == 200, skin.text
    assert skin.json().get("emoji_skin") == 2

    bad_skin = c.post("/api/community/me/emoji", json={"action": "skin", "skin": 9})
    assert bad_skin.status_code == 400

    settings = c.get("/api/community/me/settings")
    assert settings.status_code == 200
    s = settings.json().get("settings") or {}
    assert s.get("emoji_recent")[0] == "😀"
    assert "🔥" in (s.get("emoji_fav") or [])
    assert s.get("emoji_skin") == 2


def test_emoji_settings_patch_preserves_lists(app_module):
    c = _login(app_module, username="emoji_set", email="emoji_set@example.com")
    c.post("/api/community/me/emoji", json={"action": "use", "emoji": "👍"})
    c.post("/api/community/me/emoji", json={"action": "fav", "emoji": "❤️"})

    patched = c.post(
        "/api/community/me/settings",
        json={
            "allow_dm": "followers",
            "notif_like": False,
            "emoji_recent": ["👍", "🎉"],
            "emoji_fav": ["❤️", "🔥"],
        },
    )
    assert patched.status_code == 200, patched.text
    s = patched.json().get("settings") or {}
    assert s.get("allow_dm") == "followers"
    assert s.get("notif_like") is False
    assert s.get("emoji_recent") == ["👍", "🎉"]
    assert s.get("emoji_fav") == ["❤️", "🔥"]
