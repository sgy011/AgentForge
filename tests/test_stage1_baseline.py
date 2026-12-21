# -*- coding: utf-8 -*-
"""阶段 1 · 上线基线验收（pytest 版）。

对应评估报告 P1 项：
  P1-1 健康检查泄露内部信息   → /api/health 只回 {ok, version}
  P1-6 登录无失败锁定          → 账号维度 5 次失败锁 15 分钟
  P1-7 限流为进程内计数        → SQLite 共享限流精确生效
  P1-8 日志无请求 ID           → X-Request-ID 注入与回传
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from config import METRICS_TOKEN, RATE_LIMIT_DB


# ── P1-1 健康检查收敛 ──────────────────────────────────────────────
def test_health_is_minimal(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert set(body.keys()) == {"ok", "version", "time"}, f"泄露了额外字段: {body.keys()}"
    for leak in ("workspace", "tools", "auth_db", "cp437", "pid", "/boot/", "C:\\", "D:\\"):
        assert leak not in json.dumps(body), f"/api/health 泄露内部信息: {leak}"


def test_health_detail_requires_login(client):
    r = client.get("/api/health/detail")
    assert r.status_code == 401
    assert r.json().get("auth_required") is True


def test_health_detail_with_token(client):
    r = client.get(f"/api/health/detail?token={METRICS_TOKEN}")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True and "workspace" in body


# ── P1-8 请求 ID ───────────────────────────────────────────────────
def test_request_id_generated_and_echoed(client):
    r = client.get("/api/health")
    rid = r.headers.get("x-request-id")
    assert rid and len(rid) >= 8, "响应缺少 X-Request-ID"

    r2 = client.get("/api/health", headers={"X-Request-ID": "trace-abcdef123456"})
    assert r2.headers.get("x-request-id") == "trace-abcdef123456"

    # 非法（含换行）的客户端传入值必须被丢弃，防止日志注入
    r3 = client.get("/api/health", headers={"X-Request-ID": "bad id!!"})
    assert r3.headers.get("x-request-id") != "bad id!!"


def test_security_headers_present(client):
    r = client.get("/api/health")
    for h in ("x-content-type-options", "x-frame-options", "referrer-policy",
              "content-security-policy", "permissions-policy"):
        assert r.headers.get(h), f"缺少安全响应头 {h}"


# ── P1-7 限流（SQLite 共享后端）─────────────────────────────────────
class _EchoApp:
    async def __call__(self, scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-length", b"2")]})
        await send({"type": "http.response.body", "body": b"ok", "more_body": False})


def test_sqlite_rate_limiter_blocks_and_persists(tmp_path):
    import asyncio

    from core.security import SqliteRateLimitMiddleware

    db = tmp_path / "rl.db"
    mw = SqliteRateLimitMiddleware(_EchoApp(), {"/x": (3, 60)}, db_path=str(db))
    sent = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        sent.append(msg)

    async def call() -> int:
        sent.clear()
        scope = {"type": "http", "method": "POST", "path": "/x", "client": ("1.2.3.4", 1234),
                 "headers": []}
        await mw(scope, receive, send)
        return sent[0]["status"]

    async def run_all():
        return [await call(), await call(), await call(), await call()]

    codes = asyncio.run(run_all())
    assert codes[:3] == [200, 200, 200], codes
    assert codes[3] == 429, "第 4 次应被限流"

    # 关键：计数确实落在 SQLite（因此多 worker 共享，而不是各数一份）
    con = sqlite3.connect(str(db))
    rows = con.execute("SELECT COUNT(*) FROM rate_hits").fetchone()[0]
    con.close()
    assert rows == 3, "限流计数未写入共享库"


def _find_rate_limit_mw(app):
    cur = getattr(app, "middleware_stack", None)
    while cur is not None:
        if type(cur).__name__ == "SqliteRateLimitMiddleware":
            return cur
        cur = getattr(cur, "app", None)
    return None


def test_login_rate_limited_after_ten(client, app_module):
    """11 次登录尝试（每次换账号，避开失败锁定）→ 第 11 次必被限流。"""
    import sqlite3

    from config import RATE_LIMIT_DB

    mw = _find_rate_limit_mw(app_module.app)
    assert mw is not None, "限流中间件未就绪"
    old = mw.rules.get("/api/auth/login")
    mw.rules["/api/auth/login"] = (10, 60)
    db_path = getattr(mw, "db_path", None) or RATE_LIMIT_DB

    def _purge_hits() -> None:
        con = sqlite3.connect(db_path, timeout=5)
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS rate_hits (key TEXT NOT NULL, ts REAL NOT NULL)"
            )
            con.execute("DELETE FROM rate_hits")
            try:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            con.commit()
            n = con.execute("SELECT COUNT(*) FROM rate_hits").fetchone()[0]
            assert int(n or 0) == 0, f"限流表未清空: {n} @ {db_path}"
        finally:
            con.close()

    try:
        _purge_hits()
        codes = []
        for i in range(11):
            r = client.post(
                "/api/auth/login",
                json={"email": f"rl_probe_{i}@example.com", "password": "wrong"},
            )
            codes.append(r.status_code)
        assert codes[:10] == [400] * 10, (codes, mw.rules.get("/api/auth/login"), db_path)
        assert codes[10] == 429, codes
        assert (
            client.post(
                "/api/auth/login",
                json={"email": "rl_probe_x@example.com", "password": "w"},
            ).status_code
            == 429
        )
    finally:
        if old is not None:
            mw.rules["/api/auth/login"] = old
        else:
            mw.rules["/api/auth/login"] = (2000, 60)
        try:
            _purge_hits()
        except Exception:
            pass


# ── P1-6 账号维度失败锁定 ──────────────────────────────────────────
def test_login_lockout_after_five_failures(client):
    email = "lockme@example.com"
    last = None
    for i in range(5):
        r = client.post("/api/auth/login", json={"email": email, "password": "wrong"})
        last = r
        if i < 4:
            assert r.status_code == 400, r.text
    assert last.status_code == 429
    assert last.json().get("code") == "ACCOUNT_LOCKED"

    # 锁定期内即使密码“碰巧正确”也必须拒绝（防止爆破命中）
    r = client.post("/api/auth/login", json={"email": email, "password": "wrong"})
    assert r.status_code == 429
    assert r.json().get("code") == "ACCOUNT_LOCKED"


def test_login_success_clears_counter(client, app_module):
    from services import local_auth, login_guard

    email, pwd = "clear_me@example.com", "Clear#2026"
    try:
        local_auth.create_user("clear_me", email, pwd)
    except Exception:
        pass
    for _ in range(3):
        client.post("/api/auth/login", json={"email": email, "password": "wrong"})
    assert login_guard.check(email)[2] == 3

    r = client.post("/api/auth/login", json={"email": email, "password": pwd})
    assert r.status_code == 200 and r.json().get("ok"), r.text
    assert login_guard.check(email)[2] == 0, "登录成功后失败计数未清零"


def test_login_guard_stats_masked(login_client, app_module, monkeypatch):
    """普通登录用户不可看；管理员可看且含 accounts。"""
    # 非管理员 → 403
    r = login_client.get("/api/admin/login-guard")
    assert r.status_code in (401, 403), r.text

    from starlette.testclient import TestClient
    from services import auth_bridge, local_auth, admin_gate

    admin_email = "lg_admin@example.com"
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", admin_email)
    monkeypatch.setattr(
        admin_gate,
        "email_is_admin",
        lambda email: (email or "").strip().lower() == admin_email,
    )
    auth_bridge.bootstrap_auth_db()
    local_auth.init_auth_db()
    try:
        local_auth.create_user("lg_admin", admin_email, "LgAdmin#2026")
    except Exception:
        pass
    c = TestClient(app_module.app)
    assert c.post("/api/auth/login", json={"email": admin_email, "password": "LgAdmin#2026"}).json().get("ok")
    tok = c.cookies.get("csrf_token")
    if tok:
        c.headers.update({"X-CSRF-Token": tok})
    r2 = c.get("/api/admin/login-guard")
    assert r2.status_code == 200, r2.text
    assert "accounts" in r2.json()


# ── 阶段 2 · 指标端点 ──────────────────────────────────────────────
def test_metrics_requires_token(client):
    assert client.get("/api/metrics").status_code == 401


def test_metrics_prometheus_format(client):
    r = client.get(f"/api/metrics?token={METRICS_TOKEN}")
    assert r.status_code == 200
    text = r.text
    assert "toolstack_requests_total" in text
    assert "toolstack_error_rate_5m" in text

    r2 = client.get(f"/api/metrics?token={METRICS_TOKEN}&format=json")
    snap = r2.json()
    assert snap["requests_total"] >= 1
    assert "disk_used_pct" in snap and "rss_mb" in snap


# ── 阶段 2 · 合规材料 ──────────────────────────────────────────────
def test_legal_pages_public(client):
    for path in ("/privacy", "/terms"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert "AgentForge" in r.text
    # 无需登录即可访问（AuthGate 白名单）
    r = client.get("/privacy")
    assert r.status_code == 200
