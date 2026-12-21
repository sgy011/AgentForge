# -*- coding: utf-8 -*-
"""``core/crawl_robots.py`` 的回归测试。

为什么需要
----------
合规审计（`docs/crawl_compliance_audit.md`）暴露出项目里 robots 校验
「有的模块有、有的模块没有」的口径分裂，并发现 ``https://www.infoq.cn/feed``
被站点 ``Disallow: /feed/`` 明确禁止却仍在被抓。

更隐蔽的一点：``urllib.robotparser`` 走**前缀匹配**，``Disallow: /feed/``
**匹配不到裸路径 ``/feed``**（实测确认）。如果只依赖它，这个违规会被
永久漏掉。因此本模块必须锁定「目录级父路径回溯」这个补丁的行为，
否则以后有人「简化」掉它，违规会静默回归。
"""

from __future__ import annotations

import sys
import urllib.robotparser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def cr():
    import importlib

    import core.crawl_robots as mod

    importlib.reload(mod)
    mod.clear_cache()
    return mod


def _fake_parser(disallows: list[str]) -> urllib.robotparser.RobotFileParser:
    rp = urllib.robotparser.RobotFileParser()
    rp.parse(["User-agent: *"] + [f"Disallow: {d}" for d in disallows])
    return rp


# --------------------------------------------------------------------------
# 1) 目录级回溯：这是本模块存在的最重要理由
# --------------------------------------------------------------------------
def test_robotparser_prefix_gap_is_real():
    """先证明「上游确实有缺口」，避免后人误以为回溯是多余的。"""
    rp = _fake_parser(["/feed/"])
    assert rp.can_fetch("*", "https://example.com/feed") is True  # 缺口
    assert rp.can_fetch("*", "https://example.com/feed/") is False
    assert rp.can_fetch("*", "https://example.com/feed/x") is False


def test_dir_level_backtrace_blocks_bare_path(cr):
    """``Disallow: /feed/`` 必须能拦住裸路径 ``/feed``（回溯补丁）。"""
    rp = _fake_parser(["/feed/"])
    parsed = cr.urlparse("https://www.infoq.cn/feed")
    assert cr._dir_level_denied(rp, "*", parsed) is True


def test_dir_level_backtrace_allows_sibling(cr):
    """不能误伤：``/sitemap/...`` 与 ``/feed`` 同级无关，必须放行。"""
    rp = _fake_parser(["/feed/"])
    parsed = cr.urlparse("https://www.infoq.cn/sitemap/sitemap.xml")
    assert cr._dir_level_denied(rp, "*", parsed) is False


def test_dir_level_backtrace_root_path_safe(cr):
    """根路径不做回溯，避免整站误杀。"""
    rp = _fake_parser(["/feed/"])
    parsed = cr.urlparse("https://example.com/")
    assert cr._dir_level_denied(rp, "*", parsed) is False


def test_dir_level_backtrace_deep_nested(cr):
    """深层路径逐级回溯：``/a/b/c/d`` 命中 ``/a/b/`` 也要拦。"""
    rp = _fake_parser(["/a/b/"])
    parsed = cr.urlparse("https://example.com/a/b/c/d")
    assert cr._dir_level_denied(rp, "*", parsed) is True


# --------------------------------------------------------------------------
# 2) 参数校验与白名单
# --------------------------------------------------------------------------
def test_rejects_non_http_scheme(cr):
    ok, reason = cr.robots_allows("ftp://example.com/x")
    assert ok is False
    assert "http" in reason


def test_rejects_relative_url(cr):
    ok, _ = cr.robots_allows("/feed")
    assert ok is False


def test_allow_hosts_whitelist(cr):
    ok, reason = cr.robots_allows("https://evil.com/x", allow_hosts=("good.com",))
    assert ok is False
    assert "允许列表" in reason


def test_deny_paths_hardcoded(cr):
    ok, reason = cr.robots_allows(
        "https://www.tmtpost.com/search?q=x", deny_paths=("/search",)
    )
    assert ok is False
    assert "禁止路径" in reason


# --------------------------------------------------------------------------
# 3) 全局开关
# --------------------------------------------------------------------------
def test_enforce_can_be_disabled(cr, monkeypatch):
    monkeypatch.setenv("CRAWL_ROBOTS_ENFORCE", "0")
    ok, reason = cr.robots_allows("https://www.infoq.cn/feed")
    assert ok is True
    assert "已全局关闭" in reason


def test_enforce_default_on(cr, monkeypatch):
    monkeypatch.delenv("CRAWL_ROBOTS_ENFORCE", raising=False)
    assert cr.enforce_enabled() is True


# --------------------------------------------------------------------------
# 4) 缓存行为
# --------------------------------------------------------------------------
def test_clear_cache_empties(cr):
    cr._cache["example.com"] = (0.0, None)
    cr.clear_cache()
    assert cr._cache == {}


# --------------------------------------------------------------------------
# 5) 真实站点契约（联网，失败则跳过）
# --------------------------------------------------------------------------
@pytest.mark.parametrize(
    "url,expect_allow",
    [
        ("https://www.infoq.cn/feed", False),           # 核心违规项，必须 DENY
        ("https://www.infoq.cn/sitemap/sitemap.xml", True),
        ("https://www.qbitai.com/feed", True),
        ("https://www.tmtpost.com/nictation/5535986", True),
    ],
)
def test_real_sites(cr, url, expect_allow):
    try:
        ok, _ = cr.robots_allows(url)
    except Exception as e:  # 无网络环境
        pytest.skip(f"network unavailable: {e}")
    assert ok is expect_allow, f"{url} 期望 allow={expect_allow}，实际 {ok}"
