# -*- coding: utf-8 -*-
"""面试/答辩草稿会话（用户维度持久化，跨设备可续）。

sessionStorage 仍作前端缓存；权威状态以本模块落盘为准。
断线/刷新：先读 sessionStorage，失败再 GET /api/ai-analysis/interview/session。
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional

from config import WORKSPACE

_MAX_QUESTIONS = 30
_MAX_DIALOGUE = 200


def _path(user_id: int) -> Path:
    d = WORKSPACE / "users" / str(int(user_id)) / "interview"
    d.mkdir(parents=True, exist_ok=True)
    return d / "session.json"


def save_session(user_id: int, payload: Dict[str, Any]) -> Dict[str, Any]:
    uid = int(user_id)
    mode = str(payload.get("mode") or "interview").strip().lower()
    if mode not in ("interview", "defense"):
        mode = "interview"
    questions = payload.get("questions") or []
    if not isinstance(questions, list):
        questions = []
    questions = questions[:_MAX_QUESTIONS]
    dialogue = payload.get("dialogue") or []
    if not isinstance(dialogue, list):
        dialogue = []
    dialogue = dialogue[:_MAX_DIALOGUE]
    follow = payload.get("follow_up_counts") or {}
    if not isinstance(follow, dict):
        follow = {}
    try:
        q_index = int(payload.get("question_index") or 0)
    except (TypeError, ValueError):
        q_index = 0
    q_index = max(0, min(q_index, max(0, len(questions) - 1)))

    # 保留既有 session_id，便于前端对齐「同一场」
    prev: Optional[Dict[str, Any]] = None
    existing_id = ""
    try:
        path = _path(uid)
        if path.is_file():
            old = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(old, dict):
                existing_id = str(old.get("session_id") or "").strip()
                prev = old
    except Exception:
        prev = None
        existing_id = ""

    sid = str(payload.get("session_id") or existing_id or "").strip()
    if not sid:
        sid = f"iv_{uuid.uuid4().hex[:12]}"

    quiz_id = str(payload.get("quiz_id") or (prev or {}).get("quiz_id") or "").strip()
    if not quiz_id:
        quiz_id = (
            "interview_defense_v1" if mode == "defense" else "interview_basics_v1"
        )

    data = {
        "session_id": sid,
        "mode": mode,
        "quiz_id": quiz_id,
        "questions": questions,
        "dialogue": dialogue,
        "question_index": q_index,
        "follow_up_counts": follow,
        "updated_at": int(time.time()),
        "created_at": int((prev or {}).get("created_at") or time.time()),
    }
    path = _path(uid)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def load_session(user_id: int) -> Optional[Dict[str, Any]]:
    path = _path(int(user_id))
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    qs = data.get("questions") or []
    if not isinstance(qs, list) or not qs:
        return None
    if not data.get("session_id"):
        data["session_id"] = f"iv_{uuid.uuid4().hex[:12]}"
    if not data.get("quiz_id"):
        mode = str(data.get("mode") or "interview")
        data["quiz_id"] = (
            "interview_defense_v1" if mode == "defense" else "interview_basics_v1"
        )
    return data


def resume_session(user_id: int) -> Dict[str, Any]:
    """断线续面：返回可机读恢复包（无会话则 ok=False）。"""
    sess = load_session(int(user_id))
    if not sess:
        return {"ok": False, "resumable": False, "session": None, "error": "no_session"}
    return {
        "ok": True,
        "resumable": True,
        "session": sess,
        "session_id": sess.get("session_id"),
        "quiz_id": sess.get("quiz_id"),
        "question_index": sess.get("question_index"),
        "question_count": len(sess.get("questions") or []),
        "dialogue_turns": len(sess.get("dialogue") or []),
        "updated_at": sess.get("updated_at"),
    }


def clear_session(user_id: int) -> bool:
    path = _path(int(user_id))
    if path.is_file():
        try:
            path.unlink()
            return True
        except OSError:
            return False
    return False
