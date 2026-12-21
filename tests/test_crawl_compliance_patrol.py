# -*- coding: utf-8 -*-
"""``scripts/check_crawl_compliance.py`` 的回归测试。

为什么需要
----------
合规审计（`docs/crawl_compliance_audit.md`）§4 P2-3 要求把 robots 校验
纳入**常态化检查**。巡检脚本本身如果不可靠，比没有更糟 —— 假阳性会让
团队习惯性忽略它的输出，真阳性也就跟着被忽略了。

本模块锁定三件事：

1. **去注释**：审计文档的整改说明里反复出现「已移除」的 URL
   （如 `infoq.cn/feed`）。若脚本把它们当活跃目标，就会常年报假阳性。
   `test_commented_url_is_not_collected` 守住这一点。
2. **例外必须精确到路径**：`export.arxiv.org` 的 robots 是整站
   `Disallow: /`，但官方 API 文档明示 `/api/query` 供程序调用。
   例外只能按路径前缀放行，**不允许 host 级放行** —— 否则等于给整站开口子。
3. **静态发现能识别出真实信源**：`AI_KB_SOURCES` / `_CN_FEEDS` 里的源
   必须被扫出来，否则新加源时巡检会「什么都没发现」而假装通过。
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture()
def patrol():
    import scripts.check_crawl_compliance as m

    importlib.reload(m)
    return m


# --------------------------------------------------------------------------- #
# 1) 去注释：审计文档提到的「已移除 URL」不得被当成活跃目标
# --------------------------------------------------------------------------- #
def test_commented_url_is_not_collected(patrol):
    """注释里的 URL 必须被剥离 —— 否则 audit 文档的整改说明会制造假阳性。"""
    src = (ROOT / "services" / "ai_kb_monitor.py").read_text(encoding="utf-8")
    assert "# 原 `https://www.infoq.cn/feed`" in src, (
        "前置条件变了：ai_kb_monitor.py 里不再有这条注释说明，请同步更新本测试"
    )
    urls = [r["url"] for r in patrol.collect_runtime_sources()]
    assert not any(u.endswith("infoq.cn/feed") for u in urls), (
        f"注释里的 infoq.cn/feed 被当成活跃信源收集了：{urls}"
    )


def test_strip_comments_removes_full_line_and_trailing(patrol):
    text = "x = 1  # https://a.example.com/x\n# https://b.example.com/y\ny = 2\n"
    out = patrol._strip_comments(text)
    assert "a.example.com" not in out
    assert "b.example.com" not in out
    assert "x = 1" in out and "y = 2" in out


def test_strip_comments_keeps_real_code_url(patrol):
    """真正的代码行不能被误删。"""
    text = 'url = "https://www.ithome.com/rss/"\n'
    out = patrol._strip_comments(text)
    assert "https://www.ithome.com/rss/" in out


# --------------------------------------------------------------------------- #
# 2) 例外机制：精确到路径，不允许 host 级放行
# --------------------------------------------------------------------------- #
def test_arxiv_exception_is_path_scoped(patrol):
    """arXiv 例外只对 /api/ 生效。"""
    assert patrol._exception_for("export.arxiv.org", "/api/query?x=1") is not None


def test_arxiv_exception_does_not_cover_site_root(patrol):
    """整站根路径不在例外内 —— 防止例外被写成 host 级开口子。"""
    assert patrol._exception_for("export.arxiv.org", "/") is None
    assert patrol._exception_for("export.arxiv.org", "/abs/2410.00001") is None


def test_exception_unlisted_host_is_none(patrol):
    assert patrol._exception_for("example.org", "/api/x") is None


def test_every_exception_has_basis(patrol):
    """每条例外都必须写出官方依据 —— 无依据的例外不允许存在。"""
    for ex in patrol.DOCUMENTED_EXCEPTIONS:
        assert ex.get("basis", "").strip(), f"例外缺 basis: {ex}"
        assert ex.get("path_prefix", "").startswith("/"), (
            f"例外的 path_prefix 必须是路径（不能是 host 级）: {ex}"
        )


# --------------------------------------------------------------------------- #
# 3) 静态发现：真实信源必须出现在收集结果里
# --------------------------------------------------------------------------- #
def test_runtime_sources_include_known_feeds(patrol):
    urls = " ".join(r["url"] for r in patrol.collect_runtime_sources())
    assert "qbitai.com/feed" in urls
    assert "ithome.com/rss" in urls, "IT之家（2026-10-12 新增）未被收集到"
    assert "aiera.com.cn/feed" in urls, "新智元官网（2026-10-12 新增）未被收集到"
    assert "infoq.cn/sitemap/sitemap.xml" in urls, "InfoQ 的合规替代路径未被收集到"


def test_is_relevant_filters_non_crawl_hosts(patrol):
    assert not patrol._is_relevant("www.w3.org")
    assert not patrol._is_relevant("fonts.googleapis.com")
    assert not patrol._is_relevant("127.0.0.1")
    assert not patrol._is_relevant("127.0.0.1:5500")
    assert not patrol._is_relevant("example.com")
    assert not patrol._is_relevant("host:port")
    assert patrol._is_relevant("www.ithome.com")


def test_deny_hosts_contains_known_bad_domain(patrol):
    """曾被判定内容违规的域名必须在拒绝名单里，防止有人重新加回来。"""
    assert "aizhijia.net" in patrol.DENY_HOSTS


def test_real_fetch_paths_use_api_endpoints(patrol):
    """必须按真实抓取路径判定，而不是 host 根路径。"""
    assert patrol._REAL_FETCH_PATHS["export.arxiv.org"].startswith("/api/")
    assert patrol._REAL_FETCH_PATHS["hn.algolia.com"].startswith("/api/")


# --------------------------------------------------------------------------- #
# 4) 端到端：离线模式必须能跑通并返回 0
# --------------------------------------------------------------------------- #
def test_offline_run_exits_zero(patrol, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["check_crawl_compliance.py", "--offline"])
    assert patrol.main() == 0
    out = capsys.readouterr().out
    assert "静态发现" in out
    assert "已登记状态核对" in out


def test_deny_host_is_reported_as_violation(patrol):
    """拒绝名单里的 host 必须被判为违规（离线也要拦）。"""
    results = patrol.check_hosts([("aizhijia.net", "/")])
    assert results and results[0]["allowed"] is False


def test_local_host_is_skipped(patrol):
    results = patrol.check_hosts([("127.0.0.1", "/")])
    assert results and results[0]["allowed"] is True
