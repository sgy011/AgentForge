# -*- coding: utf-8 -*-
"""按 mode 分流：单智能体 YunZhanAgent / Co-Sight 多智能体。"""
from __future__ import annotations

from typing import Any, Dict, Generator, List, Optional

from core.agent import YunZhanAgent


def normalize_agent_mode(mode: Optional[str]) -> str:
    m = (mode or "").strip().lower()
    if m in ("cosight", "multi", "multi_agent"):
        return "cosight"
    # "", auto, single → 单智能体（保持现有行为）
    return "single"


def route_chat_stream(
    agent: YunZhanAgent,
    user_text: str,
    history: Optional[List[Dict[str, Any]]] = None,
    *,
    mode: Optional[str] = None,
    user_id: Optional[int] = None,
    enable_deep_search: Optional[bool] = None,
    project_id: Optional[str] = None,
    history_digest: str = "",
    history_truncated: Optional[bool] = None,
    history_total: Optional[int] = None,
) -> Generator[Dict[str, Any], None, None]:
    resolved = normalize_agent_mode(mode)
    if project_id:
        try:
            from config import bind_request_project
            bind_request_project(project_id)
        except Exception:
            pass
    if resolved == "cosight":
        from services.cosight_bridge import is_cosight_available, run_cosight_stream

        ok, reason = is_cosight_available()
        if not ok:
            yield {
                "type": "error",
                "error": f"Co-Sight 不可用：{reason}",
                "mode": "cosight",
                "cosight_available": False,
            }
            return
        yield from run_cosight_stream(
            user_text,
            user_id=user_id,
            history=history,
            enable_deep_search=enable_deep_search,
            project_id=project_id,
            history_digest=history_digest or "",
            history_truncated=history_truncated,
            history_total=history_total,
        )
        return

    # 单智能体：深度搜索已下线，强制关闭（Co-Sight 分支才保留该能力）
    # 历史截断可观测：与 Cosight 同口径
    if history_truncated or (history_digest or "").strip():
        from services.cosight_bridge import _history_window_note

        note = _history_window_note(
            history,
            truncated=history_truncated,
            digest=history_digest or "",
            history_total=history_total,
        )
        if note:
            yield {
                "type": "history_truncated",
                "mode": "single",
                "limit": 40,
                "history_len": len(history or []),
                "history_total": int(history_total)
                if history_total is not None
                else len(history or []),
                "has_digest": bool((history_digest or "").strip()),
                "note": note[:400],
            }
    for ev in agent.chat_stream(
        user_text,
        history,
        mode=mode,
        enable_deep_search=False,
    ):
        if isinstance(ev, dict) and ev.get("type") == "final" and not ev.get("mode"):
            ev = {**ev, "mode": "single"}
        yield ev


def route_chat(
    agent: YunZhanAgent,
    user_text: str,
    history: Optional[List[Dict[str, Any]]] = None,
    *,
    mode: Optional[str] = None,
    user_id: Optional[int] = None,
    enable_deep_search: Optional[bool] = None,
) -> Dict[str, Any]:
    final: Dict[str, Any] = {}
    for ev in route_chat_stream(
        agent,
        user_text,
        history,
        mode=mode,
        user_id=user_id,
        enable_deep_search=enable_deep_search,
    ):
        if ev.get("type") == "final":
            final = {
                "ok": True,
                "reply": ev.get("reply"),
                "history": ev.get("history"),
                "tool_trace": ev.get("tool_trace") or [],
                "agent": ev.get("agent"),
                "sources": ev.get("sources") or [],
                "mode": ev.get("mode") or normalize_agent_mode(mode),
            }
        if ev.get("type") == "error":
            raise RuntimeError(ev.get("error") or "对话失败")
    if not final:
        raise RuntimeError("对话未产生结果")
    return final
