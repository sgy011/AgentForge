# -*- coding: utf-8 -*-
"""专栏个性化订阅：公众号 / RSS。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest


@pytest.fixture()
def submod(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    # 重新绑定模块路径
    import importlib
    import services.wiki_subscriptions as m

    importlib.reload(m)
    m.init_db()
    monkeypatch.setattr(m, "resolve_wechat_account_name", lambda n: (n or "").strip())
    return m


def test_add_wechat_and_list(submod, monkeypatch):
    monkeypatch.setenv("WE_MP_RSS_BASE", "http://werss.test:8001")
    monkeypatch.setattr(
        submod,
        "resolve_wemprss_mp",
        lambda n: {
            "id": "MP_WXS_1",
            "mp_name": n,
            "feed_url": "http://werss.test:8001/rss/MP_WXS_1",
        },
    )

    def fake_fetch(name, limit=12, feed_id="", feed_url=""):
        return (
            [
                {
                    "title": "测试文章一",
                    "url": "https://mp.weixin.qq.com/s/abc123",
                    "summary": "摘要",
                    "account_name": name,
                    "published_at": "1天前",
                }
            ],
            "we-mp-rss",
        )

    monkeypatch.setattr(submod, "fetch_wechat_articles", fake_fetch)
    r = submod.add_subscription(7, source_type="wechat", name="机器之心")
    assert r["ok"] is True
    assert r["refresh"]["added"] >= 1
    listed = submod.list_subscriptions(7)
    assert len(listed["subscriptions"]) == 1
    feed = submod.list_feed(7)
    assert feed["items"][0]["title"] == "测试文章一"


def test_duplicate_wechat_rejected(submod, monkeypatch):
    monkeypatch.setenv("WE_MP_RSS_BASE", "http://werss.test:8001")
    monkeypatch.setattr(
        submod,
        "resolve_wemprss_mp",
        lambda n: {
            "id": "MP_WXS_2",
            "mp_name": n,
            "feed_url": "http://werss.test:8001/rss/MP_WXS_2",
        },
    )
    monkeypatch.setattr(
        submod,
        "fetch_wechat_articles",
        lambda *a, **k: ([], "empty"),
    )
    a = submod.add_subscription(1, source_type="wechat", name="量子位")
    assert a["ok"] is True
    b = submod.add_subscription(1, source_type="wechat", name="量子位")
    assert b["ok"] is False


def test_add_wechat_requires_wemprss(submod, monkeypatch):
    monkeypatch.delenv("WE_MP_RSS_BASE", raising=False)
    monkeypatch.delenv("WIKI_SUB_WEMPRSS_BASE", raising=False)
    r = submod.add_subscription(1, source_type="wechat", name="机器之心")
    assert r["ok"] is False
    assert "WE_MP_RSS_BASE" in (r.get("error") or "")

def test_parse_sogou_html(submod):
    html = """
    <ul class="news-list">
      <li>
        <div class="txt-box">
          <h3><a href="https://weixin.sogou.com/link?url=xxx">大模型新进展</a></h3>
          <p class="txt-info">这是摘要内容</p>
          <div class="s-p">
            <a class="account" href="#">机器之心</a>
            <span class="s2">2天前</span>
          </div>
        </div>
      </li>
    </ul>
    """
    items = submod._parse_sogou_weixin_articles(html)
    assert len(items) == 1
    assert items[0]["title"] == "大模型新进展"
    assert items[0]["account_name"] == "机器之心"


def test_account_match_strict(submod):
    assert submod.is_same_wechat_account("新智元", "新智元")
    assert submod.is_same_wechat_account("新智元", "新智元公众号")
    assert not submod.is_same_wechat_account("新智元", "机器之心")
    assert not submod.is_same_wechat_account("新智元", "")


def test_filter_by_account_drops_others(submod):
    items = [
        {"title": "a", "url": "https://x/1", "account_name": "新智元"},
        {"title": "b", "url": "https://x/2", "account_name": "量子位"},
        {"title": "c", "url": "https://x/3", "account_name": "新智元"},
    ]
    got = submod._filter_by_account(items, "新智元")
    assert [x["title"] for x in got] == ["a", "c"]


def test_home_bundle_guest(submod):
    j = submod.home_bundle(None)
    assert j["logged_in"] is False
    assert j["items"] == []


def test_fetch_only_wemprss(submod, monkeypatch):
    monkeypatch.setenv("WE_MP_RSS_BASE", "http://werss.test:8001")
    monkeypatch.setattr(
        submod,
        "fetch_wechat_via_wemprss",
        lambda name, limit=12, feed_id="", feed_url="": [
            {
                "title": "来自WeRSS",
                "url": "https://mp.weixin.qq.com/s/w1",
                "summary": "s",
                "account_name": name,
                "published_at": "今天",
            }
        ],
    )
    items, backend = submod.fetch_wechat_articles("机器之心")
    assert backend == "we-mp-rss"
    assert items[0]["title"] == "来自WeRSS"


def test_fetch_rejects_without_wemprss(submod, monkeypatch):
    monkeypatch.delenv("WE_MP_RSS_BASE", raising=False)
    monkeypatch.delenv("WIKI_SUB_WEMPRSS_BASE", raising=False)
    items, backend = submod.fetch_wechat_articles("机器之心")
    assert items == []
    assert "WE_MP_RSS_BASE" in backend


def test_resolve_wemprss_mp_strict(submod, monkeypatch):
    monkeypatch.setenv("WE_MP_RSS_BASE", "http://werss.test:8001")
    monkeypatch.setattr(
        submod,
        "list_wemprss_mps",
        lambda kw="", limit=50, offset=0: [
            {"id": "MP_WXS_1", "mp_name": "机器之心", "feed_url": "http://werss.test:8001/rss/MP_WXS_1"},
            {"id": "MP_WXS_2", "mp_name": "量子位", "feed_url": "http://werss.test:8001/rss/MP_WXS_2"},
        ],
    )
    hit = submod.resolve_wemprss_mp("机器之心")
    assert hit and hit["id"] == "MP_WXS_1"
    assert submod.resolve_wemprss_mp("不存在的号") is None


def test_list_wemprss_daily_feeds(submod, monkeypatch):
    monkeypatch.setenv("WE_MP_RSS_BASE", "http://werss.test:8001")
    monkeypatch.setenv("WE_MP_RSS_DAILY", "1")
    monkeypatch.setattr(
        submod,
        "list_wemprss_mps",
        lambda kw="", limit=50, offset=0: [
            {"id": "MP_WXS_1", "mp_name": "新智元", "feed_url": "http://werss.test:8001/rss/MP_WXS_1"},
        ],
    )
    feeds = submod.list_wemprss_daily_feeds()
    assert feeds == [{"name": "新智元", "url": "http://werss.test:8001/rss/MP_WXS_1"}]


def test_curated_rss_in_home_bundle(submod, monkeypatch):
    cat = submod.curated_rss_catalog()
    assert len(cat) >= 15
    names = {x.get("name") for x in cat}
    assert "新智元" in names and "阮一峰的网络日志" in names and "机器之心" in names
    assert all(
        (x.get("feed_url") or "").startswith("http") or x.get("feed_url") == "builtin:daily-ai"
        for x in cat
    )
    guest = submod.home_bundle(None)
    assert guest["ok"]
    assert len(guest.get("suggested_rss") or []) == 5
    assert len(guest.get("supported_sources") or []) >= len(cat)
    browse = submod.search_sources("")
    assert browse["exists"] is True and browse.get("browse") is True
    assert len(browse["results"]) >= len(cat)
    monkeypatch.setattr(submod, "refresh_all", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(
        submod,
        "fetch_rss_items",
        lambda url, limit=20: [
            {
                "title": "rss-1",
                "url": "https://example.com/a",
                "summary": "s",
                "published_at": "",
            }
        ],
    )
    first = next(x for x in cat if str(x.get("feed_url") or "").startswith("http"))
    r = submod.add_subscription(
        9,
        source_type="rss",
        name=first["name"],
        feed_url=first["feed_url"],
    )
    assert r["ok"] is True
    bundled = submod.home_bundle(9)
    assert bundled["logged_in"] is True
    assert len(bundled["suggested_rss"]) == 5
    assert all(x["feed_url"] != first["feed_url"] for x in bundled["suggested_rss"])
    marked = [x for x in bundled["supported_sources"] if x["feed_url"] == first["feed_url"]]
    assert marked and marked[0]["subscribed"] is True
    hit = submod.search_sources("量子位")
    assert hit["exists"] is True
    miss = submod.search_sources("不存在的源zzz")
    assert miss["exists"] is False


def test_daily_ai_digest_not_full_account(submod, monkeypatch):
    names = {x.get("name") for x in submod.curated_rss_catalog()}
    assert "今日 AI 动态" in names
    monkeypatch.setattr(
        submod,
        "fetch_daily_ai_items",
        lambda limit=30: [
            {
                "title": "仅相关条目",
                "url": "https://example.com/ai-1",
                "summary": "Tavily 深度搜索 · 摘要",
                "account_name": "Tavily 深度搜索",
                "published_at": "2026-10-19",
            }
        ],
    )
    r = submod.add_subscription(
        4, source_type="digest", name="今日 AI 动态", feed_url="builtin:daily-ai"
    )
    assert r["ok"] is True
    items = submod.list_feed(4)["items"]
    assert len(items) == 1
    assert items[0]["title"] == "仅相关条目"
    assert items[0]["source_type"] == "digest"


def test_custom_rss_url_rejected(submod):
    r = submod.add_subscription(
        3,
        source_type="rss",
        name="任意",
        feed_url="https://example.com/custom-feed.xml",
    )
    assert r["ok"] is False
    assert "不支持自定义" in (r.get("error") or "")
