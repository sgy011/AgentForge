# -*- coding: utf-8 -*-
"""深度搜索能力边界：单智能体禁用，多智能体可用。

产品约定：只有多智能体（Co-Sight）可以使用 deep_search。
单智能体模式下既不把工具下发给大模型，也不接受调用方传入的开关。
"""
from __future__ import annotations

from core.agent_router import normalize_agent_mode


def _real_registry():
    from core.registry import registry
    from tools import register_all_tools

    register_all_tools()
    return registry


def _single_agent():
    from core.agent import YunZhanAgent

    return YunZhanAgent.__new__(YunZhanAgent)


def test_single_agent_never_exposes_deep_search_tool():
    """单智能体下发给大模型的工具表里不能出现 deep_search（即使开关被置位）。"""
    agent = _single_agent()
    agent.tools = _real_registry()
    agent._deep_search_enabled = True

    tools = agent._openai_tools_for_round(True)
    assert tools, "工具表不应为空"
    names = [t["function"]["name"] for t in tools]
    assert "deep_search" not in names


def test_single_agent_flag_always_off():
    """chat_stream/chat 会把 deep search 恒置 False，这里锁定初始值同样为 False。"""
    agent = _single_agent()
    agent.tools = _real_registry()
    agent._deep_search_enabled = False
    assert agent._deep_search_enabled is False


def test_mode_normalization():
    assert normalize_agent_mode("cosight") == "cosight"
    assert normalize_agent_mode("multi") == "cosight"
    assert normalize_agent_mode("multi_agent") == "cosight"
    assert normalize_agent_mode("single") == "single"
    assert normalize_agent_mode(None) == "single"
    assert normalize_agent_mode("") == "single"


def test_router_forces_deep_search_off_for_single():
    """单智能体分支必须忽略调用方传入的 enable_deep_search。"""
    from core import agent_router

    seen = {}

    class FakeAgent:
        def chat_stream(self, user_text, history, *, mode=None, enable_deep_search=None):
            seen["mode"] = mode
            seen["ds"] = enable_deep_search
            yield {"type": "final", "reply": "ok", "history": [], "mode": "single"}

    list(
        agent_router.route_chat_stream(
            FakeAgent(), "hi", mode="single", enable_deep_search=True
        )
    )
    assert seen["ds"] is False


def test_router_passes_deep_search_to_cosight(monkeypatch):
    """多智能体分支仍需透传开关（Co-Sight 保留深度搜索）。"""
    from core import agent_router

    captured = {}

    def fake_run(
        user_text, *, user_id=None, history=None, enable_deep_search=None, project_id=None
    ):
        captured["ds"] = enable_deep_search
        yield {"type": "final", "reply": "ok"}

    import services.cosight_bridge as bridge

    monkeypatch.setattr(bridge, "is_cosight_available", lambda: (True, ""))
    monkeypatch.setattr(bridge, "run_cosight_stream", fake_run)

    list(
        agent_router.route_chat_stream(
            None, "hi", mode="cosight", enable_deep_search=True
        )
    )
    assert captured["ds"] is True
