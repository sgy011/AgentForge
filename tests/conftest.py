# -*- coding: utf-8 -*-
"""pytest 全局装置（阶段 3 · 自动化测试体系）。

隔离原则：把 AGENT_WORKSPACE 指向临时目录，测试进程**不会碰到真实 workspace**
（auth.db / community.db / 上传目录 / 审计日志全部落在临时目录里）。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# 必须在 import app / config 之前设置（.env 未定义 AGENT_WORKSPACE，故此处生效）
_TMP = Path(tempfile.mkdtemp(prefix="toolstack_tests_"))
os.environ["AGENT_WORKSPACE"] = str(_TMP)
os.environ["AGENT_ATTACH_EXTRACT"] = "1"
# 格式必须是 n/window；.env 的 load_dotenv(override=True) 仍可能盖掉，见 app_module 二次抬高
os.environ.setdefault("AGENT_RL_LOGIN", "2000/60")


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    shutil.rmtree(_TMP, ignore_errors=True)


def _rate_limit_middleware(app):
    """取已构建的 SqliteRateLimitMiddleware 实例（需先发过请求以 build stack）。"""
    cur = getattr(app, "middleware_stack", None)
    while cur is not None:
        if type(cur).__name__ == "SqliteRateLimitMiddleware":
            return cur
        cur = getattr(cur, "app", None)
    return None


@pytest.fixture(scope="session")
def workspace() -> Path:
    return _TMP


@pytest.fixture(scope="session")
def app_module():
    import app as app_mod
    from starlette.testclient import TestClient

    # 触发 middleware_stack 构建，并把登录限流抬高（避免全量套件互相踩 RATE_LIMITED）
    TestClient(app_mod.app).get("/api/health")
    mw = _rate_limit_middleware(app_mod.app)
    if mw is not None:
        mw.rules["/api/auth/login"] = (2000, 60)
    return app_mod


@pytest.fixture()
def client(app_module):
    from starlette.testclient import TestClient

    return TestClient(app_module.app)


@pytest.fixture(autouse=True)
def _clean_shared_state(app_module):
    """每个用例前清空限流 / 登录锁定计数，避免跨用例串扰。"""
    import sqlite3

    from config import RATE_LIMIT_DB

    db_paths = {RATE_LIMIT_DB, str(_TMP / "rate_limit.db")}
    mw = _rate_limit_middleware(app_module.app)
    if mw is not None and getattr(mw, "db_path", None):
        db_paths.add(str(mw.db_path))

    for db in db_paths:
        try:
            con = sqlite3.connect(db, timeout=5)
            con.execute("PRAGMA busy_timeout=4000")
            con.execute(
                "CREATE TABLE IF NOT EXISTS rate_hits ("
                "  key TEXT NOT NULL, ts REAL NOT NULL)"
            )
            con.execute("DELETE FROM rate_hits")
            try:
                con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            except Exception:
                pass
            con.commit()
            con.close()
        except Exception:
            pass
    try:
        con = sqlite3.connect(str(_TMP / "login_guard.db"), timeout=5)
        con.execute("DELETE FROM login_fail")
        con.commit()
        con.close()
    except Exception:
        pass
    yield


@pytest.fixture()
def login_client(app_module):
    """已登录用户的 TestClient（直接建号，绕开邮件验证码）。"""
    from starlette.testclient import TestClient

    from services import auth_bridge, local_auth

    # 显式初始化账号库（单独运行某个用例时，前面的用例可能没触发过 bootstrap）
    try:
        auth_bridge.bootstrap_auth_db()
    except Exception:
        pass
    local_auth.init_auth_db()

    email = "pytest_reader@example.com"
    pwd = "Pytest#2026"
    try:
        local_auth.create_user("pytest_reader", email, pwd)
    except Exception:
        # 已存在则直接改密（走底层连接，避免依赖未公开的改密接口）
        try:
            from werkzeug.security import generate_password_hash

            with local_auth._conn() as con:
                con.execute(
                    "UPDATE users SET password_hash = ? WHERE email = ?",
                    (generate_password_hash(pwd), email),
                )
        except Exception:
            pass

    c = TestClient(app_module.app)
    r = c.post("/api/auth/login", json={"email": email, "password": pwd})
    assert r.status_code == 200 and r.json().get("ok"), r.text

    # CSRF 双 Cookie 提交：真实浏览器由 csrf-shim.js 自动补头，测试这里等价模拟
    tok = c.cookies.get("csrf_token")
    if tok:
        c.headers.update({"X-CSRF-Token": tok})
    return c
