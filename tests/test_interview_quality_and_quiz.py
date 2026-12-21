# -*- coding: utf-8 -*-
"""面试质量闸门 + 专用前后测题库。"""
from __future__ import annotations

import asyncio
import json

from starlette.requests import Request


def test_interview_quizzes_resolve():
    from services import learning_instrument as LI

    for qid in ("interview_basics_v1", "interview_defense_v1"):
        q = LI.resolve_quiz(qid)
        assert q and q.get("questions"), qid
        assert q.get("quiz_id") == qid


def test_interview_mastery_pre_post_delta(tmp_path, monkeypatch):
    from services import learning_instrument as LI

    monkeypatch.setattr(LI, "LEARNING_DB", tmp_path / "learning.db")
    LI.init_db()
    pre = LI.submit_mastery(
        user_id=9,
        quiz_id="interview_basics_v1",
        phase="pre",
        answers={"q1": "错", "q2": "错", "q3": "错", "q4": "错"},
    )
    assert pre.get("ok")
    post = LI.submit_mastery(
        user_id=9,
        quiz_id="interview_basics_v1",
        phase="post",
        answers={
            "q1": "STAR",
            "q2": "具体机制",
            "q3": "出题",
            "q4": "服务端会话",
        },
    )
    assert post.get("ok")
    summary = LI.mastery_summary(user_id=9, quiz_id="interview_basics_v1")
    assert summary.get("pre") and summary.get("post")
    assert float(summary.get("delta") or 0) > 0
    assert summary.get("improved") is True


def test_dirty_report_and_turn_rubric():
    from services.interview_quality import is_dirty_report, min_turn_rubric

    dirty, why = is_dirty_report("用户要求我作为面试官生成 8 道题……")
    assert dirty and why
    dirty2, _ = is_dirty_report(
        "# 面试评分报告\n\n## 总体\n表达清晰。\n\n## 改进\n补测试与监控。\n"
    )
    assert dirty2 is False

    weak = min_turn_rubric(question="RAG 怎么做召回？", answer="嗯")
    assert weak["ok"] is False
    strong = min_turn_rubric(
        question="RAG 怎么做召回？",
        answer="我们用向量召回加 BM25 混合，阈值 0.55，并做 RRF 融合。",
    )
    assert strong["ok"] is True
    assert strong["score"] >= 0.45


def test_session_resume_keeps_session_id(tmp_path, monkeypatch):
    import services.interview_session as IVS

    monkeypatch.setattr(IVS, "WORKSPACE", tmp_path)
    s1 = IVS.save_session(
        11,
        {
            "mode": "interview",
            "questions": ["题A", "题B"],
            "dialogue": [{"role": "user", "content": "答1"}],
            "question_index": 1,
        },
    )
    assert s1.get("session_id")
    assert s1.get("quiz_id") == "interview_basics_v1"
    sid = s1["session_id"]
    # 模拟断线：只靠服务端恢复
    r = IVS.resume_session(11)
    assert r["resumable"] is True
    assert r["session_id"] == sid
    assert r["question_index"] == 1
    assert r["question_count"] == 2
    s2 = IVS.save_session(
        11,
        {
            "mode": "interview",
            "questions": ["题A", "题B"],
            "dialogue": [
                {"role": "user", "content": "答1"},
                {"role": "assistant", "content": "追问"},
            ],
            "question_index": 1,
        },
    )
    assert s2["session_id"] == sid


def _req(method: str, path: str, *, body: dict | None = None, user_id: int = 3) -> Request:
    raw = b""
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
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
        "session": {"user_id": user_id},
    }

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    return Request(scope, receive)


def test_export_rejects_dirty_report():
    from app import api_ai_interview_export

    async def _run():
        resp = await api_ai_interview_export(
            _req(
                "POST",
                "/api/ai-analysis/interview/export",
                body={"report_md": "用户要求我作为面试官生成面试题。\n1. a\n2. b"},
            )
        )
        assert resp.status_code == 400
        body = json.loads(resp.body)
        assert body.get("ok") is False
        assert body.get("reason") or body.get("error")

    asyncio.run(_run())


def test_turn_rejects_filler_answer(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test")
    from app import api_ai_interview_turn

    async def _run():
        resp = await api_ai_interview_turn(
            _req(
                "POST",
                "/api/ai-analysis/interview/turn",
                body={
                    "mode": "interview",
                    "questions": ["请说明 RAG 召回与重排怎么做？"],
                    "dialogue": [],
                    "user_message": "嗯",
                    "question_index": 0,
                    "follow_up_counts": {},
                },
            )
        )
        assert resp.status_code == 400
        body = json.loads(resp.body)
        assert body.get("answer_rubric")
        assert body["answer_rubric"]["ok"] is False

    asyncio.run(_run())
