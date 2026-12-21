# -*- coding: utf-8 -*-
"""LLM Token 用量落盘（workspace/usage.db）。"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

_TZ_CN = timezone(timedelta(hours=8))

# 单次对话累计：ContextVar 记 turn_id；可变 dict 跨线程共享（Cosight 多线程 LLM）
_turn_id_var: ContextVar[Optional[str]] = ContextVar("usage_turn_id", default=None)
_turns_lock = threading.Lock()
_active_turns: Dict[str, Dict[str, Any]] = {}
_user_active_turn: Dict[int, str] = {}


def _resolve_turn_id() -> Optional[str]:
    tid = _turn_id_var.get()
    if tid:
        return tid
    try:
        from config import current_request_user_id

        uid = current_request_user_id()
    except Exception:
        uid = None
    with _turns_lock:
        if uid is not None:
            mapped = _user_active_turn.get(int(uid))
            if mapped:
                return mapped
        # Cosight 深层线程可能既无 turn ContextVar 也无 user：仅当全局只有一轮活跃时回挂
        if len(_active_turns) == 1:
            return next(iter(_active_turns.keys()))
    return None


def _current_turn_user_id() -> Optional[int]:
    try:
        from config import current_request_user_id

        uid = current_request_user_id()
        if uid is not None:
            return int(uid)
    except Exception:
        pass
    tid = _resolve_turn_id()
    if not tid:
        return None
    with _turns_lock:
        acc = _active_turns.get(tid) or {}
        u = acc.get("user_id")
    try:
        return int(u) if u is not None else None
    except (TypeError, ValueError):
        return None


def begin_turn_usage(*, user_id: Optional[int] = None) -> None:
    uid = user_id
    if uid is None:
        try:
            from config import current_request_user_id

            u = current_request_user_id()
            if u is not None:
                uid = int(u)
        except Exception:
            uid = None
    else:
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            uid = None
    tid = uuid.uuid4().hex
    acc: Dict[str, Any] = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "calls": 0,
        "start_ts": int(time.time()),
        "user_id": uid,
    }
    with _turns_lock:
        _active_turns[tid] = acc
        if uid is not None:
            _user_active_turn[uid] = tid
    _turn_id_var.set(tid)


def attach_turn_for_user(user_id: Optional[int] = None) -> bool:
    """在 Cosight 等子线程里挂回当前用户的活跃 turn（ContextVar 不跨线程）。"""
    uid = user_id
    if uid is None:
        try:
            from config import current_request_user_id

            u = current_request_user_id()
            if u is not None:
                uid = int(u)
        except Exception:
            uid = None
    else:
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            return False
    if uid is None:
        return False
    with _turns_lock:
        tid = _user_active_turn.get(uid)
    if not tid:
        return False
    _turn_id_var.set(tid)
    return True


def note_turn_usage(
    *, prompt_tokens: int = 0, completion_tokens: int = 0, total_tokens: int = 0
) -> None:
    tid = _resolve_turn_id()
    if not tid:
        return
    pt = max(0, int(prompt_tokens or 0))
    ct = max(0, int(completion_tokens or 0))
    tt = max(0, int(total_tokens or 0))
    if tt <= 0:
        tt = pt + ct
    if tt <= 0 and pt <= 0 and ct <= 0:
        return
    with _turns_lock:
        acc = _active_turns.get(tid)
        if not acc:
            return
        acc["prompt_tokens"] = int(acc.get("prompt_tokens") or 0) + pt
        acc["completion_tokens"] = int(acc.get("completion_tokens") or 0) + ct
        acc["total_tokens"] = int(acc.get("total_tokens") or 0) + tt
        acc["calls"] = int(acc.get("calls") or 0) + 1


def _sum_tokens_since(user_id: Optional[int], since_ts: int) -> Dict[str, int]:
    if user_id is None or since_ts <= 0:
        return {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0}
    init_usage_db()
    with _conn() as con:
        row = con.execute(
            """
            SELECT COALESCE(SUM(prompt_tokens),0),
                   COALESCE(SUM(completion_tokens),0),
                   COALESCE(SUM(total_tokens),0),
                   COUNT(*)
            FROM usage_events
            WHERE user_id=? AND ts>=?
            """,
            (int(user_id), int(since_ts)),
        ).fetchone()
    return {
        "prompt_tokens": int(row[0] or 0) if row else 0,
        "completion_tokens": int(row[1] or 0) if row else 0,
        "total_tokens": int(row[2] or 0) if row else 0,
        "calls": int(row[3] or 0) if row else 0,
    }


def end_turn_usage() -> Optional[Dict[str, int]]:
    tid = _turn_id_var.get()
    acc: Optional[Dict[str, Any]] = None
    with _turns_lock:
        if tid and tid in _active_turns:
            acc = dict(_active_turns.pop(tid))
            uid = acc.get("user_id")
            if uid is not None and _user_active_turn.get(int(uid)) == tid:
                _user_active_turn.pop(int(uid), None)
        elif tid is None:
            # 尝试按当前用户取
            try:
                from config import current_request_user_id

                u = current_request_user_id()
            except Exception:
                u = None
            if u is not None:
                tid2 = _user_active_turn.pop(int(u), None)
                if tid2 and tid2 in _active_turns:
                    acc = dict(_active_turns.pop(tid2))
    _turn_id_var.set(None)
    if not acc:
        return None
    snap = {
        "prompt_tokens": int(acc.get("prompt_tokens") or 0),
        "completion_tokens": int(acc.get("completion_tokens") or 0),
        "total_tokens": int(acc.get("total_tokens") or 0),
        "calls": int(acc.get("calls") or 0),
    }
    # Cosight 等子线程可能只写了 DB：取内存与落盘较大者
    since = max(0, int(acc.get("start_ts") or 0) - 2)
    db = _sum_tokens_since(acc.get("user_id"), since)
    if db["total_tokens"] > snap["total_tokens"]:
        return db
    return snap


def _db_path() -> Path:
    try:
        from config import WORKSPACE

        root = Path(WORKSPACE)
    except Exception:
        root = Path(__file__).resolve().parent.parent / "workspace"
    env = (os.getenv("AGENT_USAGE_DB") or "").strip()
    return Path(env) if env else (root / "usage.db")


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_usage_db() -> None:
    with _conn() as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS usage_events (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts INTEGER NOT NULL,
              day TEXT NOT NULL,
              user_id INTEGER,
              model TEXT,
              prompt_tokens INTEGER NOT NULL DEFAULT 0,
              completion_tokens INTEGER NOT NULL DEFAULT 0,
              total_tokens INTEGER NOT NULL DEFAULT 0,
              source TEXT
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_usage_day ON usage_events(day)"
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_usage_user_day ON usage_events(user_id, day)"
        )


def _day_str(ts: Optional[int] = None) -> str:
    t = int(ts if ts is not None else time.time())
    return datetime.fromtimestamp(t, tz=_TZ_CN).strftime("%Y-%m-%d")


def record(
    *,
    user_id: Optional[int] = None,
    model: str = "",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
    total_tokens: int = 0,
    source: str = "",
    ts: Optional[int] = None,
) -> None:
    pt = max(0, int(prompt_tokens or 0))
    ct = max(0, int(completion_tokens or 0))
    tt = max(0, int(total_tokens or 0))
    if tt <= 0:
        tt = pt + ct
    if tt <= 0 and pt <= 0 and ct <= 0:
        return
    if user_id is None:
        user_id = _current_turn_user_id()
    if user_id is None:
        # 深层线程无 ContextVar：从活跃 turn 回填，避免 usage.db 落成 user_id=NULL
        tid = _resolve_turn_id()
        if tid:
            with _turns_lock:
                u = (_active_turns.get(tid) or {}).get("user_id")
            try:
                user_id = int(u) if u is not None else None
            except (TypeError, ValueError):
                user_id = None
    try:
        note_turn_usage(prompt_tokens=pt, completion_tokens=ct, total_tokens=tt)
    except Exception:
        pass
    now = int(ts if ts is not None else time.time())
    try:
        init_usage_db()
        with _conn() as con:
            con.execute(
                """
                INSERT INTO usage_events
                  (ts, day, user_id, model, prompt_tokens, completion_tokens, total_tokens, source)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (
                    now,
                    _day_str(now),
                    int(user_id) if user_id is not None else None,
                    (model or "")[:120],
                    pt,
                    ct,
                    tt,
                    (source or "")[:80],
                ),
            )
    except Exception as e:
        logger.debug("usage_meter.record failed: %s", e)


def record_from_usage_obj(
    usage: Any,
    *,
    model: str = "",
    source: str = "",
    user_id: Optional[int] = None,
) -> None:
    if usage is None:
        return
    try:
        if user_id is None:
            from config import current_request_user_id

            user_id = current_request_user_id()
    except Exception:
        pass
    try:
        pt = int(getattr(usage, "prompt_tokens", None) or 0)
        ct = int(getattr(usage, "completion_tokens", None) or 0)
        tt = int(getattr(usage, "total_tokens", None) or 0)
    except Exception:
        if isinstance(usage, dict):
            pt = int(usage.get("prompt_tokens") or usage.get("input") or 0)
            ct = int(usage.get("completion_tokens") or usage.get("output") or 0)
            tt = int(usage.get("total_tokens") or usage.get("total") or 0)
        else:
            return
    record(
        user_id=user_id,
        model=model,
        prompt_tokens=pt,
        completion_tokens=ct,
        total_tokens=tt,
        source=source,
    )


def maybe_record_response(response: Any, *, model: str = "", source: str = "") -> None:
    if response is None:
        return
    usage = getattr(response, "usage", None)
    if usage is None and isinstance(response, dict):
        usage = response.get("usage")
    if not model:
        try:
            model = str(getattr(response, "model", None) or "")
        except Exception:
            model = ""
    record_from_usage_obj(usage, model=model, source=source)


def daily_totals(
    *, day_from: str = "", day_to: str = "", limit: int = 90
) -> List[Dict[str, Any]]:
    init_usage_db()
    lim = max(1, min(int(limit or 90), 366))
    with _conn() as con:
        if day_from and day_to:
            rows = con.execute(
                """
                SELECT day,
                       COALESCE(SUM(prompt_tokens),0) AS prompt_tokens,
                       COALESCE(SUM(completion_tokens),0) AS completion_tokens,
                       COALESCE(SUM(total_tokens),0) AS total_tokens,
                       COUNT(*) AS calls
                FROM usage_events
                WHERE day >= ? AND day <= ?
                GROUP BY day
                ORDER BY day DESC
                LIMIT ?
                """,
                (day_from, day_to, lim),
            ).fetchall()
        else:
            rows = con.execute(
                """
                SELECT day,
                       COALESCE(SUM(prompt_tokens),0) AS prompt_tokens,
                       COALESCE(SUM(completion_tokens),0) AS completion_tokens,
                       COALESCE(SUM(total_tokens),0) AS total_tokens,
                       COUNT(*) AS calls
                FROM usage_events
                GROUP BY day
                ORDER BY day DESC
                LIMIT ?
                """,
                (lim,),
            ).fetchall()
    return [
        {
            "day": r["day"],
            "prompt_tokens": int(r["prompt_tokens"] or 0),
            "completion_tokens": int(r["completion_tokens"] or 0),
            "total_tokens": int(r["total_tokens"] or 0),
            "calls": int(r["calls"] or 0),
        }
        for r in rows
    ]


def by_user(*, day: str = "", limit: int = 50) -> List[Dict[str, Any]]:
    init_usage_db()
    lim = max(1, min(int(limit or 50), 200))
    d = (day or "").strip() or _day_str()
    with _conn() as con:
        rows = con.execute(
            """
            SELECT user_id,
                   COALESCE(SUM(prompt_tokens),0) AS prompt_tokens,
                   COALESCE(SUM(completion_tokens),0) AS completion_tokens,
                   COALESCE(SUM(total_tokens),0) AS total_tokens,
                   COUNT(*) AS calls
            FROM usage_events
            WHERE day = ?
            GROUP BY user_id
            ORDER BY total_tokens DESC
            LIMIT ?
            """,
            (d, lim),
        ).fetchall()
    return [
        {
            "user_id": r["user_id"],
            "prompt_tokens": int(r["prompt_tokens"] or 0),
            "completion_tokens": int(r["completion_tokens"] or 0),
            "total_tokens": int(r["total_tokens"] or 0),
            "calls": int(r["calls"] or 0),
            "day": d,
        }
        for r in rows
    ]


def sum_tokens(*, day: str = "", days: int = 0) -> Dict[str, int]:
    init_usage_db()
    with _conn() as con:
        if day:
            row = con.execute(
                """
                SELECT COALESCE(SUM(total_tokens),0), COUNT(*)
                FROM usage_events WHERE day=?
                """,
                (day,),
            ).fetchone()
        elif days > 0:
            start = (datetime.now(tz=_TZ_CN) - timedelta(days=int(days) - 1)).strftime(
                "%Y-%m-%d"
            )
            row = con.execute(
                """
                SELECT COALESCE(SUM(total_tokens),0), COUNT(*)
                FROM usage_events WHERE day >= ?
                """,
                (start,),
            ).fetchone()
        else:
            row = con.execute(
                "SELECT COALESCE(SUM(total_tokens),0), COUNT(*) FROM usage_events"
            ).fetchone()
    return {
        "total_tokens": int(row[0] or 0) if row else 0,
        "calls": int(row[1] or 0) if row else 0,
    }


def sum_tokens_for_user(user_id: Optional[int]) -> Dict[str, int]:
    """累计某用户全部历史 Token（平台免费额度统计用）。"""
    if user_id is None:
        return {"total_tokens": 0, "calls": 0}
    init_usage_db()
    with _conn() as con:
        row = con.execute(
            """
            SELECT COALESCE(SUM(total_tokens),0), COUNT(*)
            FROM usage_events WHERE user_id=?
            """,
            (int(user_id),),
        ).fetchone()
    return {
        "total_tokens": int(row[0] or 0) if row else 0,
        "calls": int(row[1] or 0) if row else 0,
    }


def active_users(*, days: int = 7) -> int:
    """近 N 日有用量记录的去重用户数（不含 user_id 为空）。"""
    init_usage_db()
    n = max(1, min(int(days or 7), 90))
    start = (datetime.now(tz=_TZ_CN) - timedelta(days=n - 1)).strftime("%Y-%m-%d")
    with _conn() as con:
        row = con.execute(
            """
            SELECT COUNT(DISTINCT user_id)
            FROM usage_events
            WHERE day >= ? AND user_id IS NOT NULL
            """,
            (start,),
        ).fetchone()
    return int(row[0] or 0) if row else 0


def by_source(*, days: int = 7, limit: int = 12) -> List[Dict[str, Any]]:
    """近 N 日按 source 汇总 Token / 调用。"""
    init_usage_db()
    n = max(1, min(int(days or 7), 90))
    lim = max(1, min(int(limit or 12), 50))
    start = (datetime.now(tz=_TZ_CN) - timedelta(days=n - 1)).strftime("%Y-%m-%d")
    with _conn() as con:
        rows = con.execute(
            """
            SELECT COALESCE(NULLIF(TRIM(source), ''), '(未标注)') AS source,
                   COALESCE(SUM(total_tokens),0) AS total_tokens,
                   COUNT(*) AS calls
            FROM usage_events
            WHERE day >= ?
            GROUP BY 1
            ORDER BY total_tokens DESC
            LIMIT ?
            """,
            (start, lim),
        ).fetchall()
    return [
        {
            "source": r["source"],
            "total_tokens": int(r["total_tokens"] or 0),
            "calls": int(r["calls"] or 0),
        }
        for r in rows
    ]


def active_users(*, days: int = 7) -> int:
    """近 N 日有用量记录的去重用户数（不含 user_id 为空）。"""
    init_usage_db()
    n = max(1, min(int(days or 7), 90))
    start = (datetime.now(tz=_TZ_CN) - timedelta(days=n - 1)).strftime("%Y-%m-%d")
    with _conn() as con:
        row = con.execute(
            """
            SELECT COUNT(DISTINCT user_id)
            FROM usage_events
            WHERE day >= ? AND user_id IS NOT NULL
            """,
            (start,),
        ).fetchone()
    return int(row[0] or 0) if row else 0


def by_source(*, days: int = 7, limit: int = 12) -> List[Dict[str, Any]]:
    """近 N 日按 source 汇总 Token / 调用。"""
    init_usage_db()
    n = max(1, min(int(days or 7), 90))
    lim = max(1, min(int(limit or 12), 50))
    start = (datetime.now(tz=_TZ_CN) - timedelta(days=n - 1)).strftime("%Y-%m-%d")
    with _conn() as con:
        rows = con.execute(
            """
            SELECT COALESCE(NULLIF(TRIM(source), ''), '(未标注)') AS source,
                   COALESCE(SUM(total_tokens),0) AS total_tokens,
                   COUNT(*) AS calls
            FROM usage_events
            WHERE day >= ?
            GROUP BY COALESCE(NULLIF(TRIM(source), ''), '(未标注)')
            ORDER BY total_tokens DESC
            LIMIT ?
            """,
            (start, lim),
        ).fetchall()
    return [
        {
            "source": r["source"],
            "total_tokens": int(r["total_tokens"] or 0),
            "calls": int(r["calls"] or 0),
        }
        for r in rows
    ]
