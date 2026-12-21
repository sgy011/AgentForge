# -*- coding: utf-8 -*-
from __future__ import annotations


def test_reset_password_by_email(tmp_path, monkeypatch):
    db = tmp_path / "auth.db"
    monkeypatch.setenv("AGENT_AUTH_DB", str(db))
    import importlib
    import config
    import services.local_auth as la

    importlib.reload(config)
    importlib.reload(la)

    la.init_auth_db()
    uid = la.create_user("找回测试", "resetdemo@qq.com", "OldPass12")
    assert uid

    ok, err = la.reset_password_by_email("resetdemo@qq.com", "NewPass99")
    assert ok, err
    vok, vid, _ = la.verify_login("resetdemo@qq.com", "NewPass99")
    assert vok and int(vid) == int(uid)
    bad, _, _ = la.verify_login("resetdemo@qq.com", "OldPass12")
    assert not bad


def test_issue_reset_purpose_accepted(monkeypatch):
    from services import register_code as rc

    monkeypatch.setattr(
        rc,
        "_smtp_config",
        lambda: ("smtp.example.com", 465, "u", "p", "u@qq.com", True),
    )
    monkeypatch.setattr(rc, "_try_send_email", lambda **kw: (True, ""))
    monkeypatch.setattr(rc, "_store_code", lambda *a, **k: None)
    monkeypatch.setattr(rc, "_load_code", lambda *a, **k: None)
    ok, msg, _ = rc.issue_code("someone@qq.com", purpose="reset")
    assert ok, msg


def test_auth_bridge_reset_password(tmp_path, monkeypatch):
    db = tmp_path / "auth2.db"
    monkeypatch.setenv("AGENT_AUTH_DB", str(db))
    import importlib
    import config
    import services.local_auth as la
    import services.auth_bridge as ab

    importlib.reload(config)
    importlib.reload(la)
    importlib.reload(ab)

    la.init_auth_db()
    la.create_user("桥接找回", "bridge@qq.com", "OldPass12")
    ok, err = ab.reset_password("bridge@qq.com", "Bridge99a")
    assert ok, err
    vok, _, _ = la.verify_login("bridge@qq.com", "Bridge99a")
    assert vok
