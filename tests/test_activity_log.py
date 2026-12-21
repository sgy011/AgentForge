# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path


def test_record_and_list(tmp_path, monkeypatch):
    from services import activity_log as m

    db = tmp_path / "activity.db"
    monkeypatch.setenv("AGENT_ACTIVITY_DB", str(db))
    m._ready = False

    m.record(
        user_id=7,
        event_type="auth.login.success",
        status="ok",
        ip="127.0.0.1",
        meta={"email": m.mask_email("demo@qq.com")},
    )
    m.record(
        user_id=7,
        event_type="chat.send",
        resource_type="session",
        resource_id="abc",
        meta={"mode": "cosight", "chars": 12},
    )
    m.record(
        user_id=None,
        event_type="auth.login.fail",
        status="fail",
        meta={"email": m.mask_email("x@y.com")},
    )

    items, total = m.list_events(limit=50, offset=0)
    assert total == 3
    assert items[0]["event_type"] in (
        "auth.login.fail",
        "chat.send",
        "auth.login.success",
    )
    assert any(i["event_label"] == "登录成功" for i in items)

    only_chat, n = m.list_events(event_type="chat.send")
    assert n == 1
    assert only_chat[0]["user_id"] == 7
    assert only_chat[0]["resource_id"] == "abc"

    by_user, n2 = m.list_events(user_id=7)
    assert n2 == 2


def test_mask_email():
    from services.activity_log import mask_email

    assert mask_email("demo@qq.com").startswith("de***@")
    assert "@qq.com" in mask_email("demo@qq.com")
    assert mask_email("ab@qq.com") == "a*@qq.com"
    assert mask_email("") == ""


def test_event_type_options():
    from services.activity_log import event_type_options

    opts = event_type_options()
    assert any(o["value"] == "upload.file" for o in opts)


def test_agent_task_type_stats(tmp_path, monkeypatch):
    from services import activity_log as m

    db = tmp_path / "activity.db"
    monkeypatch.setenv("AGENT_ACTIVITY_DB", str(db))
    m._ready = False

    # 带 task/preview 的富日志 → 按相近任务归类 Top
    m.record(
        user_id=1,
        event_type="chat.send",
        meta={"mode": "single", "task": "resume_optimize", "preview": "优化简历"},
    )
    m.record(
        user_id=1,
        event_type="chat.send",
        meta={"mode": "single", "preview": "帮我改写一下简历"},
    )
    m.record(
        user_id=2,
        event_type="chat.send",
        meta={"mode": "cosight", "preview": "分析这个项目代码"},
    )
    m.record(
        user_id=2,
        event_type="chat.send",
        meta={"mode": "cosight", "preview": "请做项目分析"},
    )
    m.record(
        user_id=3,
        event_type="chat.send",
        meta={"mode": "single", "preview": "什么是 Transformer"},
    )
    m.record(
        user_id=3,
        event_type="chat.send",
        meta={"mode": "single", "task": "doc_scan_ocr", "preview": "扫描成 PDF"},
    )
    m.record(user_id=3, event_type="auth.login.success", meta={})

    out = m.agent_task_type_stats(days=7, limit=20)
    assert out["ok"]
    assert out["limit"] == 20
    assert out["total"] >= 6
    by_id = {x["id"]: x for x in out["items"]}
    assert by_id["resume_optimize"]["calls"] >= 2
    assert by_id["project_analyze"]["calls"] >= 2
    assert by_id["resume_optimize"]["name"] == "简历优化改写"
