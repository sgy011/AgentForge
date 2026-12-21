# -*- coding: utf-8 -*-
"""会话双槽与租户隔离 HTTP 用例（修改三）。

用例 ID 与 docs/威胁条目与隔离用例.md 一一对应：
  iso_admin_scope_overview_200
  iso_user_overview_403
  iso_admin_only_business_write_401
  iso_logout_scope_admin_keeps_user
  iso_logout_scope_user_keeps_admin
  iso_dm_cross_thread_denied
"""
from __future__ import annotations

from starlette.testclient import TestClient


def _ensure_user(username: str, email: str, pwd: str) -> None:
    from services import auth_bridge, local_auth

    auth_bridge.bootstrap_auth_db()
    local_auth.init_auth_db()
    try:
        local_auth.create_user(username, email, pwd)
    except Exception:
        pass


def _uid(email: str) -> int:
    from services import local_auth

    with local_auth._conn() as con:
        row = con.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    assert row, email
    return int(row[0])


def _csrf(c: TestClient) -> None:
    tok = c.cookies.get("csrf_token")
    if tok:
        c.headers.update({"X-CSRF-Token": tok})


def _login_user(app_module, *, email: str, pwd: str, username: str) -> TestClient:
    _ensure_user(username, email, pwd)
    c = TestClient(app_module.app)
    r = c.post("/api/auth/login", json={"email": email, "password": pwd})
    assert r.status_code == 200 and r.json().get("ok"), r.text
    _csrf(c)
    return c


def _patch_admin(monkeypatch, admin_email: str) -> None:
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", admin_email)
    from services import admin_gate

    monkeypatch.setattr(
        admin_gate,
        "email_is_admin",
        lambda email, _ae=admin_email: (email or "").strip().lower() == _ae.lower(),
    )


def test_iso_admin_scope_overview_200(app_module, monkeypatch):
    """iso_admin_scope_overview_200: scope=admin → overview 200。"""
    admin_email = "iso_admin_scope@qq.com"
    pwd = "IsoAdmin#2026"
    _patch_admin(monkeypatch, admin_email)
    _ensure_user("iso_admin_scope", admin_email, pwd)

    c = TestClient(app_module.app)
    r = c.post(
        "/api/auth/login",
        json={"email": admin_email, "password": pwd, "scope": "admin"},
    )
    assert r.status_code == 200 and r.json().get("ok"), r.text
    assert r.json().get("admin_logged_in") is True
    me = c.get("/api/auth/me").json()
    assert me.get("admin_logged_in") is True
    assert not me.get("logged_in")
    ov = c.get("/api/admin/overview")
    assert ov.status_code == 200, ov.text
    assert ov.json().get("ok") is True


def test_iso_user_overview_403(app_module, monkeypatch):
    """iso_user_overview_403: 普通用户 overview → 403。"""
    _patch_admin(monkeypatch, "only_real_admin@example.com")
    c = _login_user(
        app_module,
        email="iso_plain@example.com",
        pwd="IsoPlain#2026",
        username="iso_plain",
    )
    r = c.get("/api/admin/overview")
    assert r.status_code == 403, r.text
    assert r.json().get("ok") is False


def test_iso_admin_only_business_write_401(app_module, monkeypatch):
    """iso_admin_only_business_write_401: 仅管理槽时业务写接口仍 401。"""
    admin_email = "iso_admin_biz@qq.com"
    pwd = "IsoAdminBiz#2026"
    _patch_admin(monkeypatch, admin_email)
    _ensure_user("iso_admin_biz", admin_email, pwd)

    c = TestClient(app_module.app)
    r = c.post(
        "/api/auth/login",
        json={"email": admin_email, "password": pwd, "scope": "admin"},
    )
    assert r.status_code == 200 and r.json().get("ok"), r.text
    _csrf(c)

    hist = c.put("/api/chat/history", json={"sessions": [], "active_id": ""})
    assert hist.status_code == 401, hist.text
    assert hist.json().get("auth_required") is True

    # 业务上传同样拒绝（无 user_id）
    up = c.post("/api/upload", files={"file": ("x.txt", b"hi", "text/plain")})
    assert up.status_code == 401, up.text


def test_iso_logout_scopes_do_not_clobber(app_module, monkeypatch):
    """iso_logout_scope_admin_keeps_user + iso_logout_scope_user_keeps_admin。"""
    admin_email = "iso_dual_admin@qq.com"
    user_email = "iso_dual_user@qq.com"
    admin_pwd = "IsoDualAdm#2026"
    user_pwd = "IsoDualUsr#2026"
    _patch_admin(monkeypatch, admin_email)
    _ensure_user("iso_dual_admin", admin_email, admin_pwd)
    _ensure_user("iso_dual_user", user_email, user_pwd)

    c = TestClient(app_module.app)
    r_user = c.post(
        "/api/auth/login", json={"email": user_email, "password": user_pwd}
    )
    assert r_user.status_code == 200 and r_user.json().get("ok"), r_user.text
    _csrf(c)
    r_adm = c.post(
        "/api/auth/login",
        json={"email": admin_email, "password": admin_pwd, "scope": "admin"},
    )
    assert r_adm.status_code == 200 and r_adm.json().get("ok"), r_adm.text
    _csrf(c)

    me = c.get("/api/auth/me").json()
    assert me.get("logged_in") is True
    assert me.get("admin_logged_in") is True

    # 退出管理槽，业务槽仍在
    lo_a = c.post("/api/auth/logout", json={"scope": "admin"})
    assert lo_a.status_code == 200 and lo_a.json().get("ok")
    _csrf(c)
    me2 = c.get("/api/auth/me").json()
    assert me2.get("logged_in") is True
    assert me2.get("admin_logged_in") is False
    assert c.get("/api/admin/overview").status_code == 403

    # 重新点亮管理槽后退出业务槽，管理 API 仍可用
    r_adm2 = c.post(
        "/api/auth/login",
        json={"email": admin_email, "password": admin_pwd, "scope": "admin"},
    )
    assert r_adm2.status_code == 200 and r_adm2.json().get("ok"), r_adm2.text
    _csrf(c)
    lo_u = c.post("/api/auth/logout", json={"scope": "user"})
    assert lo_u.status_code == 200 and lo_u.json().get("ok")
    _csrf(c)
    me3 = c.get("/api/auth/me").json()
    assert me3.get("logged_in") is False
    assert me3.get("admin_logged_in") is True
    assert c.get("/api/admin/overview").status_code == 200
    assert c.put("/api/chat/history", json={"sessions": []}).status_code == 401


def test_iso_dm_cross_thread_denied(app_module, monkeypatch):
    """iso_dm_cross_thread_denied: 非会话成员不可读私信。"""
    from services import local_community

    local_community.init_db()
    ea, eb, ec = "iso_dm_a@example.com", "iso_dm_b@example.com", "iso_dm_c@example.com"
    pwd = "IsoDm#2026"
    ca = _login_user(app_module, email=ea, pwd=pwd, username="iso_dm_a")
    cb = _login_user(app_module, email=eb, pwd=pwd, username="iso_dm_b")
    cc = _login_user(app_module, email=ec, pwd=pwd, username="iso_dm_c")
    uid_a, uid_b = _uid(ea), _uid(eb)

    # 确保社区侧有显示名（可选发帖）
    try:
        local_community.create_post(
            user_id=uid_a, author="A", title="t", body="b", category="其他"
        )
        local_community.create_post(
            user_id=uid_b, author="B", title="t2", body="b2", category="其他"
        )
    except TypeError:
        # 兼容旧签名
        pass
    except Exception:
        pass

    th = ca.post(f"/api/community/dm/with/{uid_b}")
    assert th.status_code == 200 and th.json().get("ok"), th.text
    thread_id = int((th.json().get("thread") or {}).get("id") or 0)
    assert thread_id > 0

    sent = ca.post(
        f"/api/community/dm/threads/{thread_id}/messages",
        json={"body": "secret-dm-payload-aaa"},
    )
    assert sent.status_code == 200 and sent.json().get("ok"), sent.text

    # 对端可读
    ok_b = cb.get(f"/api/community/dm/threads/{thread_id}/messages")
    assert ok_b.status_code == 200, ok_b.text
    assert "secret-dm-payload-aaa" in ok_b.text

    # 第三人不可读（400 无权，且正文不泄露）
    bad = cc.get(f"/api/community/dm/threads/{thread_id}/messages")
    assert bad.status_code in (400, 403), bad.text
    assert "secret-dm-payload-aaa" not in (bad.text or "")
