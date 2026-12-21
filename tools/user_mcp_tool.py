# -*- coding: utf-8 -*-
"""把用户在设置里启用的 MCP 暴露给智能体。"""
from __future__ import annotations

import json
from typing import Any, Optional


def user_mcp_call(
    server_id: str = "",
    tool_name: str = "",
    arguments: Optional[Any] = None,
) -> dict:
    from config import current_request_user_id
    from services.user_mcp import call_server_tool, find_server
    from services.user_studio import load_studio

    uid = current_request_user_id()
    studio = load_studio(uid)
    server = find_server(studio, server_id)
    if not server:
        names = [
            f"{m.get('name')} (id={m.get('id')})"
            for m in (studio.get("mcp") or [])
            if m.get("enabled")
        ]
        return {
            "ok": False,
            "error": "没有匹配的已启用 MCP。请在设置里添加，或指定 server_id。",
            "servers": names,
        }
    name = (tool_name or "").strip() or "__list__"
    args = arguments
    if isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except Exception:
            args = {"input": args}
    if args is None:
        args = {}
    if not isinstance(args, dict):
        args = {"input": args}
    try:
        result = call_server_tool(server, name, args)
        text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
        if len(text) > 12000:
            text = text[:12000] + "\n…(已截断)"
        return {"ok": True, "server": server.get("name"), "tool": name, "result": text}
    except Exception as e:
        return {"ok": False, "error": str(e), "server": server.get("name"), "tool": name}
