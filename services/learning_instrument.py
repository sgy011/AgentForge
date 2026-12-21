# -*- coding: utf-8 -*-
"""学习成效最小仪器化：掌握度前后测、同伴互评量表、作业自动批改。

证据落在 workspace/learning.db；题库/量规/作业期望可落盘 JSON，便于第三人复验。
语义「是否真正学会」仍受题目质量约束；本模块只保证**可机读分数轨迹**。
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from config import WORKSPACE

LEARNING_DB = Path(WORKSPACE) / "learning.db"
QUIZ_DIR = Path(WORKSPACE) / "zsk" / ".learning" / "quizzes"
HOMEWORK_EXPECT_DIR = Path(WORKSPACE) / "zsk" / ".learning" / "homework"
# 仓库内置默认（可被 workspace 覆盖）
REPO_DEFAULTS = Path(__file__).resolve().parents[1] / "evals" / "learning"

PEER_DIMENSIONS = ("clarity", "correctness", "completeness")


def _conn() -> sqlite3.Connection:
    LEARNING_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(LEARNING_DB), timeout=30)
    con.row_factory = sqlite3.Row
    return con


def init_db() -> None:
    with _conn() as con:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS mastery_attempts (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL,
              quiz_id TEXT NOT NULL,
              phase TEXT NOT NULL,
              score REAL NOT NULL,
              total INTEGER NOT NULL,
              correct INTEGER NOT NULL,
              answers_json TEXT NOT NULL,
              created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_mastery_user_quiz
              ON mastery_attempts(user_id, quiz_id, phase, created_at DESC);

            CREATE TABLE IF NOT EXISTS peer_reviews (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              post_id INTEGER NOT NULL,
              reviewer_id INTEGER NOT NULL,
              clarity INTEGER NOT NULL,
              correctness INTEGER NOT NULL,
              completeness INTEGER NOT NULL,
              overall REAL NOT NULL,
              comment TEXT NOT NULL DEFAULT '',
              created_at INTEGER NOT NULL,
              UNIQUE(post_id, reviewer_id)
            );
            CREATE INDEX IF NOT EXISTS idx_peer_post ON peer_reviews(post_id, created_at DESC);

            CREATE TABLE IF NOT EXISTS homework_grades (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL,
              pack_id TEXT NOT NULL,
              score REAL NOT NULL,
              passed INTEGER NOT NULL,
              detail_json TEXT NOT NULL,
              created_at INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_hw_user_pack
              ON homework_grades(user_id, pack_id, created_at DESC);
            """
        )


def _load_json(path: Path) -> Optional[Dict[str, Any]]:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def resolve_quiz(quiz_id: str) -> Optional[Dict[str, Any]]:
    qid = (quiz_id or "").strip()
    if not qid or "/" in qid or "\\" in qid or ".." in qid:
        return None
    for base in (QUIZ_DIR, REPO_DEFAULTS / "quizzes"):
        data = _load_json(base / f"{qid}.json")
        if data and data.get("questions"):
            data = dict(data)
            data["quiz_id"] = qid
            return data
    return None


def _norm(s: str) -> str:
    return " ".join((s or "").strip().lower().split())


def grade_quiz_answers(
    quiz: Dict[str, Any], answers: Dict[str, Any]
) -> Tuple[float, int, int, List[Dict[str, Any]]]:
    questions = list(quiz.get("questions") or [])
    total = len(questions)
    correct = 0
    detail: List[Dict[str, Any]] = []
    for q in questions:
        qid = str(q.get("id") or "")
        raw = answers.get(qid)
        if raw is None and isinstance(answers.get("answers"), dict):
            raw = answers["answers"].get(qid)
        got = _norm(str(raw or ""))
        expect = _norm(str(q.get("answer") or ""))
        aliases = [_norm(str(a)) for a in (q.get("aliases") or [])]
        ok = bool(got) and (got == expect or got in aliases or expect in got)
        if ok:
            correct += 1
        detail.append({"id": qid, "ok": ok, "got": got[:120]})
    score = (correct / total) if total else 0.0
    return round(score, 4), correct, total, detail


def submit_mastery(
    *,
    user_id: int,
    quiz_id: str,
    phase: str,
    answers: Dict[str, Any],
) -> Dict[str, Any]:
    init_db()
    phase = (phase or "").strip().lower()
    if phase not in ("pre", "post"):
        return {"ok": False, "error": "phase 须为 pre 或 post"}
    quiz = resolve_quiz(quiz_id)
    if not quiz:
        return {"ok": False, "error": "题库不存在"}
    score, correct, total, detail = grade_quiz_answers(quiz, answers or {})
    ts = int(time.time())
    with _conn() as con:
        cur = con.execute(
            """
            INSERT INTO mastery_attempts
              (user_id, quiz_id, phase, score, total, correct, answers_json, created_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (
                int(user_id),
                str(quiz_id),
                phase,
                float(score),
                int(total),
                int(correct),
                json.dumps({"answers": answers, "detail": detail}, ensure_ascii=False),
                ts,
            ),
        )
        aid = int(cur.lastrowid)
    return {
        "ok": True,
        "attempt_id": aid,
        "quiz_id": quiz_id,
        "phase": phase,
        "score": score,
        "correct": correct,
        "total": total,
        "detail": detail,
        "created_at": ts,
    }


def mastery_summary(*, user_id: int, quiz_id: str) -> Dict[str, Any]:
    init_db()
    with _conn() as con:
        def _latest(phase: str) -> Optional[Dict[str, Any]]:
            row = con.execute(
                """
                SELECT id, score, correct, total, created_at FROM mastery_attempts
                WHERE user_id=? AND quiz_id=? AND phase=?
                ORDER BY created_at DESC, id DESC LIMIT 1
                """,
                (int(user_id), str(quiz_id), phase),
            ).fetchone()
            if not row:
                return None
            return {
                "attempt_id": int(row["id"]),
                "score": float(row["score"]),
                "correct": int(row["correct"]),
                "total": int(row["total"]),
                "created_at": int(row["created_at"]),
            }

        pre, post = _latest("pre"), _latest("post")
    delta = None
    improved = None
    if pre is not None and post is not None:
        delta = round(float(post["score"]) - float(pre["score"]), 4)
        improved = delta > 0
    return {
        "ok": True,
        "quiz_id": quiz_id,
        "pre": pre,
        "post": post,
        "delta": delta,
        "improved": improved,
        "mastered": bool(post and float(post["score"]) >= 0.8),
    }


def _clamp_dim(v: Any) -> int:
    try:
        n = int(v)
    except Exception:
        n = 0
    return max(1, min(5, n))


def submit_peer_review(
    *,
    post_id: int,
    reviewer_id: int,
    scores: Dict[str, Any],
    comment: str = "",
) -> Dict[str, Any]:
    init_db()
    # 种子/演示帖不计入教学互评成效
    try:
        from services import local_community as lc

        post = lc.get_post(int(post_id), record_view=False)
        if post and post.get("is_seed"):
            return {
                "ok": False,
                "error": "seed_post_excluded",
                "message": "种子/演示帖不计入互评成效，请选择真实同学帖",
                "post_id": int(post_id),
            }
    except Exception:
        pass
    scores = scores or {}
    vals = {d: _clamp_dim(scores.get(d)) for d in PEER_DIMENSIONS}
    overall = round(sum(vals.values()) / len(PEER_DIMENSIONS), 4)
    ts = int(time.time())
    with _conn() as con:
        con.execute(
            """
            INSERT INTO peer_reviews
              (post_id, reviewer_id, clarity, correctness, completeness, overall, comment, created_at)
            VALUES (?,?,?,?,?,?,?,?)
            ON CONFLICT(post_id, reviewer_id) DO UPDATE SET
              clarity=excluded.clarity,
              correctness=excluded.correctness,
              completeness=excluded.completeness,
              overall=excluded.overall,
              comment=excluded.comment,
              created_at=excluded.created_at
            """,
            (
                int(post_id),
                int(reviewer_id),
                vals["clarity"],
                vals["correctness"],
                vals["completeness"],
                overall,
                (comment or "")[:1000],
                ts,
            ),
        )
    return {
        "ok": True,
        "post_id": int(post_id),
        "reviewer_id": int(reviewer_id),
        "scores": vals,
        "overall": overall,
        "dimensions": list(PEER_DIMENSIONS),
        "created_at": ts,
    }


def list_peer_reviews(*, post_id: int, limit: int = 50) -> Dict[str, Any]:
    init_db()
    lim = max(1, min(int(limit or 50), 100))
    with _conn() as con:
        rows = con.execute(
            """
            SELECT reviewer_id, clarity, correctness, completeness, overall, comment, created_at
            FROM peer_reviews WHERE post_id=? ORDER BY created_at DESC LIMIT ?
            """,
            (int(post_id), lim),
        ).fetchall()
    items = [
        {
            "reviewer_id": int(r["reviewer_id"]),
            "scores": {
                "clarity": int(r["clarity"]),
                "correctness": int(r["correctness"]),
                "completeness": int(r["completeness"]),
            },
            "overall": float(r["overall"]),
            "comment": r["comment"] or "",
            "created_at": int(r["created_at"]),
        }
        for r in rows
    ]
    avg = round(sum(i["overall"] for i in items) / len(items), 4) if items else None
    return {
        "ok": True,
        "post_id": int(post_id),
        "count": len(items),
        "avg_overall": avg,
        "dimensions": list(PEER_DIMENSIONS),
        "items": items,
    }


def resolve_homework_expect(pack_id: str) -> Optional[Dict[str, Any]]:
    pid = (pack_id or "").strip()
    if not pid or "/" in pid or "\\" in pid or ".." in pid:
        return None
    for base in (HOMEWORK_EXPECT_DIR, REPO_DEFAULTS / "homework"):
        data = _load_json(base / f"{pid}.json")
        if data:
            data = dict(data)
            data["pack_id"] = pid
            return data
    # 盲测包旁路：docs/blind_test/<pack>/expect.json
    blind = (
        Path(__file__).resolve().parents[1]
        / "docs"
        / "blind_test"
        / pid
        / "expect.json"
    )
    data = _load_json(blind)
    if data:
        data = dict(data)
        data["pack_id"] = pid
        return data
    return None


def grade_homework(
    *,
    user_id: int,
    pack_id: str,
    files: Sequence[Dict[str, Any]],
) -> Dict[str, Any]:
    """按期望清单自动批改：必有文件名 + README 关键词命中率。"""
    init_db()
    expect = resolve_homework_expect(pack_id)
    if not expect:
        return {"ok": False, "error": "作业期望不存在"}
    file_map: Dict[str, str] = {}
    for f in files or []:
        if not isinstance(f, dict):
            continue
        name = str(f.get("name") or f.get("path") or "").replace("\\", "/").lstrip("./")
        if not name:
            continue
        file_map[name] = str(f.get("text") or f.get("content") or "")

    must_files = [str(x) for x in (expect.get("must_contain_files") or [])]
    missing = [m for m in must_files if m not in file_map]
    file_score = 1.0 if must_files and not missing else (0.0 if must_files else 1.0)

    keywords = [str(x) for x in (expect.get("must_keywords_in_readme") or [])]
    readme_text = ""
    for key in ("README.md", "input/README.md", "readme.md"):
        if key in file_map:
            readme_text = file_map[key]
            break
    if not readme_text and file_map:
        # 任取含 readme 的
        for k, v in file_map.items():
            if "readme" in k.lower():
                readme_text = v
                break
    hit = 0
    for kw in keywords:
        if kw and kw.lower() in readme_text.lower():
            hit += 1
    kw_score = (hit / len(keywords)) if keywords else 1.0

    # 加权：文件 0.5 + 关键词 0.5
    score = round(0.5 * file_score + 0.5 * kw_score, 4)
    min_score = float(expect.get("min_score") or 0.67)
    passed = score >= min_score and not missing
    detail = {
        "missing_files": missing,
        "keyword_hit": hit,
        "keyword_total": len(keywords),
        "file_score": file_score,
        "kw_score": round(kw_score, 4),
        "min_score": min_score,
        "files_submitted": list(file_map.keys()),
    }
    ts = int(time.time())
    with _conn() as con:
        cur = con.execute(
            """
            INSERT INTO homework_grades
              (user_id, pack_id, score, passed, detail_json, created_at)
            VALUES (?,?,?,?,?,?)
            """,
            (
                int(user_id),
                str(pack_id),
                float(score),
                1 if passed else 0,
                json.dumps(detail, ensure_ascii=False),
                ts,
            ),
        )
        gid = int(cur.lastrowid)
    return {
        "ok": True,
        "grade_id": gid,
        "pack_id": pack_id,
        "score": score,
        "passed": passed,
        "detail": detail,
        "created_at": ts,
    }


def latest_homework(*, user_id: int, pack_id: str) -> Dict[str, Any]:
    init_db()
    with _conn() as con:
        row = con.execute(
            """
            SELECT id, score, passed, detail_json, created_at FROM homework_grades
            WHERE user_id=? AND pack_id=?
            ORDER BY created_at DESC, id DESC LIMIT 1
            """,
            (int(user_id), str(pack_id)),
        ).fetchone()
    if not row:
        return {"ok": True, "pack_id": pack_id, "latest": None}
    detail = {}
    try:
        detail = json.loads(row["detail_json"] or "{}")
    except Exception:
        pass
    return {
        "ok": True,
        "pack_id": pack_id,
        "latest": {
            "grade_id": int(row["id"]),
            "score": float(row["score"]),
            "passed": bool(row["passed"]),
            "detail": detail,
            "created_at": int(row["created_at"]),
        },
    }
