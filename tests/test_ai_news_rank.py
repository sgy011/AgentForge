# -*- coding: utf-8 -*-
"""今日动态：日期/内容评分 + 兴趣重排。"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from services import ai_news_rank as r


CN = timezone(timedelta(hours=8))


def _item(**kw):
    base = {
        "title": "大模型发布测试标题足够长",
        "url": "https://aiera.com.cn/x",
        "summary": "这是一段足够长的中文摘要，用于测试内容质量评分是否给到合理权重。" * 2,
        "source": "新智元",
        "category": "product_release",
        "category_zh": "产品发布",
        "heat": 10,
        "date": datetime.now(CN).strftime("%Y-%m-%d"),
        "published": datetime.now(CN).strftime("%a, %d %b %Y %H:%M:%S +0800"),
    }
    base.update(kw)
    return base


def test_freshness_prefers_newer():
    now = datetime.now(CN)
    fresh = (now - timedelta(hours=2)).strftime("%a, %d %b %Y %H:%M:%S +0800")
    old = (now - timedelta(days=5)).strftime("%a, %d %b %Y %H:%M:%S +0800")
    assert r.freshness_score(fresh) > r.freshness_score(old)


def test_select_by_score_orders_and_diversifies():
    now = datetime.now(CN)
    items = [
        _item(
            title="旧闻量子位",
            source="量子位",
            url="https://www.qbitai.com/1",
            published=(now - timedelta(days=4)).strftime("%a, %d %b %Y %H:%M:%S +0800"),
            summary="短",
            heat=0,
        ),
        _item(
            title="今日新智元重磅发布 Claude",
            source="新智元",
            url="https://aiera.com.cn/2",
            published=now.strftime("%a, %d %b %Y %H:%M:%S +0800"),
        ),
        _item(
            title="今日IT之家也发了AI",
            source="IT之家",
            url="https://www.ithome.com/3",
            published=now.strftime("%a, %d %b %Y %H:%M:%S +0800"),
            summary="摘要够长" * 20,
        ),
    ]
    out = r.select_by_score(items, limit=3, prefs=None, max_per_source=2)
    assert out[0]["source"] in ("新智元", "IT之家")
    assert any(x["source"] == "新智元" for x in out)


def test_interest_boost_prefers_matching_category():
    prefs = {"product_release": 1.0, "research_paper": 0.1}
    a = _item(category="product_release", title="产品发布 GPT")
    b = _item(
        category="regulation",
        title="监管无关条目",
        url="https://example.com/r",
        summary="政策监管合规讨论摘要" * 5,
    )
    assert r.interest_boost(a, prefs) > r.interest_boost(b, prefs)
    ranked = r.select_by_score([b, a], limit=2, prefs=prefs)
    assert ranked[0]["category"] == "product_release"


def test_community_prefs_map_to_news():
    mapped = r.community_prefs_to_news_prefs({"大模型与AIGC": 10.0, "实训交流": 1.0})
    assert "product_release" in mapped
    assert "research_paper" in mapped
    assert mapped["product_release"] > 0.5


def test_rank_for_user_without_login():
    items = [_item(title="A"), _item(title="B", url="https://aiera.com.cn/b")]
    out = r.rank_for_user(items, user_id=None, limit=2)
    assert out["personalized"] is False
    assert len(out["articles"]) == 2
