# -*- coding: utf-8 -*-
"""学习成效仪器化 API：/api/learning/* 与社区互评挂载。"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["learning"])


def _j(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status)


def _uid(request: Request) -> Optional[int]:
    try:
        uid = request.session.get("user_id")
        return int(uid) if uid is not None else None
    except Exception:
        return None


async def _body(request: Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


@router.get("/api/learning/quiz/{quiz_id}")
async def learning_quiz_get(quiz_id: str):
    from services import learning_instrument as LI

    quiz = LI.resolve_quiz(quiz_id)
    if not quiz:
        return _j({"ok": False, "error": "题库不存在"}, 404)
    # 对外不回写标准答案
    public_q = []
    for q in quiz.get("questions") or []:
        public_q.append(
            {
                "id": q.get("id"),
                "prompt": q.get("prompt"),
            }
        )
    return _j(
        {
            "ok": True,
            "quiz_id": quiz.get("quiz_id"),
            "title": quiz.get("title"),
            "pass_score": quiz.get("pass_score", 0.8),
            "questions": public_q,
        }
    )


@router.post("/api/learning/quiz/{quiz_id}/submit")
async def learning_quiz_submit(request: Request, quiz_id: str):
    uid = _uid(request)
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    body = await _body(request)
    from services import learning_instrument as LI

    out = LI.submit_mastery(
        user_id=int(uid),
        quiz_id=quiz_id,
        phase=str(body.get("phase") or ""),
        answers=body.get("answers") if isinstance(body.get("answers"), dict) else body,
    )
    if not out.get("ok"):
        return _j(out, 400)
    return _j(out)


@router.get("/api/learning/mastery/{quiz_id}/me")
async def learning_mastery_me(request: Request, quiz_id: str):
    uid = _uid(request)
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services import learning_instrument as LI

    return _j(LI.mastery_summary(user_id=int(uid), quiz_id=quiz_id))


@router.post("/api/community/posts/{post_id}/peer-review")
async def community_peer_review(request: Request, post_id: int):
    uid = _uid(request)
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services import learning_instrument as LI
    from services import local_community

    try:
        local_community.init_db()
        post = local_community.get_post(int(post_id), viewer_id=int(uid))
    except Exception:
        post = None
    if not post:
        return _j({"ok": False, "error": "帖子不存在"}, 404)
    body = await _body(request)
    scores = body.get("scores") if isinstance(body.get("scores"), dict) else body
    out = LI.submit_peer_review(
        post_id=int(post_id),
        reviewer_id=int(uid),
        scores=scores if isinstance(scores, dict) else {},
        comment=str(body.get("comment") or ""),
    )
    return _j(out)


@router.get("/api/community/posts/{post_id}/peer-reviews")
async def community_peer_reviews(request: Request, post_id: int):
    from services import learning_instrument as LI

    try:
        limit = int(request.query_params.get("limit") or 50)
    except ValueError:
        limit = 50
    return _j(LI.list_peer_reviews(post_id=int(post_id), limit=limit))


@router.post("/api/learning/homework/grade")
async def learning_homework_grade(request: Request):
    uid = _uid(request)
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    body = await _body(request)
    pack_id = str(body.get("pack_id") or "").strip()
    files = body.get("files") if isinstance(body.get("files"), list) else []
    from services import learning_instrument as LI

    out = LI.grade_homework(user_id=int(uid), pack_id=pack_id, files=files)
    if not out.get("ok"):
        return _j(out, 400)
    return _j(out)


@router.get("/api/learning/homework/{pack_id}/me")
async def learning_homework_me(request: Request, pack_id: str):
    uid = _uid(request)
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services import learning_instrument as LI

    return _j(LI.latest_homework(user_id=int(uid), pack_id=pack_id))


@router.get("/api/learning/rubric")
async def learning_rubric():
    from services import learning_instrument as LI

    interview_quizzes = []
    for qid in ("interview_basics_v1", "interview_defense_v1", "rag_basics_v1"):
        q = LI.resolve_quiz(qid)
        if q:
            interview_quizzes.append(
                {
                    "quiz_id": q.get("quiz_id") or qid,
                    "title": q.get("title") or qid,
                    "pass_score": q.get("pass_score", 0.8),
                    "question_count": len(q.get("questions") or []),
                    "tags": q.get("tags") or [],
                }
            )
    return _j(
        {
            "ok": True,
            "peer_dimensions": list(LI.PEER_DIMENSIONS),
            "peer_scale": {"min": 1, "max": 5},
            "mastery_phases": ["pre", "post"],
            "mastery_pass_score_default": 0.8,
            "interview_quizzes": interview_quizzes,
            "commitment": {
                "mastery": "有 pre/post 分数轨迹可机读，不宣称课标全部掌握",
                "peer_review": "有结构化量规；种子帖不计成效",
                "homework": "清单/关键词批改，非深度语义批改",
                "interview_turn": "有最小 answer_rubric；终评仍靠模型+拒脏报告",
            },
        }
    )
