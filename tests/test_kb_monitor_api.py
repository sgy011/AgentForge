# -*- coding: utf-8 -*-
"""知识库监测 HTTP：鉴权、信源列表、日程只读；run 用 mock 避免外网。"""
from __future__ import annotations

from unittest.mock import patch

from starlette.testclient import TestClient


def _login(app_module, email: str = "kb_api@example.com") -> TestClient:
    from services import auth_bridge, local_auth

    auth_bridge.bootstrap_auth_db()
    local_auth.init_auth_db()
    try:
        local_auth.create_user("kb_api", email, "KbApi#2026")
    except Exception:
        pass
    c = TestClient(app_module.app)
    r = c.post("/api/auth/login", json={"email": email, "password": "KbApi#2026"})
    assert r.status_code == 200 and r.json().get("ok"), r.text
    tok = c.cookies.get("csrf_token")
    if tok:
        c.headers.update({"X-CSRF-Token": tok})
    return c


def test_kb_sources_requires_login(client):
    r = client.get("/api/kb/monitor/sources")
    assert r.status_code == 401
    assert r.json().get("auth_required") is True


def test_kb_sources_lists_when_logged_in(app_module):
    c = _login(app_module)
    r = c.get("/api/kb/monitor/sources")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("ok") is True
    assert isinstance(body.get("sources"), list)
    assert int(body.get("count") or 0) >= 1


def test_kb_schedule_public(client):
    r = client.get("/api/kb/schedule")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("ok") is True
    # 日程描述字段存在即可（具体键随实现）
    assert len(body.keys()) >= 2


def test_kb_monitor_run_requires_login(client):
    r = client.post("/api/kb/monitor/run", json={"limit_per_source": 1})
    assert r.status_code == 401


def test_kb_monitor_run_mocked(app_module):
    c = _login(app_module, email="kb_run@example.com")
    fake = {"ingested": 0, "skipped": 0, "errors": [], "note": "pytest-mock"}
    with patch("services.ai_kb_monitor.run_ai_kb_monitor", return_value=fake):
        r = c.post("/api/kb/monitor/run", json={"limit_per_source": 1})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body.get("ok") is True
    assert body.get("note") == "pytest-mock"
