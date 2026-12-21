# -*- coding: utf-8 -*-
"""面试草稿会话持久化与历史删除契约。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from starlette.requests import Request


def _req(method: str, path: str, *, body: dict | None = None, user_id: int | None = 7) -> Request:
    raw = b""
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
    session = {}
    if user_id is not None:
        session["user_id"] = user_id
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")] if body is not None else [],
        "client": ("127.0.0.1", 123),
        "server": ("test", 80),
        "session": session,
    }

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request(scope, receive)


def test_interview_session_roundtrip(tmp_path, monkeypatch):
    import services.interview_session as IVS

    monkeypatch.setattr(IVS, "WORKSPACE", Path(tmp_path))

    uid = 42
    saved = IVS.save_session(
        uid,
        {
            "mode": "defense",
            "questions": ["题1", "题2"],
            "dialogue": [{"role": "assistant", "content": "你好"}],
            "question_index": 1,
            "follow_up_counts": {"0": 1},
        },
    )
    assert saved["mode"] == "defense"
    assert len(saved["questions"]) == 2
    assert saved["question_index"] == 1

    loaded = IVS.load_session(uid)
    assert loaded is not None
    assert loaded["questions"] == ["题1", "题2"]
    assert loaded["dialogue"][0]["content"] == "你好"

    assert IVS.clear_session(uid) is True
    assert IVS.load_session(uid) is None


def test_interview_session_api_auth_and_crud(tmp_path, monkeypatch):
    import services.interview_session as IVS
    from app import (
        api_ai_interview_session_delete,
        api_ai_interview_session_get,
        api_ai_interview_session_put,
    )

    monkeypatch.setattr(IVS, "WORKSPACE", Path(tmp_path))

    async def _run():
        unauth = await api_ai_interview_session_get(
            _req("GET", "/api/ai-analysis/interview/session", user_id=None)
        )
        assert unauth.status_code == 401

        empty = await api_ai_interview_session_get(_req("GET", "/api/ai-analysis/interview/session"))
        empty_body = json.loads(empty.body)
        assert empty_body.get("success") is True
        assert empty_body.get("session") is None

        put = await api_ai_interview_session_put(
            _req(
                "PUT",
                "/api/ai-analysis/interview/session",
                body={"mode": "interview", "questions": ["Q1", "Q2"], "dialogue": []},
            )
        )
        put_body = json.loads(put.body)
        assert put_body.get("success") is True
        assert put_body["session"]["questions"] == ["Q1", "Q2"]

        got = await api_ai_interview_session_get(_req("GET", "/api/ai-analysis/interview/session"))
        got_body = json.loads(got.body)
        assert got_body["session"]["questions"] == ["Q1", "Q2"]

        cleared = await api_ai_interview_session_delete(
            _req("DELETE", "/api/ai-analysis/interview/session")
        )
        assert json.loads(cleared.body).get("success") is True
        after = json.loads(
            (await api_ai_interview_session_get(_req("GET", "/api/ai-analysis/interview/session"))).body
        )
        assert after.get("session") is None

    asyncio.run(_run())


def test_delete_report_and_history_api(tmp_path, monkeypatch):
    from services import analysis_history
    from app import api_ai_interview_history_delete

    store_dir = tmp_path / "profile"
    store_file = store_dir / "analysis_reports.json"
    monkeypatch.setattr(analysis_history, "_DIR", store_dir)
    monkeypatch.setattr(analysis_history, "_FILE", store_file)

    rid = analysis_history.insert_report(
        user_id=7,
        kind="interview",
        title="测一场",
        report_md="# ok",
        meta={"mode": "interview"},
    )
    items = analysis_history.list_reports(user_id=7, kind="interview", limit=10)
    assert len(items) == 1
    assert items[0]["id"] == rid

    assert analysis_history.delete_report(rid, user_id=99) is False
    assert analysis_history.get_report(rid, user_id=7) is not None

    async def _run():
        bad = await api_ai_interview_history_delete(
            _req("DELETE", f"/api/ai-analysis/interview/history/{rid}", user_id=99), rid
        )
        assert bad.status_code == 404

        ok = await api_ai_interview_history_delete(
            _req("DELETE", f"/api/ai-analysis/interview/history/{rid}", user_id=7), rid
        )
        body = json.loads(ok.body)
        assert body.get("success") is True

    asyncio.run(_run())
    assert analysis_history.get_report(rid, user_id=7) is None
