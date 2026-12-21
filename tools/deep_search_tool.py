# -*- coding: utf-8 -*-
"""单智能体深度搜索：封装 Co-Sight DeepSearchToolkit（搜+筛+读网页+总结）。"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, Optional


def deep_search(query: str = "", question: str = "") -> dict:
    """
    深度联网检索并总结。
    query / question：检索问题（至少一个非空）。
    """
    q = (query or question or "").strip()
    if not q:
        raise ValueError("请提供 query（要深度检索的问题）")

    from config import DASHSCOPE_API_KEY, LLM_BASE_URL, LLM_MODEL

    api_key = (DASHSCOPE_API_KEY or "").strip()
    if not api_key:
        raise RuntimeError("未配置大模型 API Key，无法执行深度搜索")

    tavily_key = (
        os.getenv("TAVILY_API_KEY")
        or os.getenv("TAVILY_API_KEY_ALT")
        or ""
    ).strip()

    from vendor.cosight.cosight_app.cosight.tool.deep_search.deep_search import (
        DeepSearchToolkit,
    )

    toolkit = DeepSearchToolkit(
        {
            "base_url": (LLM_BASE_URL or "").rstrip("/"),
            "api_key": api_key,
            "model_name": LLM_MODEL,
        },
        {"api_key": tavily_key or None},
    )

    try:
        result = asyncio.run(toolkit.deep_search(q))
    except RuntimeError:
        # 已有事件循环时（少数环境）用新 loop
        loop = asyncio.new_event_loop()
        try:
            result = loop.run_until_complete(toolkit.deep_search(q))
        finally:
            loop.close()

    return _normalize_result(q, result)


def _normalize_result(query: str, result: Any) -> dict:
    analysis = ""
    summary = ""
    if isinstance(result, dict):
        analysis = str(result.get("analysis") or result.get("process") or "")
        summary = str(result.get("summary") or result.get("answer") or result.get("content") or "")
        if not summary and not analysis:
            summary = str(result)
    else:
        # dataclass / object
        analysis = str(getattr(result, "analysis", "") or "")
        summary = str(getattr(result, "summary", "") or "")
        if not summary:
            summary = str(result)

    text = (summary or analysis or "").strip()
    return {
        "ok": True,
        "query": query,
        "analysis": analysis[:8000] if analysis else "",
        "summary": summary[:12000] if summary else "",
        "report": text[:12000],
        "text": text[:12000],
        "message": (
            "深度搜索完成。请将 summary/report 要点整理后直接回复用户；"
            "未要求导出文件时不要生成 Word/HTML。"
        ),
    }
