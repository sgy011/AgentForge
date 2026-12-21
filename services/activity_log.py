# -*- coding: utf-8 -*-
"""用户操作日志（workspace/activity.db）。失败静默，不阻塞主流程。"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

logger = logging.getLogger(__name__)

_TZ_CN = timezone(timedelta(hours=8))
_lock = threading.Lock()
_ready = False

# 展示用中文标签
EVENT_LABELS: Dict[str, str] = {
    "auth.login.success": "登录成功",
    "auth.login.fail": "登录失败",
    "auth.logout": "退出登录",
    "auth.register": "注册账号",
    "auth.password.reset": "找回密码重置",
    "chat.send": "发起对话",
    "upload.file": "上传文件",
    "community.post.create": "发布帖子",
    "community.post.delete": "删除帖子",
    "admin.community.moderate": "社区审核",
    "admin.wiki.mutate": "专栏条目变更",
    "admin.login.unlock": "解锁登录",
    "profile.update": "更新资料",
    "agent.eval.shadow": "智能体影子评测",
    "agent.destructive.confirm": "确认破坏性操作",
    "agent.destructive.reject": "拒绝破坏性操作",
    "chat.history_truncated": "对话历史截断",
    "agent.tool_stats": "智能体工具成败统计",
    "agent.context_compress": "上下文压缩触发",
}


def _db_path() -> Path:
    env = (os.environ.get("AGENT_ACTIVITY_DB") or "").strip()
    if env:
        return Path(env)
    try:
        from config import WORKSPACE

        return Path(WORKSPACE) / "activity.db"
    except Exception:
        return Path(__file__).resolve().parent.parent / "workspace" / "activity.db"


def _day_str(ts: Optional[int] = None) -> str:
    t = int(ts if ts is not None else time.time())
    return datetime.fromtimestamp(t, tz=_TZ_CN).strftime("%Y-%m-%d")


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30, check_same_thread=False)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=5000")
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_activity_db() -> None:
    global _ready
    with _lock:
        if _ready:
            return
        with _conn() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS activity_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    day TEXT NOT NULL,
                    user_id INTEGER,
                    event_type TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'ok',
                    resource_type TEXT DEFAULT '',
                    resource_id TEXT DEFAULT '',
                    ip TEXT DEFAULT '',
                    request_id TEXT DEFAULT '',
                    path TEXT DEFAULT '',
                    meta TEXT DEFAULT ''
                )
                """
            )
            con.execute(
                "CREATE INDEX IF NOT EXISTS idx_act_day ON activity_events(day)"
            )
            con.execute(
                "CREATE INDEX IF NOT EXISTS idx_act_user_ts ON activity_events(user_id, ts DESC)"
            )
            con.execute(
                "CREATE INDEX IF NOT EXISTS idx_act_type_ts ON activity_events(event_type, ts DESC)"
            )
        _ready = True


def _meta_json(meta: Any) -> str:
    if meta is None:
        return ""
    if isinstance(meta, str):
        s = meta.strip()
        return s[:2000]
    try:
        s = json.dumps(meta, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        s = str(meta)
    return s[:2000]


def mask_email(email: str) -> str:
    e = (email or "").strip().lower()
    if not e or "@" not in e:
        return e[:3] + "***" if e else ""
    local, _, domain = e.partition("@")
    if len(local) <= 2:
        show = local[:1] + "*"
    else:
        show = local[:2] + "***"
    return f"{show}@{domain}"


def record(
    *,
    user_id: Optional[int] = None,
    event_type: str,
    status: str = "ok",
    resource_type: str = "",
    resource_id: str = "",
    ip: str = "",
    request_id: str = "",
    path: str = "",
    meta: Any = None,
    ts: Optional[int] = None,
) -> None:
    et = (event_type or "").strip()
    if not et:
        return
    try:
        init_activity_db()
        now = int(ts if ts is not None else time.time())
        uid = int(user_id) if user_id is not None else None
        with _conn() as con:
            con.execute(
                """
                INSERT INTO activity_events(
                    ts, day, user_id, event_type, status,
                    resource_type, resource_id, ip, request_id, path, meta
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    now,
                    _day_str(now),
                    uid,
                    et[:64],
                    (status or "ok")[:16],
                    (resource_type or "")[:64],
                    str(resource_id or "")[:128],
                    (ip or "")[:64],
                    (request_id or "")[:64],
                    (path or "")[:200],
                    _meta_json(meta),
                ),
            )
    except Exception as e:
        logger.warning("activity_log.record failed: %s", e)


def record_from_request(
    request: Any,
    event_type: str,
    *,
    status: str = "ok",
    user_id: Optional[int] = None,
    resource_type: str = "",
    resource_id: str = "",
    meta: Any = None,
) -> None:
    uid = user_id
    ip = ""
    rid = ""
    path = ""
    try:
        if uid is None and request is not None:
            sess = getattr(request, "session", None)
            if sess is not None:
                raw = sess.get("user_id")
                if raw is not None:
                    uid = int(raw)
    except Exception:
        uid = user_id
    try:
        from config import RATE_LIMIT_TRUST_PROXY
        from core.security import client_ip

        if request is not None:
            ip = client_ip(request.scope, RATE_LIMIT_TRUST_PROXY) or ""
            path = str(getattr(request, "url", None) and request.url.path or "")
            st = request.scope.get("state") if hasattr(request, "scope") else None
            if isinstance(st, dict):
                rid = str(st.get("request_id") or "")
            elif st is not None:
                rid = str(getattr(st, "request_id", "") or "")
    except Exception:
        pass
    record(
        user_id=uid,
        event_type=event_type,
        status=status,
        resource_type=resource_type,
        resource_id=resource_id,
        ip=ip,
        request_id=rid,
        path=path,
        meta=meta,
    )


def list_events(
    *,
    day_from: str = "",
    day_to: str = "",
    event_type: str = "",
    user_id: Optional[int] = None,
    limit: int = 50,
    offset: int = 0,
) -> Tuple[List[Dict[str, Any]], int]:
    init_activity_db()
    lim = max(1, min(int(limit or 50), 200))
    off = max(0, int(offset or 0))
    where: List[str] = []
    args: List[Any] = []
    df = (day_from or "").strip()
    dt = (day_to or "").strip()
    et = (event_type or "").strip()
    if df:
        where.append("day >= ?")
        args.append(df)
    if dt:
        where.append("day <= ?")
        args.append(dt)
    if et:
        where.append("event_type = ?")
        args.append(et)
    if user_id is not None:
        where.append("user_id = ?")
        args.append(int(user_id))
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    with _conn() as con:
        total = con.execute(
            f"SELECT COUNT(*) FROM activity_events{clause}", args
        ).fetchone()[0]
        rows = con.execute(
            f"""
            SELECT id, ts, day, user_id, event_type, status,
                   resource_type, resource_id, ip, request_id, path, meta
            FROM activity_events{clause}
            ORDER BY ts DESC, id DESC
            LIMIT ? OFFSET ?
            """,
            args + [lim, off],
        ).fetchall()
    items: List[Dict[str, Any]] = []
    for r in rows:
        etype = r[4] or ""
        items.append(
            {
                "id": r[0],
                "ts": r[1],
                "day": r[2],
                "user_id": r[3],
                "event_type": etype,
                "event_label": EVENT_LABELS.get(etype, etype),
                "status": r[5],
                "resource_type": r[6] or "",
                "resource_id": r[7] or "",
                "ip": r[8] or "",
                "request_id": r[9] or "",
                "path": r[10] or "",
                "meta": r[11] or "",
            }
        )
    return items, int(total or 0)


def event_type_options() -> List[Dict[str, str]]:
    return [{"value": k, "label": v} for k, v in EVENT_LABELS.items()]


def _parse_meta(meta_raw: Any) -> Dict[str, Any]:
    if not meta_raw:
        return {}
    if isinstance(meta_raw, dict):
        return meta_raw
    if isinstance(meta_raw, str) and meta_raw.strip().startswith("{"):
        try:
            obj = json.loads(meta_raw)
            return obj if isinstance(obj, dict) else {}
        except Exception:
            return {}
    return {}


def _bump_task(
    counts: Dict[str, Dict[str, Any]], tid: str, label: str, n: int = 1
) -> None:
    if n <= 0:
        return
    row = counts.get(tid)
    if not row:
        row = {"id": tid, "name": label, "calls": 0}
        counts[tid] = row
    row["calls"] = int(row["calls"]) + int(n)


def _mine_chat_history_tasks(*, since_ts: int, counts: Dict[str, Dict[str, Any]]) -> int:
    """从用户落盘对话中归类任务（补齐早期未写 task 字段的记录）。"""
    try:
        from config import WORKSPACE
        from services.agent_task_taxonomy import classify_agent_task
    except Exception:
        return 0
    root = Path(WORKSPACE) / "users"
    if not root.is_dir():
        return 0
    added = 0
    try:
        user_dirs = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        return 0
    for udir in user_dirs[:800]:
        hist = udir / "chat_history.json"
        if not hist.is_file():
            continue
        try:
            if hist.stat().st_mtime < since_ts - 86400:
                # 整文件很久未更新则跳过，控扫描量
                continue
            data = json.loads(hist.read_text(encoding="utf-8", errors="ignore") or "{}")
        except Exception:
            continue
        windows = data.get("windows") if isinstance(data, dict) else None
        if not isinstance(windows, list):
            continue
        for w in windows:
            if not isinstance(w, dict):
                continue
            updated = int(w.get("updatedAt") or 0)
            if updated and updated < since_ts:
                continue
            mode = str(w.get("mode") or "")
            project_id = str(w.get("projectId") or "")
            for m in (w.get("messages") or []):
                if not isinstance(m, dict):
                    continue
                if str(m.get("role") or "") != "user":
                    continue
                text = str(m.get("text") or "").strip()
                if not text:
                    continue
                hint = "创作空间" if project_id else ""
                tid, label = classify_agent_task(text, mode=mode, hint=hint)
                _bump_task(counts, tid, label, 1)
                added += 1
    return added


def agent_task_type_stats(*, days: int = 7, limit: int = 20) -> Dict[str, Any]:
    """近 N 日智能体执行任务 TopN：相近任务合并为一种。"""
    from services.agent_task_taxonomy import classify_agent_task, label_of

    init_activity_db()
    n = max(1, min(int(days or 7), 90))
    lim = max(1, min(int(limit or 20), 20))
    start = (datetime.now(tz=_TZ_CN) - timedelta(days=n - 1)).strftime("%Y-%m-%d")
    since_ts = int(
        datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=_TZ_CN).timestamp()
    )
    counts: Dict[str, Dict[str, Any]] = {}
    total = 0
    source_note = "chat_history"

    with _conn() as con:
        rows = con.execute(
            """
            SELECT meta FROM activity_events
            WHERE day >= ? AND event_type = 'chat.send'
            """,
            (start,),
        ).fetchall()

    enriched_rows: List[Tuple[str, str, str]] = []  # task_id, text, mode
    plain_modes: List[str] = []
    for (meta_raw,) in rows:
        meta = _parse_meta(meta_raw)
        task_id = str(meta.get("task") or meta.get("task_type") or "").strip()
        text = str(meta.get("text") or meta.get("preview") or "")[:240]
        mode = str(meta.get("mode") or "")
        if task_id or text:
            enriched_rows.append((task_id, text, mode))
        else:
            plain_modes.append(mode)

    # 有 task/preview 的新日志足够时，以其为准；否则扫对话落盘归类
    if len(enriched_rows) >= 5:
        source_note = "activity_meta"
        for task_id, text, mode in enriched_rows:
            if task_id:
                tid, label = task_id, label_of(task_id)
            else:
                tid, label = classify_agent_task(text, mode=mode)
            _bump_task(counts, tid, label, 1)
            total += 1
    else:
        hist_added = _mine_chat_history_tasks(since_ts=since_ts, counts=counts)
        total += hist_added
        if hist_added <= 0:
            source_note = "activity_mode"
            for mode in plain_modes:
                tid, label = classify_agent_task("", mode=mode)
                _bump_task(counts, tid, label, 1)
                total += 1
            for task_id, text, mode in enriched_rows:
                if task_id:
                    tid, label = task_id, label_of(task_id)
                else:
                    tid, label = classify_agent_task(text, mode=mode)
                _bump_task(counts, tid, label, 1)
                total += 1
        else:
            source_note = "chat_history"

    # 用量来源补充：面试 / 视觉 / 专栏等（对话里不一定有）
    try:
        from services import usage_meter

        for s in usage_meter.by_source(days=n, limit=30):
            src = str(s.get("source") or "").strip().lower()
            calls = int(s.get("calls") or 0)
            if calls <= 0:
                continue
            if src in ("agent",) or src.startswith("cosight"):
                continue
            tid, label = classify_agent_task("", source=src)
            if tid in ("qa_chat", "multi_agent", "other_make"):
                continue
            _bump_task(counts, tid, label, calls)
            total += calls
    except Exception:
        pass

    items = sorted(counts.values(), key=lambda x: (-int(x["calls"]), str(x["name"])))[:lim]
    shown = sum(int(x["calls"] or 0) for x in items)
    for it in items:
        c = int(it["calls"] or 0)
        it["pct"] = round(100.0 * c / total, 1) if total > 0 else 0.0
    return {
        "ok": True,
        "days": n,
        "total": total,
        "shown": shown,
        "limit": lim,
        "source": source_note,
        "items": items,
    }
