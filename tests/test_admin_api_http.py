# -*- coding: utf-8 -*-
"""管理端 HTTP 门禁：非管理员 403；管理员可访问 overview。"""
from __future__ import annotations

import os

from starlette.testclient import TestClient


def _login(app_module, *, username: str, email: str, pwd: str) -> TestClient:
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


def test_admin_overview_requires_login(client):
    r = client.get("/api/admin/overview")
    assert r.status_code == 401


def test_admin_overview_forbidden_for_normal_user(app_module, monkeypatch):
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", "real_admin@example.com")
    # 重新加载门禁邮箱列表（若模块缓存了 env）
    from services import admin_gate

    if hasattr(admin_gate, "_admin_emails"):
        try:
            admin_gate._admin_emails.cache_clear()  # type: ignore[attr-defined]
        except Exception:
            pass
    # 强制读新环境
    monkeypatch.setattr(
        admin_gate,
        "email_is_admin",
        lambda email: (email or "").strip().lower() == "real_admin@example.com",
    )

    c = _login(
        app_module,
        username="not_admin",
        email="not_admin@example.com",
        pwd="NotAdmin#2026",
    )
    r = c.get("/api/admin/overview")
    assert r.status_code == 403, r.text
    assert r.json().get("ok") is False


def test_admin_overview_ok_for_admin(app_module, monkeypatch):
    admin_email = "pytest_admin@example.com"
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", admin_email)
    from services import admin_gate

    monkeypatch.setattr(
        admin_gate,
        "email_is_admin",
        lambda email: (email or "").strip().lower() == admin_email.lower(),
    )

    c = _login(
        app_module,
        username="pytest_admin",
        email=admin_email,
        pwd="AdminOk#2026",
    )
    r = c.get("/api/admin/overview")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("ok") is True
    assert "users_total" in body


def test_admin_scope_login_keeps_admin_api(app_module, monkeypatch):
    """管理台 scope=admin 只写管理槽；AuthGate 必须认 admin_id，否则会秒退。"""
    admin_email = "scope_admin@qq.com"
    pwd = "AdminScope#2026"
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", admin_email)
    from services import admin_gate, auth_bridge, local_auth

    monkeypatch.setattr(
        admin_gate,
        "email_is_admin",
        lambda email: (email or "").strip().lower() == admin_email.lower(),
    )
    auth_bridge.bootstrap_auth_db()
    local_auth.init_auth_db()
    try:
        local_auth.create_user("scope_admin", admin_email, pwd)
    except Exception:
        pass

    c = TestClient(app_module.app)
    r = c.post(
        "/api/auth/login",
        json={"email": admin_email, "password": pwd, "scope": "admin"},
    )
    assert r.status_code == 200 and r.json().get("ok"), r.text
    assert r.json().get("admin_logged_in") is True
    assert r.json().get("is_admin") is True

    me = c.get("/api/auth/me")
    assert me.status_code == 200, me.text
    mj = me.json()
    assert mj.get("admin_logged_in") is True
    assert mj.get("is_admin") is True
    # 管理槽登录不应强写业务槽
    assert not mj.get("logged_in")

    ov = c.get("/api/admin/overview")
    assert ov.status_code == 200, ov.text
    assert ov.json().get("ok") is True
