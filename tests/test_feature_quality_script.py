# -*- coding: utf-8 -*-
"""非文档功能质量检测脚本（scripts/qa_agent_feature_quality.py）的回归测试。

为什么需要
----------
这个脚本是**判读工具**：它的判定口径错了，就会给出虚假的「全绿」或
虚假的「全红」。上一轮（文档链路的 qa_agent_fill_quality.py）已经因为
自写版式指纹、保真率口径等问题连续误判。因此这里把它的**判据**单独锁定，
避免以后改脚本时把口径改坏。

锁定的口径：
1. 占位符识别不能「裸匹配 xxx 子串」——会把含 xxxx 的正常文本误杀；
  但整串重复填充（xxx / ....）必须能识别。
2. 内容字段查找要能穿透嵌套 dict。
3. 错误路径必须走 ``registry.call``（生产路径）——registry 会把所有异常
   包成 ``{"ok": false, "error": ...}``，直接调 handler 会误判成崩溃。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="module")
def qa():
    """导入检测脚本模块（它会自建临时工作区，不影响真实 workspace）。"""
    import importlib

    return importlib.import_module("scripts.qa_agent_feature_quality")


# --------------------------------------------------------------------------
# 1) 占位符识别口径
# --------------------------------------------------------------------------
def test_placeholder_detects_repeat_fill(qa):
    assert qa._is_placeholder("xxxxxx")
    assert qa._is_placeholder("........")
    assert qa._is_placeholder("_________")
    assert qa._is_placeholder("")


def test_placeholder_does_not_kill_normal_text_with_x(qa):
    """含 "xxxx" 的**正常长文本**不得被判占位符（曾误杀探针串）。"""
    probe = "AgentForge 质量检测探针 " + "x" * 40
    assert qa._is_placeholder(probe) is False
    assert qa._is_placeholder("模型在测试集上的准确率达到 94.6%") is False


def test_placeholder_detects_keywords(qa):
    assert qa._is_placeholder("TODO: 补充")
    assert qa._is_placeholder("占位内容")


# --------------------------------------------------------------------------
# 2) 内容字段查找
# --------------------------------------------------------------------------
def test_find_first_scans_nested_dict(qa):
    payload = {"ok": True, "data": {"meta": {"items": [1, 2, 3]}}}
    found = qa._find_first(payload, ("items", "articles"))
    assert found is not None
    assert found[0] == "items"
    assert found[1] == [1, 2, 3]


def test_find_first_prefers_top_level(qa):
    payload = {"items": ["a"], "data": {"items": ["b"]}}
    assert qa._find_first(payload, ("items",))[1] == ["a"]


def test_blob_len_semantics(qa):
    assert qa._blob_len("") == 0
    assert qa._blob_len("abc") == 3
    assert qa._blob_len([]) == 0
    assert qa._blob_len([1, 2]) == 2
    assert qa._blob_len({"a": 1}) == 1


# --------------------------------------------------------------------------
# 3) 错误路径必须走 registry（生产路径）→ 结构化错误
# --------------------------------------------------------------------------
def test_registry_call_wraps_handler_exception():
    """非法入参经 registry 必须变成 {ok:false,error}，而不是抛出去。"""
    from core.registry import registry
    from tools import register_all_tools

    register_all_tools()
    # process_text 对非法 mode 会 raise ValueError
    raw = registry.call("process_text", {"text": "正文", "mode": "不存在的模式"})
    payload = json.loads(raw)
    assert payload.get("ok") is False
    assert payload.get("error")


def test_registry_call_unknown_tool_is_structured():
    from core.registry import registry
    from tools import register_all_tools

    register_all_tools()
    payload = json.loads(registry.call("this_tool_does_not_exist", {}))
    assert payload.get("ok") is False
    assert "未知工具" in (payload.get("error") or "")


def test_negative_cases_use_registry_path(qa):
    """检测脚本里的错误路径用例必须经过 registry（否则会误报崩溃）。"""
    cases = {c.name: c for c in qa._case_negative()}
    assert cases, "错误路径用例不应为空"
    for c in cases.values():
        assert c.negative is True
    # 直接跑一个：空问题应得到结构化错误
    rep = qa.run_case(cases["neg_tutor_empty"], offline=True)
    assert rep.called is True
    assert not any(d.level == "P0" for d in rep.defects), [
        f"{d.kind}: {d.detail}" for d in rep.defects if d.level == "P0"
    ]


# --------------------------------------------------------------------------
# 4) 语义校验器
# --------------------------------------------------------------------------
def test_verify_news_rejects_empty(qa):
    ok, _ = qa._verify_news({"ok": True, "items": []})
    assert ok is False


def test_verify_news_accepts_valid(qa):
    ok, _ = qa._verify_news(
        {"ok": True, "items": [{"title": "标题", "url": "https://example.com/a"}]}
    )
    assert ok is True


def test_verify_news_rejects_missing_url(qa):
    ok, msg = qa._verify_news({"ok": True, "items": [{"title": "标题", "url": ""}]})
    assert ok is False
    assert "URL" in msg


def test_verify_kb_monitor_flags_silent_failure(qa):
    ok, _ = qa._verify_kb_monitor({"ok": True, "ingested": 0, "skipped": 0})
    assert ok is False


def test_verify_kb_monitor_accepts_progress(qa):
    assert qa._verify_kb_monitor({"ok": True, "ingested": 3, "skipped": 0})[0] is True
    assert qa._verify_kb_monitor({"ok": True, "ingested": 0, "skipped": 2})[0] is True


def test_verify_tutor_rejects_short_answer(qa):
    ok, _ = qa._verify_tutor({"ok": True, "answer": "短"})
    assert ok is False


def test_verify_tutor_flags_sources_mismatch(qa):
    """命中知识库却拿不出 sources —— 本意走的是「引用缺失」分支。

    注意：answer 必须是**正常长文本**。若用 "x"*100 会先被
    ``_is_placeholder`` 的「整串重复填充」判据拦下，返回占位符结论，
    测不到 sources 分支（这正是本测试首版失败的原因）。
    """
    ok, msg = qa._verify_tutor(
        {
            "ok": True,
            "answer": "注意力机制是一种按相关性分配权重的方法，可以让模型聚焦关键信息。" * 6,
            "kb_hit_count": 3,
            "sources": [],
        }
    )
    assert ok is False
    assert "sources" in msg
    assert "占位" not in msg


# --------------------------------------------------------------------------
# 5) 工作区隔离（安全红线）
# --------------------------------------------------------------------------
def test_workspace_is_isolated_from_real_repo(qa):
    """检测脚本必须把 AGENT_WORKSPACE 指向临时目录，绝不碰真实 workspace。"""
    import os

    ws = Path(os.environ["AGENT_WORKSPACE"]).resolve()
    real = (ROOT / "workspace").resolve()
    assert ws != real
    assert "toolstack_feature_qa_" in ws.name
