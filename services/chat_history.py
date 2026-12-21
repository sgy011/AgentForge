# -*- coding: utf-8 -*-
"""按登录用户把对话窗口落到磁盘，避免只靠浏览器 localStorage 丢失。"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List

from config import WORKSPACE

_MAX_WINDOWS = 40
_MAX_MSG = 80
_MAX_TEXT = 20000


def _path(user_id: int) -> Path:
    p = WORKSPACE / "users" / str(int(user_id)) / "chat_history.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _slim_message(m: Any) -> Dict[str, Any] | None:
    if not isinstance(m, dict):
        return None
    role = str(m.get("role") or "sys")[:16]
    text = str(m.get("text") or "")[:_MAX_TEXT]
    html = m.get("html")
    if isinstance(html, str) and len(html) > 60000:
        html = None
    out: Dict[str, Any] = {"role": role, "text": text}
    if html:
        out["html"] = html
    for k in ("kb", "tools", "planHtml"):
        v = m.get(k)
        if isinstance(v, str) and v.strip():
            out[k] = v[:8000]
    return out


def _slim_window(w: Any) -> Dict[str, Any] | None:
    if not isinstance(w, dict):
        return None
    wid = str(w.get("id") or "").strip()[:64]
    if not wid:
        return None
    msgs = []
    for m in (w.get("messages") or [])[-_MAX_MSG:]:
        sm = _slim_message(m)
        if sm:
            msgs.append(sm)
    return {
        "id": wid,
        "title": str(w.get("title") or "新对话")[:80],
        "mode": str(w.get("mode") or "single")[:20],
        "sessionId": str(w.get("sessionId") or "")[:80],
        "projectId": str(w.get("projectId") or "")[:40],
        "projectName": str(w.get("projectName") or "")[:80],
        "updatedAt": int(w.get("updatedAt") or 0),
        "messages": msgs,
    }


def _richness(window: Dict[str, Any]) -> int:
    total = 0
    for msg in window.get("messages") or []:
        if isinstance(msg, dict):
            total += len(str(msg.get("text") or "").strip())
    if window.get("projectId"):
        total += 20
    title = str(window.get("title") or "")
    if title and title != "新对话":
        total += 8
    return total


def load_history(user_id: int) -> Dict[str, Any]:
    p = _path(user_id)
    if not p.is_file():
        return {"windows": [], "active_id": ""}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {"windows": [], "active_id": ""}
    windows = data.get("windows") if isinstance(data, dict) else []
    if not isinstance(windows, list):
        windows = []
    return {
        "windows": windows[:_MAX_WINDOWS],
        "active_id": str((data or {}).get("active_id") or "")[:64],
    }


def save_history(user_id: int, windows: List[Any], active_id: str = "") -> Dict[str, Any]:
    existing = load_history(user_id).get("windows") or []
    old_by_id: Dict[str, Dict[str, Any]] = {}
    for item in existing:
        if isinstance(item, dict) and item.get("id"):
            old_by_id[str(item["id"])] = item

    slim: List[Dict[str, Any]] = []
    seen = set()
    for w in windows or []:
        sw = _slim_window(w)
        if not sw or sw["id"] in seen:
            continue
        old = old_by_id.get(sw["id"])
        if old:
            old_n = _richness(old)
            new_n = _richness(sw)
            newer = int(sw.get("updatedAt") or 0) > int(old.get("updatedAt") or 0)
            # 更短且不是一次真实的新编辑（内容掉到原来的两成以下）时，保留磁盘副本
            if old_n > new_n + 80 and (not newer or new_n * 5 < old_n):
                sw = old
        slim.append(sw)
        seen.add(sw["id"])
        if len(slim) >= _MAX_WINDOWS:
            break

    new_score = sum(_richness(w) for w in slim)
    old_score = sum(_richness(w) for w in old_by_id.values())
    # 空列表或几乎被清空的列表不能覆盖已有对话
    if old_score > 0 and (new_score == 0 or new_score * 3 < old_score):
        for oid, ow in old_by_id.items():
            if oid not in seen and _richness(ow) > 0:
                slim.append(ow)
        slim = slim[:_MAX_WINDOWS]

    slim.sort(key=lambda x: x.get("updatedAt") or 0, reverse=True)
    payload = {"windows": slim[:_MAX_WINDOWS], "active_id": str(active_id or "")[:64]}
    path = _path(user_id)
    raw = json.dumps(payload, ensure_ascii=False)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(raw)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except Exception:
            pass
        raise
    return payload
