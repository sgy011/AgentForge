# -*- coding: utf-8 -*-
"""掌握度 / 互评量表 / 作业批改 — 机读契约。"""
from __future__ import annotations

from pathlib import Path

import pytest
from starlette.testclient import TestClient


@pytest.fixture()
def learning_env(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path / "ws"))
    from services import learning_instrument as LI

    monkeypatch.setattr(LI, "LEARNING_DB", tmp_path / "ws" / "learning.db")
    monkeypatch.setattr(LI, "QUIZ_DIR", tmp_path / "ws" / "quizzes")
    monkeypatch.setattr(LI, "HOMEWORK_EXPECT_DIR", tmp_path / "ws" / "homework")
    # 仍可读仓库默认题库
    LI.init_db()
    return LI


def test_mastery_pre_post_delta(learning_env):
    LI = learning_env
    quiz = LI.resolve_quiz("rag_basics_v1")
    assert quiz and len(quiz["questions"]) == 3

    pre = LI.submit_mastery(
        user_id=7,
        quiz_id="rag_basics_v1",
        phase="pre",
        answers={"q1": "生成", "q2": "幻觉", "q3": "分块"},
    )
    assert pre["ok"] and pre["correct"] == 2
    post = LI.submit_mastery(
        user_id=7,
        quiz_id="rag_basics_v1",
        phase="post",
        answers={"q1": "检索", "q2": "幻觉", "q3": "chunking"},
    )
    assert post["ok"] and post["score"] == 1.0
    summary = LI.mastery_summary(user_id=7, quiz_id="rag_basics_v1")
    assert summary["pre"]["score"] == pre["score"]
    assert summary["post"]["score"] == 1.0
    assert summary["improved"] is True
    assert summary["delta"] > 0
    assert summary["mastered"] is True


def test_peer_review_rubric(learning_env):
    LI = learning_env
    out = LI.submit_peer_review(
        post_id=101,
        reviewer_id=2,
        scores={"clarity": 5, "correctness": 4, "completeness": 3},
        comment="结构清楚",
    )
    assert out["ok"]
    assert out["overall"] == 4.0
    listed = LI.list_peer_reviews(post_id=101)
    assert listed["count"] == 1
    assert listed["avg_overall"] == 4.0
    assert listed["dimensions"] == ["clarity", "correctness", "completeness"]


def test_homework_auto_grade_pass(learning_env):
    LI = learning_env
    readme = Path("docs/blind_test/20261031_rag_homework/input/README.md").read_text(
        encoding="utf-8"
    )
    n1 = Path(
        "docs/blind_test/20261031_rag_homework/input/notes/01_rag_intro.md"
    ).read_text(encoding="utf-8")
    n2 = Path(
        "docs/blind_test/20261031_rag_homework/input/notes/02_chunking.md"
    ).read_text(encoding="utf-8")
    out = LI.grade_homework(
        user_id=3,
        pack_id="20261031_rag_homework",
        files=[
            {"name": "README.md", "text": readme},
            {"name": "notes/01_rag_intro.md", "text": n1},
            {"name": "notes/02_chunking.md", "text": n2},
        ],
    )
    assert out["ok"] is True
    assert out["passed"] is True
    assert out["score"] >= 0.67
    latest = LI.latest_homework(user_id=3, pack_id="20261031_rag_homework")
    assert latest["latest"] and latest["latest"]["passed"] is True


def test_homework_auto_grade_fail_missing(learning_env):
    LI = learning_env
    out = LI.grade_homework(
        user_id=3,
        pack_id="20261031_rag_homework",
        files=[{"name": "README.md", "text": "hello"}],
    )
    assert out["ok"] is True
    assert out["passed"] is False
    assert "notes/01_rag_intro.md" in out["detail"]["missing_files"]


def test_learning_http_rubric_and_quiz(app_module):
    c = TestClient(app_module.app)
    r = c.get("/api/learning/rubric")
    assert r.status_code == 200 and r.json().get("ok")
    assert "clarity" in r.json().get("peer_dimensions")
    q = c.get("/api/learning/quiz/rag_basics_v1")
    assert q.status_code == 200 and q.json().get("ok")
    body = q.json()
    assert body["questions"] and "answer" not in body["questions"][0]
