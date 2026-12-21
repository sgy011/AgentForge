# -*- coding: utf-8 -*-
from __future__ import annotations

from unittest.mock import MagicMock

import pytest


def test_email_is_admin(monkeypatch):
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", "ts_admin@qq.com")
    from services import admin_gate

    assert admin_gate.email_is_admin("ts_admin@qq.com")
    assert not admin_gate.email_is_admin("2139424961@qq.com")
    assert not admin_gate.email_is_admin("user@qq.com")
    assert not admin_gate.email_is_admin("")


def test_ensure_admin_account(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_AUTH_DB", str(tmp_path / "auth.db"))
    monkeypatch.setenv("AGENT_ADMIN_EMAIL", "ts_admin@qq.com")
    monkeypatch.setenv("AGENT_ADMIN_PASSWORD", "AdminTs2026")
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", "ts_admin@qq.com")
    from services import local_auth

    local_auth.init_auth_db()
    pub = local_auth.ensure_admin_account()
    assert pub and pub.get("email") == "ts_admin@qq.com"
    ok, uid, _ = local_auth.verify_login("ts_admin@qq.com", "AdminTs2026")
    assert ok and uid


def test_require_admin(monkeypatch):
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", "ops@qq.com")
    from services import admin_gate

    req = MagicMock()
    req.session = {}
    err = admin_gate.require_admin(req)
    assert err and err["status"] == 401

    req.session = {"user_id": 1, "user_email": "ops@qq.com"}
    assert admin_gate.require_admin(req) is None
    assert admin_gate.is_admin(req) is True

    req.session = {"user_id": 2, "user_email": "nope@qq.com"}
    err = admin_gate.require_admin(req)
    assert err and err["status"] == 403


def test_dual_session_slots_do_not_clobber(monkeypatch):
    """业务槽与管理槽并存：管理员登录不顶掉普通用户。"""
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", "ops@qq.com")
    from services import admin_gate

    req = MagicMock()
    req.session = {
        "user_id": 9,
        "user_email": "student@qq.com",
        "user_name": "学员",
    }
    assert not admin_gate.is_admin(req)

    admin_gate.set_admin_session(
        req, user_id=1, email="ops@qq.com", username="管理员"
    )
    assert admin_gate.admin_session_active(req)
    assert admin_gate.is_admin(req)
    assert req.session["user_id"] == 9
    assert req.session["user_email"] == "student@qq.com"

    admin_gate.clear_admin_session(req)
    assert not admin_gate.admin_session_active(req)
    assert req.session["user_id"] == 9
    assert req.session.get("admin_id") is None

    # 仅清业务槽时管理槽仍在
    admin_gate.set_admin_session(req, user_id=1, email="ops@qq.com")
    admin_gate.clear_user_session(req)
    assert admin_gate.is_admin(req)
    assert req.session.get("user_id") is None
