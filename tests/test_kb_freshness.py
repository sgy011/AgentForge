# -*- coding: utf-8 -*-
"""知识库新鲜度保障：自建当日聚合 / 缓存新鲜度判定 / 周更补跑与跨进程互斥。

对应问题：
1. 首页「今日 AI 发展动态」长期停在上游最后一次更新的日期（上游静态仓停更）；
2. 动态前沿 / 项目跟踪的周更首次部署错过档期后要等一周。
"""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest


def _fake_item(i: int, source: str = "Hacker News"):
    slug = source.lower().replace(" ", "-")
    return {
        "title": f"AI 测试条目 {i}",
        "url": f"https://{slug}-{i}.example.com/post/{i}",
        "summary": "摘要",
        "published": "",
        "source": source,
        "heat": 100 - i,
    }


def _articles(date: str, n: int = 4, source: str = "Hacker News"):
    slug = source.lower().replace(" ", "-")
    return [
        {
            "title": f"{source} 条目 {i}",
            "url": f"https://{slug}-{i}.example.com/post/{i}",
            "summary": "摘要",
            "category": "community_hot",
            "category_zh": "社区热点",
            "source": source,
            "heat": 10 - i,
            "date": date,
        }
        for i in range(n)
    ]


# --------------------------------------------------------------------------- #
# 1) 自建当日聚合
# --------------------------------------------------------------------------- #
def test_self_built_digest_schema(monkeypatch):
    from tools import ai_news_daily, ai_news_today as t

    monkeypatch.setattr(t, "fetch_deep_search_ai", lambda **kw: [_fake_item(1), _fake_item(2)])
    monkeypatch.setattr(t, "fetch_hn_ai", lambda **kw: [])
    monkeypatch.setattr(
        t, "fetch_cn_media", lambda **kw: [_fake_item(3, "量子位"), _fake_item(4, "新智元")]
    )
    monkeypatch.setattr(t, "fetch_tmtpost_ai", lambda **kw: [_fake_item(5, "钛媒体")])

    day = t.build_today_digest(limit=5, with_summary=False)
    assert day["ok"] is True
    assert day["date"] == t.today_cn()
    assert day["self_built"] is True and day["stale"] is False
    assert len(day["articles"]) >= 3

    art = day["articles"][0]
    for key in ("title", "url", "source", "summary", "category", "category_zh", "heat", "date"):
        assert key in art

    # 落盘格式与 ai-news-daily 一致，现有缓存通道可直接读
    f = ai_news_daily._cache_dir() / f"{day['date']}.js"
    assert f.is_file()
    text = f.read_text(encoding="utf-8")
    assert "NEWS_DATA" in text and day["date"] in text


def test_self_built_digest_not_enough_items(monkeypatch):
    """所有信源都空 → 自建聚合应判定 ok=False（条数不足，不给首页用）。

    ⚠️ 2026-10-12：默认链路已从 Hacker News 换成深度搜索（Tavily + 百度），
    必须连 `fetch_deep_search_ai` 一起打桩，否则真的会去打网络、
    捞回线上新闻把这条「无数据」用例弄成假成功。
    """
    from tools import ai_news_today as t

    monkeypatch.setattr(t, "fetch_deep_search_ai", lambda **kw: [])
    monkeypatch.setattr(t, "fetch_hn_ai", lambda **kw: [])
    monkeypatch.setattr(t, "fetch_cn_media", lambda **kw: [])
    monkeypatch.setattr(t, "fetch_tmtpost_ai", lambda **kw: [])
    assert t.build_today_digest(limit=10)["ok"] is False


# --------------------------------------------------------------------------- #
# 2) 上游停更 → fetch_latest 自动改用自建聚合
# --------------------------------------------------------------------------- #
def test_fetch_latest_falls_back_when_upstream_stale(monkeypatch):
    from tools import ai_news_daily, ai_news_today

    monkeypatch.setattr(
        ai_news_daily,
        "fetch_manifest",
        lambda: {"latest": "2020-01-01", "dates": ["2020-01-01"]},
    )
    monkeypatch.setattr(
        ai_news_daily,
        "fetch_day",
        lambda date: {
            "date": date,
            "items": [
                {
                    "title": "上游旧条目",
                    "url": "https://old.example.com/a",
                    "summary": "",
                    "category": "product_release",
                    "heat": 1,
                }
            ],
        },
    )
    today = ai_news_today.today_cn()
    monkeypatch.setattr(
        ai_news_today,
        "build_today_digest",
        lambda **kw: {
            "ok": True,
            "date": today,
            "count": 3,
            "total_count": 3,
            "articles": _articles(today, 3),
            "self_built": True,
            "stale": False,
            "sources": ["Hacker News"],
        },
    )

    out = ai_news_daily.fetch_latest(limit=5)
    assert out["ok"] is True
    assert out["self_built"] is True
    assert out["date"] == today
    assert out["articles"][0]["title"].startswith("Hacker News 条目")


def test_fetch_latest_marks_stale_when_fallback_unavailable(monkeypatch):
    from tools import ai_news_daily, ai_news_today

    monkeypatch.setattr(
        ai_news_daily,
        "fetch_manifest",
        lambda: {"latest": "2020-01-01", "dates": ["2020-01-01"]},
    )
    monkeypatch.setattr(
        ai_news_daily,
        "fetch_day",
        lambda date: {
            "date": date,
            "items": [
                {
                    "title": "上游旧条目",
                    "url": "https://old.example.com/a",
                    "summary": "",
                    "category": "product_release",
                    "heat": 1,
                }
            ],
        },
    )
    monkeypatch.setattr(ai_news_today, "build_today_digest", lambda **kw: {"ok": False})

    out = ai_news_daily.fetch_latest(limit=5)
    assert out["ok"] is True and out["stale"] is True
    assert out["date"] == "2020-01-01"


def test_upstream_repo_gone_falls_back_to_self_built(monkeypatch):
    """上游仓整仓消失 + 本地缓存不可用 → 必须回落到自建聚合，而不是抛错。

    背景：审计文档 §4 P2-4 指出 `tools/ai_news_daily.py` 依赖单一第三方个人
    仓库 `fuxin9257/ai-news-daily`。原实现在 manifest 拉取失败时**只**尝试本地
    缓存日，缓存也没有就直接 raise —— 会把首页动态整条链路打挂。
    自建聚合（`_try_self_built_today`）完全不依赖上游仓，必须在这条路径上也用上。
    """
    from tools import ai_news_daily, ai_news_today

    def _boom(*a, **kw):
        raise OSError("404 repository has been deleted")

    monkeypatch.setattr(ai_news_daily, "fetch_manifest", _boom)
    monkeypatch.setattr(ai_news_daily, "fetch_day", _boom)
    # 排掉本地缓存日，模拟全新部署（缓存目录为空）
    monkeypatch.setattr(ai_news_daily, "_cache_dir", lambda: __import__("pathlib").Path("/nonexistent-kb-cache"))
    monkeypatch.setattr(
        ai_news_today,
        "build_today_digest",
        lambda **kw: {
            "ok": True,
            "self_built": True,
            "date": ai_news_today.today_cn(),
            # ⚠️ `_try_self_built_today` 要求 **≥3 条** 才采纳（少于 3 条视为
            # 聚合失败、宁可回退上游旧数据）。这里必须满足该契约。
            "articles": [
                {"title": f"自建条目{i}", "url": f"https://x.example.com/{i}",
                 "source": "Hacker News", "category": "community_hot", "heat": 9 - i}
                for i in range(4)
            ],
            "sources": ["Hacker News"],
        },
    )

    out = ai_news_daily.fetch_latest(limit=5)
    assert out["ok"] is True, "上游消失时必须回落到自建聚合，不能抛错"
    # 自建聚合的响应带 self_built 标记与自己的 articles（不经过上游 day 结构）
    assert out.get("self_built") is True, f"应来自自建聚合: {out.keys()}"
    assert out["articles"], "自建聚合应返回条目"


def test_upstream_repo_gone_and_all_fallbacks_dead_raises(monkeypatch):
    """两条兜底都不可用时才允许抛出（由调用方呈现错误）。"""
    from tools import ai_news_daily, ai_news_today

    def _boom(*a, **kw):
        raise OSError("dead")

    monkeypatch.setattr(ai_news_daily, "fetch_manifest", _boom)
    monkeypatch.setattr(ai_news_daily, "fetch_day", _boom)
    monkeypatch.setattr(ai_news_daily, "_cache_dir", lambda: __import__("pathlib").Path("/nonexistent-kb-cache"))
    monkeypatch.setattr(ai_news_today, "build_today_digest", lambda **kw: {"ok": False})

    import pytest

    with pytest.raises(Exception):
        ai_news_daily.fetch_latest(limit=5)


# --------------------------------------------------------------------------- #
# 3) 首页缓存的「新鲜」判定
# --------------------------------------------------------------------------- #
def _patch_cache(monkeypatch, date: str, *, self_built: bool = False, sources=None, n: int = 4):
    from services import ai_wiki_browse as b

    monkeypatch.setattr(
        b,
        "_daily_news_from_cache",
        lambda lim: {
            "ok": True,
            "date": date,
            "stale": date != b._today_cn(),
            "self_built": self_built,
            "sources": sources or [],
            "articles": _articles(date, n=n),
        },
    )


def test_daily_news_stale_cache_triggers_background_refresh(monkeypatch):
    from services import ai_wiki_browse as b

    _patch_cache(monkeypatch, "2020-01-01")
    kicked = {"n": 0}

    def _kick(lim, **kw):
        kicked["n"] += 1
        return True

    monkeypatch.setattr(b, "_kick_background_refresh", _kick)

    out = b.daily_news(limit=5)
    assert out["ok"] is True
    assert out["date"] == "2020-01-01"
    assert out["stale"] is True
    assert out["self_built"] is False
    assert "当日暂无更新" in out["note"] and "后台更新" in out["note"]
    assert out["sources"] == ["Hacker News"]
    assert kicked["n"] == 1


def test_daily_news_fresh_cache_served_without_refresh(monkeypatch):
    from services import ai_wiki_browse as b

    today = b._today_cn()
    _patch_cache(monkeypatch, today, n=8)
    kicked = {"n": 0}
    monkeypatch.setattr(b, "_kick_background_refresh", lambda lim, **kw: kicked.__setitem__("n", 1))

    out = b.daily_news(limit=5)
    assert out["ok"] is True and out["date"] == today
    assert out["stale"] is False and out["note"] == ""
    assert kicked["n"] == 0
    assert len(out["articles"]) == 5


def test_daily_news_default_is_30(monkeypatch):
    """默认 30 条：缓存足够时直接出满，不触发补跑。"""
    from services import ai_wiki_browse as b

    today = b._today_cn()
    _patch_cache(monkeypatch, today, n=40)
    kicked = {"n": 0}
    monkeypatch.setattr(b, "_kick_background_refresh", lambda lim, **kw: kicked.__setitem__("n", 1))

    out = b.daily_news()
    assert len(out["articles"]) == 30
    assert kicked["n"] == 0


def test_daily_news_cache_short_of_limit_kicks_fill(monkeypatch):
    """当天缓存条数不足目标（上游单日仅 10~20 条）→ 后台补齐且不阻塞页面。"""
    from services import ai_wiki_browse as b

    today = b._today_cn()
    _patch_cache(monkeypatch, today, n=10)
    kicked = {"n": 0}

    def _kick(lim, **kw):
        kicked["n"] += 1
        kicked["lim"] = lim
        return True

    monkeypatch.setattr(b, "_kick_background_refresh", _kick)

    out = b.daily_news(limit=30)
    assert out["ok"] is True and out["date"] == today
    assert len(out["articles"]) == 10  # 先给现有条目，页面不阻塞
    assert kicked["lim"] == 30
    assert "补齐" in (out["note"] or out["error"] or "")


def test_daily_news_self_built_note(monkeypatch):
    from services import ai_wiki_browse as b

    _patch_cache(monkeypatch, b._today_cn(), self_built=True, sources=["Hacker News", "量子位"])
    monkeypatch.setattr(b, "_kick_background_refresh", lambda lim, **kw: False)

    out = b.daily_news(limit=5)
    assert out["self_built"] is True
    assert "自建聚合" in out["note"] and "Hacker News" in out["note"]
    assert out["site"] == ""


# --------------------------------------------------------------------------- #
# 4) 周更：启动补跑 + 跨进程互斥
# --------------------------------------------------------------------------- #
def test_needs_catch_up_and_state_recording(monkeypatch):
    from services import kb_schedule as s

    monkeypatch.delenv("AI_KB_CATCHUP", raising=False)
    state = s._state_path()
    if state.is_file():
        state.unlink()

    assert s.needs_catch_up("weekly") is True
    s._record_run("weekly", {"ok": True, "ingested": 5})
    assert s.needs_catch_up("weekly") is False
    info = s.describe_schedule()
    assert info["weekly"]["last_run"]["ingested"] == 5
    assert info["weekly"]["needs_catch_up"] is False

    monkeypatch.setenv("AI_KB_CATCHUP", "0")
    assert s.needs_catch_up("weekly") is False


def test_needs_catch_up_after_long_gap(monkeypatch):
    from services import kb_schedule as s

    monkeypatch.delenv("AI_KB_CATCHUP", raising=False)
    old = (s._now() - timedelta(days=9)).isoformat(timespec="seconds")
    s._save_state({"weekly": {"at": old, "ok": True}})
    assert s.needs_catch_up("weekly") is True


def test_single_flight_blocks_duplicate_run(monkeypatch):
    from services import kb_schedule as s

    with s._single_flight("weekly") as first:
        assert first is True
        with s._single_flight("weekly") as second:
            assert second is False


def test_weekly_update_skips_when_locked(monkeypatch):
    from services import kb_schedule as s

    called = {"n": 0}

    def _impl(**kw):
        called["n"] += 1
        return {"ok": True, "ingested": 1, "errors": []}

    monkeypatch.setattr(s, "_run_weekly_kb_update_impl", _impl)

    with s._single_flight("weekly") as got:
        assert got is True
        out = s.run_weekly_kb_update()
    assert out.get("skipped_duplicate") is True and called["n"] == 0

    out2 = s.run_weekly_kb_update()
    assert out2["ingested"] == 1 and called["n"] == 1


def test_fetch_latest_augments_to_30(monkeypatch):
    """上游单日只有 16 条时，用自建聚合补齐到 30 条；去重且不写坏缓存。"""
    from tools import ai_news_daily

    date = "2026-10-02"
    upstream = [
        {
            "title": f"上游条目 {i}",
            "url": f"https://upstream.example.com/{i}",
            "source": "ai-news-daily",
            "summary": "s",
            "heat": 50 - i,
            "date": date,
        }
        for i in range(16)
    ]
    self_built = [
        {
            "title": f"自建条目 {i}",
            "url": f"https://self.example.com/{i}",
            "source": "量子位",
            "summary": "s",
            "category": "community_hot",
            "category_zh": "社区热点",
            "heat": i,
            "date": date,
        }
        for i in range(30)
    ]
    # 前 2 条与上游重复（同 URL），应被去重跳过
    self_built[0]["url"] = upstream[0]["url"]
    self_built[1]["title"] = upstream[1]["title"]

    monkeypatch.setattr(
        "tools.ai_news_today.build_today_digest",
        lambda **kw: {"ok": True, "articles": self_built, "date": date},
    )
    written = {}
    monkeypatch.setattr(
        "tools.ai_news_today.write_day_cache",
        lambda d, day: written.__setitem__("day", day),
    )

    out, added = ai_news_daily._augment_with_self_built(
        list(upstream), limit=30, date=date, day={"date": date, "items": upstream}
    )
    assert len(out) == 30 and added == 14
    titles = {a["title"] for a in out}
    assert f"自建条目 0" not in titles and "自建条目 2" in titles
    assert written["day"]["total_count"] == 30
    assert written["day"]["source"] == "ai-news-daily+self_aggregate"


def test_fetch_latest_limit_clamped(monkeypatch):
    """默认 30 条，硬上限 60 条。"""
    from tools import ai_news_daily

    assert ai_news_daily.DEFAULT_NEWS_LIMIT == 30
    assert ai_news_daily.MAX_NEWS_LIMIT == 60

    calls = {}

    def _fake_fetch_latest(**kw):
        calls.update(kw)
        return {"ok": True, "date": "2026-10-02", "articles": []}

    monkeypatch.setattr(ai_news_daily, "fetch_manifest", lambda: {"latest": "2026-10-02"})
    monkeypatch.setattr(
        ai_news_daily,
        "fetch_day",
        lambda d: {"date": d, "items": [{"title": f"t{i}", "url": f"https://x.com/{i}"} for i in range(80)]},
    )
    monkeypatch.setattr(ai_news_daily, "_today_cn", lambda: "2026-10-02")

    out = ai_news_daily.fetch_latest(limit=999)
    assert len(out["articles"]) == 60
    out2 = ai_news_daily.fetch_latest()
    assert len(out2["articles"]) == 30
