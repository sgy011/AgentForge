# -*- coding: utf-8 -*-
"""分析报告本地历史（项目/简历/面试），与原站 /api/ai-analysis/*/history 对齐。"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import WORKSPACE

_DIR = WORKSPACE / "profile"
_FILE = _DIR / "analysis_reports.json"
MAX_ITEMS = 80


def _ensure() -> None:
    _DIR.mkdir(parents=True, exist_ok=True)
    if not _FILE.is_file():
        _FILE.write_text("[]", encoding="utf-8")


def _load() -> List[Dict[str, Any]]:
    _ensure()
    try:
        data = json.loads(_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save(items: List[Dict[str, Any]]) -> None:
    _ensure()
    _FILE.write_text(json.dumps(items[:MAX_ITEMS], ensure_ascii=False, indent=2), encoding="utf-8")


def insert_report(
    *,
    user_id: Optional[int],
    kind: str,
    title: str,
    input_excerpt: str = "",
    report_md: str = "",
    scores: Optional[Dict[str, Any]] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> str:
    rid = uuid.uuid4().hex[:12]
    item = {
        "id": rid,
        "user_id": int(user_id) if user_id else None,
        "kind": (kind or "project").strip(),
        "title": (title or kind).strip()[:120] or kind,
        "input_excerpt": (input_excerpt or "")[:500],
        "report_md": report_md or "",
        "scores": scores or None,
        "meta": meta or {},
        "created_at": int(time.time()),
    }
    items = _load()
    items.insert(0, item)
    _save(items)
    return rid


def list_reports(
    *,
    user_id: Optional[int] = None,
    kind: Optional[str] = None,
    limit: int = 30,
) -> List[Dict[str, Any]]:
    limit = max(1, min(int(limit or 30), 50))
    out: List[Dict[str, Any]] = []
    for it in _load():
        if user_id is not None:
            try:
                if it.get("user_id") is None or int(it["user_id"]) != int(user_id):
                    continue
            except (TypeError, ValueError):
                continue
        if kind and it.get("kind") != kind:
            continue
        out.append(it)
        if len(out) >= limit:
            break
    return out


def get_report(report_id: str, *, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    rid = str(report_id or "").strip()
    for it in _load():
        if str(it.get("id")) != rid:
            continue
        if user_id is not None:
            try:
                if it.get("user_id") is None or int(it["user_id"]) != int(user_id):
                    return None
            except (TypeError, ValueError):
                return None
        return it
    return None


def delete_report(report_id: str, *, user_id: Optional[int] = None) -> bool:
    rid = str(report_id or "").strip()
    if not rid:
        return False
    items = _load()
    kept: List[Dict[str, Any]] = []
    removed = False
    for it in items:
        if str(it.get("id")) != rid:
            kept.append(it)
            continue
        if user_id is not None:
            try:
                if it.get("user_id") is None or int(it["user_id"]) != int(user_id):
                    kept.append(it)
                    continue
            except (TypeError, ValueError):
                kept.append(it)
                continue
        removed = True
    if removed:
        _save(kept)
    return removed
