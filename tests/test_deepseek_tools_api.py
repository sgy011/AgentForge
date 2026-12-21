# -*- coding: utf-8 -*-
"""DeepSeek Search/Fetch 客户端与工具包装（mock 网络）。"""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest


def test_search_as_tavily_hits_maps_fields(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("DEEPSEEK_SEARCH", "1")
    payload = {
        "results": [
            {
                "title": "Hello",
                "url": "https://example.com/a",
                "snippet": "snip",
                "summary": "sum",
                "date": "2026-03-20",
                "rerank_score": 2.4,
            }
        ]
    }

    class _Resp:
        def read(self):
            return json.dumps(payload).encode("utf-8")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    with patch("urllib.request.urlopen", return_value=_Resp()):
        from services.deepseek_tools_api import search_as_tavily_hits

        hits = search_as_tavily_hits("ai news", max_results=5)
    assert len(hits) == 1
    assert hits[0]["url"] == "https://example.com/a"
    assert hits[0]["provider"] == "deepseek"
    assert hits[0]["snippet"] == "sum"
    assert 0 < hits[0]["score"] <= 1


def test_web_search_tool_ok(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("DEEPSEEK_SEARCH", "1")
    with patch(
        "services.deepseek_tools_api.search",
        return_value=[
            {
                "title": "Large Language Models overview",
                "url": "https://x.test/1",
                "summary": "A practical summary of recent LLM training and inference techniques.",
                "snippet": "A practical summary of recent LLM training and inference techniques.",
                "date": "",
                "site_name": "x",
            }
        ],
    ):
        from tools.web_search import web_search

        out = web_search(query="llm", count=3)
    assert out["ok"] is True
    assert out["count"] == 1
    assert out["results"][0]["url"] == "https://x.test/1"


def test_web_search_disabled(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DSZ_KEY", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("DEEPSEEK_SEARCH", "0")
    from tools.web_search import web_search

    out = web_search(query="x")
    assert out["ok"] is False
    assert out["results"] == []


def test_fetch_webpage_truncates(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.setenv("AGENT_FETCH_MAX_CHARS", "3000")
    # 多行正文：单行会被先压到 2000，需堆多行才超过 fetch 上限
    long = "\n\n".join(f"段落{i}：" + ("内容" * 200) for i in range(40))
    with patch(
        "services.deepseek_tools_api.fetch",
        return_value={"title": "Page", "content": long, "url": "https://a.test"},
    ):
        from tools.web_search import fetch_webpage

        out = fetch_webpage(url="https://a.test")
    assert out["ok"] is True
    assert out["truncated"] is True
    assert "截断" in out["content"]


def test_tavily_fallback_when_no_keys(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY_ALT", raising=False)
    monkeypatch.delenv("TAVILY_API_KEYS", raising=False)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")

    fake_hits = [
        {
            "title": "D",
            "url": "https://d.test",
            "snippet": "s",
            "score": 0.7,
            "published_date": "",
            "provider": "deepseek",
        }
    ]
    with patch(
        "vendor.cosight.cosight_app.common.tavily_util._deepseek_search_fallback",
        return_value=fake_hits,
    ) as fb:
        from vendor.cosight.cosight_app.common.tavily_util import tavily_search

        out = tavily_search("q", max_results=3)
    assert out == fake_hits
    fb.assert_called_once()


def test_tools_registered():
    from core.registry import registry
    from tools import register_all_tools

    register_all_tools()
    assert registry.get("web_search") is not None
    assert registry.get("fetch_webpage") is not None
