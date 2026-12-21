# -*- coding: utf-8 -*-
from __future__ import annotations


def test_exempt_2139424961(monkeypatch):
    monkeypatch.setenv("AGENT_TOKEN_QUOTA_EXEMPT", "2139424961@qq.com,2139424961")
    monkeypatch.setenv("AGENT_FREE_TOKEN_QUOTA", "1000")
    from services import token_quota

    assert token_quota.is_exempt(email="2139424961@qq.com")
    assert token_quota.is_exempt(email="2139424961@other.com")
    assert token_quota.is_exempt(username="2139424961")
    assert not token_quota.is_exempt(email="demo@qq.com")


def test_quota_blocks_when_over(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_USAGE_DB", str(tmp_path / "u.db"))
    monkeypatch.setenv("AGENT_FREE_TOKEN_QUOTA", "100")
    monkeypatch.setenv("AGENT_TOKEN_QUOTA_EXEMPT", "")
    from services import token_quota, usage_meter

    usage_meter.record(
        user_id=7,
        model="m",
        prompt_tokens=40,
        completion_tokens=60,
        total_tokens=100,
        source="t",
    )
    st = token_quota.status(7, email="u@qq.com", has_byok=False)
    assert st["over_quota"] is True
    assert st["allowed"] is False
    err = token_quota.check_or_error(7, email="u@qq.com", has_byok=False)
    assert err and err["code"] == "token_quota_exceeded"

    st2 = token_quota.status(7, email="u@qq.com", has_byok=True)
    assert st2["allowed"] is True
    assert token_quota.check_or_error(7, email="u@qq.com", has_byok=True) is None


def test_new_user_has_full_remaining(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_USAGE_DB", str(tmp_path / "u2.db"))
    monkeypatch.setenv("AGENT_FREE_TOKEN_QUOTA", "10000")
    monkeypatch.setenv("AGENT_TOKEN_QUOTA_EXEMPT", "2139424961")
    monkeypatch.setenv("AGENT_TOKEN_QUOTA_BY_EMAIL", "demo@qq.com:50000")
    from services import token_quota

    st = token_quota.status(99, email="newbie@qq.com")
    assert st["used"] == 0
    assert st["remaining"] == 10000
    assert st["allowed"] is True


def test_demo_quota_50000(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_USAGE_DB", str(tmp_path / "u3.db"))
    monkeypatch.setenv("AGENT_FREE_TOKEN_QUOTA", "10000")
    monkeypatch.setenv("AGENT_TOKEN_QUOTA_BY_EMAIL", "demo@qq.com:50000")
    monkeypatch.setenv("AGENT_TOKEN_QUOTA_EXEMPT", "")
    from services import token_quota

    assert token_quota.limit_for_user(email="demo@qq.com") == 50000
    st = token_quota.status(2, email="demo@qq.com")
    assert st["limit"] == 50000
    assert st["remaining"] == 50000
