# -*- coding: utf-8 -*-
"""面试/答辩 API 契约：观察占位、出题污染过滤、导出拒脏报告。"""
from __future__ import annotations

import asyncio
import base64
import json

import pytest
from starlette.requests import Request


def test_observation_placeholder_when_vision_disabled(monkeypatch):
    monkeypatch.setenv("INTERVIEW_OBS_VISION", "0")
    from app import api_ai_interview_observation

    body = {
        "image_base64": base64.b64encode(b"fake-jpeg-bytes-xxxx").decode("ascii"),
        "mime": "image/jpeg",
        "use_vision": False,
    }
    raw = json.dumps(body).encode("utf-8")
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/api/ai-analysis/interview/observation",
        "raw_path": b"/api/ai-analysis/interview/observation",
        "query_string": b"",
        "headers": [(b"content-type", b"application/json")],
        "client": ("127.0.0.1", 123),
        "server": ("test", 80),
        "session": {"user_id": 1},
    }

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    req = Request(scope, receive)

    async def _run():
        return await api_ai_interview_observation(req)

    resp = asyncio.run(_run())
    payload = json.loads(resp.body)
    assert payload.get("success") is True
    assert payload.get("placeholder") is True
    obs = payload.get("observation") or {}
    assert obs.get("placeholder") is True
    assert "占位" in (obs.get("text") or "")


def test_bad_report_heuristics():
    from services.interview_quality import is_dirty_report

    bad1 = "用户要求我作为面试官生成 8 道题……"
    bad2 = "## 面试题\n生成考察点……"
    good = "# 面试评分报告\n\n## 总体\n表达清晰。\n\n## 改进\n补测试。"
    assert is_dirty_report(bad1)[0] is True
    assert is_dirty_report(bad2)[0] is True
    assert is_dirty_report(good)[0] is False


def test_parse_interview_questions_filters_instruction_noise():
    from app import _parse_interview_questions

    polluted = (
        "用户要求我作为资深面试官生成面试题。\n"
        "1. 请说明你在项目中的职责边界与个人贡献？\n"
        "2. 若系统延迟升高，你会如何排查？\n"
    )
    qs = _parse_interview_questions(polluted, want=8)
    assert qs
    assert all("用户要求我作为" not in str(q) for q in qs)
