# -*- coding: utf-8 -*-
"""新闻简报单步：多源补齐与按信源轮询，避免强制 1 步后内容变薄。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def test_pick_diverse_by_source_round_robin():
    from tools import research as R

    arts = []
    for i in range(6):
        arts.append({"title": f"A{i}", "url": f"https://a.example/{i}", "source": "量子位"})
    for i in range(6):
        arts.append({"title": f"B{i}", "url": f"https://b.example/{i}", "source": "机器之心"})
    for i in range(2):
        arts.append({"title": f"C{i}", "url": f"https://c.example/{i}", "source": "钛媒体"})

    out = R._pick_diverse_by_source(arts, limit=9, max_per_source=3)
    assert len(out) == 9
    sources = {a["source"] for a in out}
    assert sources == {"量子位", "机器之心", "钛媒体"}
    # 第一轮每源 ≤3；凑满 9 条时第二轮可再补 1 条，单源仍不应垄断
    assert sum(1 for a in out if a["source"] == "量子位") <= 4
    assert sum(1 for a in out if a["source"] == "钛媒体") >= 2


def test_ensure_rich_sources_augments_when_thin(monkeypatch):
    from tools import research as R

    thin = [
        {
            "title": f"上游 {i}",
            "url": f"https://up.example/{i}",
            "source": "ai-news-daily",
            "summary": "s",
        }
        for i in range(3)
    ]
    built = [
        {
            "title": f"自建 {i}",
            "url": f"https://self.example/{i}",
            "source": src,
            "summary": "详情",
            "heat": 10 - i,
            "date": "2026-10-15",
        }
        for i, src in enumerate(
            ["量子位", "机器之心", "钛媒体", "DeepMind Blog", "Hugging Face", "arXiv"]
        )
    ]
    monkeypatch.setattr(
        "tools.ai_news_today.build_today_digest",
        lambda **kw: {"ok": True, "articles": built, "date": "2026-10-15"},
    )
    out = R._ensure_rich_news_sources(thin, limit=8, date="2026-10-15", min_sources=4)
    assert len(out) == 8
    assert len({a["source"] for a in out}) >= 4


def test_news_brief_digest_floors_limit_and_diversifies(monkeypatch):
    from tools import research as R

    monkeypatch.setenv("COSIGHT_NEWS_BRIEF", "1")
    upstream = [
        {
            "title": f"同源 {i}",
            "url": f"https://same.example/{i}",
            "source": "ai-news-daily",
            "summary": f"摘要{i}",
            "content": f"正文{i}",
            "heat": 20 - i,
            "time": "2026-10-15",
        }
        for i in range(12)
    ]
    monkeypatch.setattr(
        "tools.ai_news_daily.fetch_latest",
        lambda **kw: {
            "ok": True,
            "date": "2026-10-15",
            "articles": upstream,
            "data_url": "",
            "site": "https://github.com/fuxin9257/ai-news-daily",
        },
    )
    built = [
        {
            "title": f"外源 {i}",
            "url": f"https://other.example/{i}",
            "source": src,
            "summary": "外源摘要",
            "heat": 5,
            "date": "2026-10-15",
        }
        for i, src in enumerate(["量子位", "机器之心", "钛媒体", "TechCrunch"])
    ]
    monkeypatch.setattr(
        "tools.ai_news_today.build_today_digest",
        lambda **kw: {"ok": True, "articles": built, "date": "2026-10-15"},
    )

    out = R._ai_news_daily_digest(limit=8, use_ai_summary=False)
    assert out["ok"] is True
    assert out["count"] >= 10  # 简报下限抬到 10
    assert out.get("source_count", 0) >= 4
    monkeypatch.setenv("COSIGHT_NEWS_BRIEF", "0")


def test_news_brief_not_want_files_for_generate_jianbao():
    from services import cosight_bridge as B

    q = "帮我获取今天的 AI 新闻并生成简报"
    assert B._is_news_briefing_question(q) is True
    assert B._user_wants_export_files(q, []) is False
