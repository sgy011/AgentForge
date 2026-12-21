# -*- coding: utf-8 -*-
"""本轮「工具已产出成品」的登记表。

背景
----
有些工具（如简历优化 ``analyze_project_or_resume``、知识整理 ``organize_knowledge``）
**自己**把最终 .docx 写进了用户 downloads，工作目录里没有 .md 过程稿。
而 Co-Sight 的收尾阶段（``_ensure_final_documents``）默认做法是：
找最新 Markdown → 转 Word → 复制到 downloads。

对简历这类**有原版式**的任务，Markdown 转出来的 Word 会丢掉原模板的
表格 / 边框 / 字体 / 照片。所以工具产出成品时在这里登记一条，
收尾阶段据此优先采用工具产出的那份，而不是 Markdown 转的。

说明
----
纯进程内登记（uvicorn 单请求内的工具调用与收尾在同一进程），不做跨进程持久化；
因此只用于「同一轮请求内」的优先级判断，不作为长期状态。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

_LOCK = threading.Lock()
_ITEMS: List[Dict[str, Any]] = []
_MAX_ITEMS = 200


def register(
    path: Any,
    *,
    kind: str,
    format_preserved: bool = False,
    user_id: Optional[int] = None,
    source: str = "",
) -> None:
    """登记一条本轮成品。``kind`` 例：resume / knowledge。

    **同 (kind, user_id) 只保留最新一条**：Actor 有时会在多个步骤里重复调用同一
    工具（改一次不满意再改一次），每次 ``ensure_unique()`` 都会生成 `_优化_2/3/4`
    这样的新文件。若全部登记，收尾阶段就会把多份成品都当成交付物，用户看到
    一排重复的下载链接。这里只认最新那份 —— 它就是最终版本。
    """
    try:
        p = Path(path).resolve()
    except Exception:
        return
    if not p.is_file():
        return
    if user_id is None:
        try:
            from config import current_request_user_id

            user_id = current_request_user_id()
        except Exception:
            user_id = None
    key = (kind or "").strip().lower()
    item = {
        "ts": time.time(),
        "path": str(p),
        "name": p.name,
        "kind": key,
        "format_preserved": bool(format_preserved),
        "user_id": user_id,
        "source": source,
    }
    with _LOCK:
        # 同 kind + 同用户：后登记的直接顶替旧的（只留最新一条）
        _ITEMS[:] = [
            it
            for it in _ITEMS
            if not (it["kind"] == key and it["user_id"] == user_id)
        ]
        _ITEMS.append(item)
        if len(_ITEMS) > _MAX_ITEMS:
            del _ITEMS[: len(_ITEMS) - _MAX_ITEMS]


def find(
    *,
    kind: str = "",
    user_id: Optional[int] = None,
    since_ts: float = 0.0,
    require_format_preserved: bool = False,
) -> List[Dict[str, Any]]:
    """取本轮登记的成品（新的在前）。文件已被删除的条目自动跳过。"""
    want_kind = (kind or "").strip().lower()
    with _LOCK:
        items = list(_ITEMS)
    out: List[Dict[str, Any]] = []
    for it in reversed(items):
        if want_kind and it["kind"] != want_kind:
            continue
        if require_format_preserved and not it["format_preserved"]:
            continue
        if user_id is not None and it["user_id"] is not None and it["user_id"] != user_id:
            continue
        if since_ts and it["ts"] + 1e-6 < since_ts:
            continue
        if not Path(it["path"]).is_file():
            continue
        out.append(it)
    return out


def clear() -> None:
    """仅供测试使用。"""
    with _LOCK:
        _ITEMS.clear()


__all__ = ["register", "find", "clear"]
