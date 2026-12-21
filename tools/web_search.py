# -*- coding: utf-8 -*-
"""联网搜索 / 网页抓取（DeepSeek Search & Fetch），回灌前压缩无效信息。"""
from __future__ import annotations

from typing import Any, Dict

from services.search_compact import (
    compact_fetch_markdown,
    compact_search_hits,
    fetch_max_chars,
    search_max_results,
)


def web_search(
    query: str = "",
    count: int = 8,
    need_content: bool = False,
    **kwargs,
) -> Dict[str, Any]:
    """DeepSeek Search：按关键词返回结构化网页结果（已过滤/截断）。"""
    from services.deepseek_tools_api import deepseek_search_enabled, search

    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "query 不能为空", "results": []}
    if not deepseek_search_enabled():
        return {
            "ok": False,
            "error": "DeepSeek 搜索未启用（检查 DEEPSEEK_API_KEY / DEEPSEEK_SEARCH）",
            "results": [],
        }
    # 上游可多取一点再过滤，最终条数受 AGENT_SEARCH_MAX_RESULTS 限制
    try:
        want = max(1, min(20, int(count or 8)))
    except (TypeError, ValueError):
        want = 8
    fetch_n = min(20, max(want, search_max_results()) + 4)
    try:
        # need_content 默认关闭：全文进上下文极费 token，需要正文请用 fetch_webpage
        rows = search(q, count=fetch_n, need_content=False)
    except Exception as e:
        return {"ok": False, "error": str(e), "results": []}
    slim = compact_search_hits(rows, max_results=min(want, search_max_results()), content_key="snippet")
    return {
        "ok": True,
        "provider": "deepseek",
        "query": q,
        "count": len(slim),
        "results": slim,
        "note": "已过滤空摘要/登录墙等低质结果；正文请用 fetch_webpage(url)",
    }


def fetch_webpage(url: str = "", **kwargs) -> Dict[str, Any]:
    """DeepSeek Fetch：抓取单页为 Markdown（去噪声并限长）。"""
    from services.deepseek_tools_api import deepseek_search_enabled, fetch

    u = (url or "").strip()
    if not u:
        return {"ok": False, "error": "url 不能为空"}
    if not deepseek_search_enabled():
        return {
            "ok": False,
            "error": "DeepSeek Fetch 未启用（检查 DEEPSEEK_API_KEY / DEEPSEEK_SEARCH）",
        }
    try:
        data = fetch(u)
    except Exception as e:
        return {"ok": False, "error": str(e), "url": u}
    content, truncated = compact_fetch_markdown(
        str(data.get("content") or ""), max_chars=fetch_max_chars()
    )
    return {
        "ok": True,
        "provider": "deepseek",
        "url": u,
        "title": (data.get("title") or "")[:200],
        "content": content,
        "truncated": truncated,
    }
