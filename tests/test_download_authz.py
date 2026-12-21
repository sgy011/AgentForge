# -*- coding: utf-8 -*-
"""下载鉴权与路径穿越：仅当前用户可见；../ 等不得越权读盘。"""
from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient


def _login(app_module, *, username: str, email: str, pwd: str = "DlAuth#2026") -> TestClient:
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


def _uid_of(email: str) -> int:
    from services import local_auth

    with local_auth._conn() as con:
        row = con.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
    assert row, email
    return int(row[0])


def test_download_requires_login(client):
    r = client.get("/api/download/secret.txt")
    assert r.status_code == 401
    assert r.json().get("auth_required") is True


def test_download_own_file_ok(app_module):
    from config import user_download_dir

    c = _login(app_module, username="dl_a", email="dl_a@example.com")
    uid = _uid_of("dl_a@example.com")
    folder = user_download_dir(uid)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mine.txt").write_text("hello-owner", encoding="utf-8")

    r = c.get("/api/download/mine.txt")
    assert r.status_code == 200, r.text
    assert "hello-owner" in r.text


def test_download_strips_path_to_basename(app_module):
    """filename:path 只取 basename；编码后的 ../ 不得读出系统文件。"""
    from urllib.parse import quote

    from config import user_download_dir

    c = _login(app_module, username="dl_trav", email="dl_trav@example.com")
    uid = _uid_of("dl_trav@example.com")
    folder = user_download_dir(uid)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "safe.txt").write_text("only-basename", encoding="utf-8")

    # 完整编码，避免 HTTP 客户端把 /../ 归一化成跳出 /api/download/
    r = c.get("/api/download/" + quote("../../etc/passwd", safe=""))
    assert r.status_code == 404
    assert "root:" not in (r.text or "").lower()

    r2 = c.get("/api/download/" + quote("foo/bar/safe.txt", safe=""))
    # Path(...).name → safe.txt，用户目录有该文件
    assert r2.status_code == 200
    assert "only-basename" in r2.text


def test_download_cross_user_isolated(app_module):
    from config import user_download_dir

    c_a = _login(app_module, username="dl_iso_a", email="dl_iso_a@example.com")
    c_b = _login(app_module, username="dl_iso_b", email="dl_iso_b@example.com")
    uid_a = _uid_of("dl_iso_a@example.com")
    folder_a = user_download_dir(uid_a)
    folder_a.mkdir(parents=True, exist_ok=True)
    secret = "user-a-private-content"
    (folder_a / "private_a.txt").write_text(secret, encoding="utf-8")

    # A 可读自己的
    assert c_a.get("/api/download/private_a.txt").status_code == 200
    # B 不可读 A 的同名文件
    r = c_b.get("/api/download/private_a.txt")
    assert r.status_code == 404
    assert secret not in (r.text or "")


def test_path_name_only_ignores_absolute_prefix(app_module):
    """带目录前缀的 path 参数最终只取文件名。"""
    from urllib.parse import quote

    from config import user_download_dir

    c = _login(app_module, username="dl_abs", email="dl_abs@example.com")
    uid = _uid_of("dl_abs@example.com")
    folder = user_download_dir(uid)
    (folder / "report.md").write_text("# ok", encoding="utf-8")

    for name in (
        "workspace/downloads/report.md",
        "boot/SGY/report.md",
        "users/1/downloads/report.md",
    ):
        r = c.get("/api/download/" + quote(name, safe=""))
        assert r.status_code == 200, f"{name} -> {r.status_code} {r.text[:80]}"
        assert "# ok" in r.text
