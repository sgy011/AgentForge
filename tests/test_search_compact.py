# -*- coding: utf-8 -*-
from __future__ import annotations

from services.search_compact import (
    compact_fetch_markdown,
    compact_search_hits,
    is_low_value_hit,
)


def test_drop_login_and_empty():
    assert is_low_value_hit(title="Login", url="https://example.com/login", snippet="please sign in")
    assert is_low_value_hit(title="", url="https://a.com/x", snippet="")
    assert not is_low_value_hit(
        title="GPT-5 release",
        url="https://openai.com/blog/gpt",
        snippet="OpenAI announced a new model with improved reasoning today.",
    )


def test_compact_dedupe_and_cap(monkeypatch):
    monkeypatch.setenv("AGENT_SEARCH_MAX_RESULTS", "3")
    monkeypatch.setenv("AGENT_SEARCH_SNIPPET_CHARS", "80")
    rows = [
        {
            "title": "A",
            "url": "https://www.example.com/a",
            "snippet": "good " * 40,
            "score": 0.9,
        },
        {
            "title": "A dup",
            "url": "https://example.com/a/",
            "snippet": "same page",
            "score": 0.8,
        },
        {
            "title": "Login",
            "url": "https://site.com/login",
            "snippet": "sign in to continue reading the article please",
            "score": 0.99,
        },
        {
            "title": "B",
            "url": "https://news.example.com/b",
            "snippet": "another solid hit about the topic with enough text",
            "score": 0.7,
        },
        {
            "title": "C",
            "url": "https://blog.example.com/c",
            "snippet": "third useful result with adequate length for keeping",
            "score": 0.6,
        },
        {
            "title": "D",
            "url": "https://blog.example.com/d",
            "snippet": "fourth should be dropped by max_results",
            "score": 0.5,
        },
    ]
    out = compact_search_hits(rows, content_key="snippet")
    assert len(out) <= 3
    urls = [x["url"] for x in out]
    assert not any("login" in u for u in urls)
    assert len(out[0]["snippet"]) <= 85


def test_fetch_strip_boilerplate():
    md = "\n".join(
        [
            "# Title",
            "",
            "",
            "",
            "Useful paragraph one about the product.",
            "Cookie",
            "Copyright",
            "Useful paragraph two continues the story with more detail.",
            "Advertisement",
            "More body " * 80,
        ]
    )
    body, truncated = compact_fetch_markdown(md, max_chars=180)
    assert "Useful paragraph one" in body
    assert truncated is True
    assert "\nCookie\n" not in ("\n" + body + "\n")
    assert len(body) <= 220
