# -*- coding: utf-8 -*-
"""破坏性操作确认闸门：删除 / 覆盖写先登记，用户确认后再执行。

设计：
- 工具首次调用（无 confirm_id）→ 登记 pending，返回 need_confirm（不改磁盘）
- 前端弹窗 / API ``POST /api/studio/confirm`` → accept 则真正执行
- 模型再次调用时须带同一 confirm_id 且 confirmed=true（防跳过）
- ``AGENT_DESTRUCTIVE_CONFIRM=0`` 可关闸（仅本地调试）
"""
from __future__ import annotations

import logging
import os
import secrets
import threading
import time
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_PENDING: Dict[str, Dict[str, Any]] = {}
_TTL_SEC = 300


def confirm_enabled() -> bool:
    v = (os.environ.get("AGENT_DESTRUCTIVE_CONFIRM") or "1").strip().lower()
    return v not in ("0", "false", "no", "off")


def _purge_locked(now: Optional[float] = None) -> None:
    t = now if now is not None else time.time()
    dead = [k for k, v in _PENDING.items() if float(v.get("expires") or 0) < t]
    for k in dead:
        _PENDING.pop(k, None)


def create_pending(
    *,
    user_id: int,
    op: str,
    path: str = "",
    paths: Optional[list] = None,
    project_id: str = "",
    area: str = "",
    content: Optional[str] = None,
    mode: str = "",
    summary: str = "",
) -> str:
    cid = secrets.token_urlsafe(18)
    now = time.time()
    path_list = [str(x).strip() for x in (paths or []) if str(x).strip()]
    with _lock:
        _purge_locked(now)
        _PENDING[cid] = {
            "confirm_id": cid,
            "user_id": int(user_id),
            "op": str(op or "").strip(),
            "path": str(path or "").strip(),
            "paths": path_list[:200],
            "project_id": str(project_id or "").strip(),
            "area": str(area or "").strip(),
            "content": content,
            "mode": str(mode or "").strip(),
            "summary": (summary or "")[:500],
            "created": now,
            "expires": now + _TTL_SEC,
        }
    return cid


def peek_pending(confirm_id: str, user_id: int) -> Optional[Dict[str, Any]]:
    cid = (confirm_id or "").strip()
    if not cid:
        return None
    with _lock:
        _purge_locked()
        item = _PENDING.get(cid)
        if not item:
            return None
        if int(item.get("user_id") or 0) != int(user_id):
            return None
        return dict(item)


def pop_pending(confirm_id: str, user_id: int) -> Optional[Dict[str, Any]]:
    cid = (confirm_id or "").strip()
    if not cid:
        return None
    with _lock:
        _purge_locked()
        item = _PENDING.get(cid)
        if not item:
            return None
        if int(item.get("user_id") or 0) != int(user_id):
            return None
        return _PENDING.pop(cid)


def reject_pending(confirm_id: str, user_id: int) -> bool:
    return pop_pending(confirm_id, user_id) is not None


def pending_event(item: Dict[str, Any]) -> Dict[str, Any]:
    """SSE / 前端弹窗载荷。"""
    op = str(item.get("op") or "")
    path = str(item.get("path") or "")
    paths = [str(x) for x in (item.get("paths") or []) if str(x).strip()]
    if op == "delete":
        msg = f"确认删除「{path}」？文件将移入回收站（约 7 天后清理）。"
    elif op == "delete_batch":
        shown = paths[:12]
        more = len(paths) - len(shown)
        body = "\n".join(f"· {p}" for p in shown)
        if more > 0:
            body += f"\n… 另有 {more} 个文件"
        msg = f"确认删除以下 {len(paths)} 个文件？将移入回收站（约 7 天后清理）。\n{body}"
    elif op == "overwrite":
        msg = f"确认覆盖写入「{path}」？原内容将被替换。"
    elif op == "delete_upload":
        msg = f"确认删除「{path}」？此操作不可自动恢复。"
    else:
        msg = item.get("summary") or f"确认执行 {op}：{path}？"
    return {
        "type": "confirm",
        "confirm_id": item.get("confirm_id"),
        "op": op,
        "path": path,
        "paths": paths[:50],
        "project_id": item.get("project_id") or "",
        "message": msg,
        "expires_in": max(0, int(float(item.get("expires") or 0) - time.time())),
    }


def execute_pending(confirm_id: str, user_id: int) -> Dict[str, Any]:
    """用户确认后执行；副作用发生在此。"""
    item = pop_pending(confirm_id, user_id)
    if not item:
        return {"ok": False, "error": "确认已失效或不存在，请重试操作"}
    op = str(item.get("op") or "")
    path = str(item.get("path") or "")
    pid = str(item.get("project_id") or "")
    try:
        if op == "delete" and pid:
            from services.user_project import delete_project_file

            ok = delete_project_file(int(user_id), pid, path)
            if not ok:
                return {"ok": False, "error": f"删除失败或文件不存在：{path}"}
            return {
                "ok": True,
                "op": op,
                "path": path,
                "message": f"已移入回收站：{path}",
            }
        if op == "delete_batch" and pid:
            from services.user_project import delete_project_file

            paths = [str(x) for x in (item.get("paths") or []) if str(x).strip()]
            if path and path not in paths:
                paths.insert(0, path)
            ok_paths: list = []
            fail_paths: list = []
            for rel in paths[:200]:
                if delete_project_file(int(user_id), pid, rel):
                    ok_paths.append(rel)
                else:
                    fail_paths.append(rel)
            return {
                "ok": bool(ok_paths) and not fail_paths,
                "op": op,
                "paths": ok_paths,
                "failed": fail_paths,
                "message": (
                    f"已移入回收站 {len(ok_paths)} 个"
                    + (f"，失败 {len(fail_paths)} 个" if fail_paths else "")
                ),
            }
        if op == "overwrite" and pid:
            from services.user_project import write_project_file

            body = item.get("content")
            if body is None:
                body = ""
            ok = write_project_file(int(user_id), pid, path, str(body))
            if not ok:
                return {"ok": False, "error": f"写入失败：{path}"}
            return {
                "ok": True,
                "op": op,
                "path": path,
                "bytes": len(str(body).encode("utf-8")),
                "message": f"已覆盖写入：{path}",
            }
        if op == "delete_upload":
            from config import user_download_dir, user_upload_dir
            from pathlib import Path

            area = str(item.get("area") or "")
            name = Path(path).name
            if area not in ("uploads", "downloads") or not name:
                return {"ok": False, "error": "参数无效"}
            folder = (
                user_upload_dir(int(user_id))
                if area == "uploads"
                else user_download_dir(int(user_id))
            )
            target = (folder / name).resolve()
            if folder.resolve() not in target.parents or not target.is_file():
                return {"ok": False, "error": "文件不存在"}
            target.unlink()
            return {"ok": True, "op": op, "path": name, "message": f"已删除：{name}"}
        return {"ok": False, "error": f"未知操作：{op}"}
    except Exception as e:  # noqa: BLE001
        logger.warning("execute_pending failed: %s", e)
        return {"ok": False, "error": str(e)[:200]}


def truthy_confirmed(raw: Any) -> bool:
    if raw is True:
        return True
    if raw is False or raw is None:
        return False
    s = str(raw).strip().lower()
    return s in ("1", "true", "yes", "on", "y", "确认", "确定")


def extract_confirm_payload(raw: Any) -> Optional[Dict[str, Any]]:
    """从工具返回值抽出 confirm SSE 载荷；无 need_confirm 则 None。"""
    data: Any = raw
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            import json

            data = json.loads(raw)
        except Exception:
            return None
    if not isinstance(data, dict) or not data.get("need_confirm"):
        return None
    cid = str(data.get("confirm_id") or "").strip()
    if not cid:
        return None
    paths = data.get("paths") if isinstance(data.get("paths"), list) else []
    item = {
        "confirm_id": cid,
        "op": str(data.get("op") or ""),
        "path": str(data.get("path") or ""),
        "paths": paths,
        "project_id": str(data.get("project_id") or ""),
        "summary": str(data.get("message") or data.get("summary") or ""),
        "expires": time.time() + _TTL_SEC,
    }
    return pending_event(item)
