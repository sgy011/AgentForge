# -*- coding: utf-8 -*-
"""调用用户配置的 MCP（仅 HTTP/HTTPS JSON-RPC；stdio 已禁用）。"""
from __future__ import annotations

import ipaddress
import json
import socket
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse


_BLOCKED_HOSTS = frozenset(
    {
        "localhost",
        "metadata.google.internal",
        "metadata",
        "kubernetes.default",
        "kubernetes.default.svc",
    }
)


def _is_private_ip(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return bool(
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def _looks_like_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return False


def validate_mcp_http_url(url: str) -> str:
    """仅允许公网 http(s)；拒绝内网/元数据地址。"""
    raw = (url or "").strip()
    if not raw:
        raise ValueError("未配置 HTTP 地址")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("MCP 仅支持 http/https 地址")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError("MCP 地址缺少主机名")
    if host in _BLOCKED_HOSTS or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("不允许访问本地或内网主机")
    if _looks_like_ip(host):
        if _is_private_ip(host.strip("[]")):
            raise ValueError("不允许访问内网地址")
        return raw
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise ValueError(f"无法解析主机名: {host}") from e
    for info in infos:
        ip = info[4][0]
        if _is_private_ip(ip):
            raise ValueError("主机名解析到内网地址，已拒绝")
    return raw


def _http_rpc(url: str, method: str, params: Optional[dict] = None, timeout: float = 20.0) -> Any:
    safe_url = validate_mcp_http_url(url)
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        ensure_ascii=False,
    ).encode("utf-8")
    req = urllib.request.Request(
        safe_url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"MCP HTTP {e.code}: {e.reason}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"MCP 连接失败: {e.reason}") from e
    # 兼容 SSE：取最后一条 data JSON
    if raw.lstrip().startswith("event:") or "\ndata:" in raw:
        chunks = []
        for line in raw.splitlines():
            if line.startswith("data:"):
                chunks.append(line[5:].strip())
        raw = chunks[-1] if chunks else raw
    data = json.loads(raw)
    if isinstance(data, dict) and data.get("error"):
        err = data["error"]
        raise RuntimeError(err.get("message") if isinstance(err, dict) else str(err))
    return data.get("result") if isinstance(data, dict) else data


def _rpc(server: Dict[str, Any], method: str, params: Optional[dict] = None) -> Any:
    transport = (server.get("transport") or "http").lower()
    if transport == "stdio":
        raise RuntimeError("stdio MCP 已禁用（安全策略），请改用 HTTP/HTTPS 端点")
    if transport != "http":
        raise RuntimeError("仅支持 HTTP/HTTPS MCP")
    url = (server.get("url") or "").strip()
    if not url:
        raise RuntimeError("未配置 HTTP 地址")
    return _http_rpc(url, method, params)


def list_server_tools(server: Dict[str, Any]) -> List[Dict[str, Any]]:
    result = _rpc(server, "tools/list", {})
    tools = []
    if isinstance(result, dict):
        tools = result.get("tools") or []
    return tools if isinstance(tools, list) else []


def call_server_tool(server: Dict[str, Any], tool_name: str, arguments: Optional[dict] = None) -> Any:
    if tool_name == "__list__":
        return {"tools": list_server_tools(server)}
    return _rpc(
        server,
        "tools/call",
        {"name": tool_name, "arguments": arguments or {}},
    )


def find_server(studio: Dict[str, Any], server_id: str) -> Optional[Dict[str, Any]]:
    sid = (server_id or "").strip()
    for item in studio.get("mcp") or []:
        if not item.get("enabled"):
            continue
        if item.get("id") == sid or item.get("name") == sid:
            return item
    enabled = [m for m in (studio.get("mcp") or []) if m.get("enabled")]
    if len(enabled) == 1 and not sid:
        return enabled[0]
    return None
