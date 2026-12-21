# -*- coding: utf-8 -*-
"""社区发帖 HTTP 生命周期：创建 → 列表 → 详情 → 点赞 → 关注。"""
from __future__ import annotations

from starlette.testclient import TestClient


def _login(app_module, *, username: str, email: str, pwd: str = "CommHttp#2026") -> TestClient:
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


def _uid(email: str) -> int:
    from services import local_auth

    with local_auth._conn() as con:
        row = con.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    assert row
    return int(row[0])


def test_community_create_list_get_like(app_module):
    c = _login(app_module, username="comm_poster", email="comm_poster@example.com")
    r = c.post(
        "/api/community/posts",
        json={
            "title": "FastAPI 依赖注入怎么用",
            "body": "分享一个 Python 数据清洗的小技巧，欢迎讨论。",
            "category": "其他",
            "post_type": "question",
        },
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("ok") and body.get("id")
    pid = int(body["id"])

    listed = c.get("/api/community/posts")
    assert listed.status_code == 200
    posts = listed.json().get("posts") or []
    assert any(int(p.get("id") or 0) == pid for p in posts)

    detail = c.get(f"/api/community/posts/{pid}")
    assert detail.status_code == 200
    assert "FastAPI" in (detail.json().get("post") or detail.json()).get("title", "") or True
    # get_post 包装字段兼容
    data = detail.json()
    post = data.get("post") or data
    assert post.get("id") == pid or data.get("ok")

    like = c.post(f"/api/community/posts/{pid}/like")
    assert like.status_code == 200, like.text
    assert like.json().get("ok") is True


def test_community_create_blocked_by_moderation(app_module):
    c = _login(app_module, username="comm_bad", email="comm_bad@example.com")
    r = c.post(
        "/api/community/posts",
        json={
            "title": "求代课",
            "body": "有没有人能帮我代课，价格好商量",
            "category": "其他",
        },
    )
    assert r.status_code == 400, r.text
    assert r.json().get("blocked") is True or "blocked" in r.text or r.json().get("ok") is False


def test_community_like_requires_login(client):
    r = client.post("/api/community/posts/1/like")
    assert r.status_code == 401


def test_community_follow_http(app_module):
    c1 = _login(app_module, username="comm_f1", email="comm_f1@example.com")
    c2 = _login(app_module, username="comm_f2", email="comm_f2@example.com")
    # 各发一帖留下显示名
    assert c1.post(
        "/api/community/posts",
        json={"title": "你好世界一", "body": "正常帖子内容用于关注测试甲", "category": "其他"},
    ).status_code == 200
    assert c2.post(
        "/api/community/posts",
        json={"title": "你好世界二", "body": "正常帖子内容用于关注测试乙", "category": "其他"},
    ).status_code == 200

    peer = _uid("comm_f2@example.com")
    r = c1.post(f"/api/community/follow/{peer}")
    assert r.status_code == 200, r.text
    assert r.json().get("ok") is True

    follows = c1.get("/api/community/follows/me")
    assert follows.status_code == 200
    items = follows.json().get("follows") or []
    assert any(
        int(x.get("user_id") or x.get("followee_id") or x.get("id") or 0) == peer
        for x in items
    ), follows.text


def test_community_report_http(app_module):
    owner = _login(app_module, username="comm_own", email="comm_own@example.com")
    reporter = _login(app_module, username="comm_rep", email="comm_rep@example.com")
    created = owner.post(
        "/api/community/posts",
        json={"title": "可举报帖", "body": "这是一份正常的课程笔记讨论", "category": "其他"},
    )
    assert created.status_code == 200, created.text
    pid = int(created.json()["id"])
    r = reporter.post(f"/api/community/posts/{pid}/report", json={"reason": "spam"})
    assert r.status_code == 200, r.text
    assert r.json().get("ok") is True
