# -*- coding: utf-8 -*-
"""要闻新鲜度 / 断更告警机读字段。"""
from __future__ import annotations

from datetime import timedelta


def test_news_freshness_health_never_run(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    from services import kb_schedule as s

    state = tmp_path / ".cache" / "kb_schedule_state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(s, "_state_path", lambda: state)
    monkeypatch.setattr(s, "_cache_dir", lambda: tmp_path / ".cache")

    h = s.news_freshness_health(stale_hours=20)
    assert h["status"] in ("stale", "warn", "ok")
    assert "alerts" in h
    assert "daily_news_never_run" in h["alerts"] or h.get("age_hours") is None
    assert "source_share" in h
    assert "needs_catch_up" in h


def test_news_freshness_stale_alert(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    from services import kb_schedule as s

    state = tmp_path / ".cache" / "kb_schedule_state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(s, "_state_path", lambda: state)
    monkeypatch.setattr(s, "_cache_dir", lambda: tmp_path / ".cache")

    old = (s._now() - timedelta(hours=30)).isoformat(timespec="seconds")
    s._save_state({"daily_news": {"at": old, "ok": True, "date": "2000-01-01"}})
    h = s.news_freshness_health(stale_hours=20)
    assert h["status"] == "stale"
    assert "daily_news_stale" in h["alerts"]
    assert h["age_hours"] is not None and h["age_hours"] >= 20


def test_describe_schedule_includes_freshness(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    from services import kb_schedule as s

    state = tmp_path / ".cache" / "kb_schedule_state.json"
    state.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(s, "_state_path", lambda: state)
    monkeypatch.setattr(s, "_cache_dir", lambda: tmp_path / ".cache")
    info = s.describe_schedule()
    assert "freshness" in info
    assert "freshness" in info.get("daily_news", {})
