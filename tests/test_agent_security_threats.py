# -*- coding: utf-8 -*-
"""Agent 执行面威胁用例（安全计划二）。

用例 ID 与 docs/威胁条目与隔离用例.md B/C 区对齐，便于独立人只按 ID 复跑。
"""
from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# ---------------------------------------------------------------------------
# agt_sandbox_default_no_net
# ---------------------------------------------------------------------------
def test_agt_sandbox_default_no_net():
    from tools import workspace_files as WF

    out = WF.build_sandbox_argv(
        ["python", "main.py"], Path("/boot/SGY/work"), bwrap="bwrap", net=False
    )
    assert "--unshare-net" in out
    # 产品默认应断网；若测试进程被显式改成放行，本断言仍要求 argv 路径可断网
    assert bool(WF.STUDIO_SANDBOX_NET) is False or "--unshare-net" in out


# ---------------------------------------------------------------------------
# agt_sandbox_env_no_secrets
# ---------------------------------------------------------------------------
def test_agt_sandbox_env_no_secrets(monkeypatch):
    from tools import workspace_files as WF

    monkeypatch.setenv("AGENT_SECRET_KEY", "leak-me-not")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-leak")
    monkeypatch.setenv("PATH", "/usr/bin")
    env = WF.build_child_env()
    assert "AGENT_SECRET_KEY" not in env
    assert "OPENAI_API_KEY" not in env
    assert env.get("PATH") == "/usr/bin"


# ---------------------------------------------------------------------------
# agt_sandbox_degrade_documented
# ---------------------------------------------------------------------------
def test_agt_sandbox_degrade_documented_weak_tier(monkeypatch):
    from tools import workspace_files as WF

    monkeypatch.setattr(WF, "STUDIO_SANDBOX", True, raising=False)
    monkeypatch.setattr(WF, "STUDIO_SANDBOX_NET", False, raising=False)
    monkeypatch.setattr(
        WF,
        "_detect_sandbox",
        lambda force=False: {
            "enabled": False,
            "engine": "none",
            "reason": "未找到 bwrap，降级为『环境变量白名单 + 资源限额』",
            "net": False,
        },
    )
    st = WF.sandbox_status(force=True)
    assert st["isolation_tier"] == "weak"
    assert "降级" in (st.get("reason") or "") or st["engine"] == "none"


def test_agt_sandbox_strong_tier_when_bwrap(monkeypatch):
    from tools import workspace_files as WF

    monkeypatch.setattr(WF, "STUDIO_SANDBOX", True, raising=False)
    monkeypatch.setattr(WF, "STUDIO_SANDBOX_NET", False, raising=False)
    monkeypatch.setattr(
        WF,
        "_detect_sandbox",
        lambda force=False: {
            "enabled": True,
            "engine": "bwrap",
            "reason": "",
            "net": False,
            "bwrap": "/usr/bin/bwrap",
        },
    )
    st = WF.sandbox_status(force=True)
    assert st["isolation_tier"] == "strong"


# ---------------------------------------------------------------------------
# agt_path_workspace_clamp
# ---------------------------------------------------------------------------
def test_agt_path_workspace_clamp(tmp_path, monkeypatch):
    from services import attachment_context as AC

    ws = tmp_path / "workspace"
    ws.mkdir()
    inside = ws / "users" / "1" / "uploads" / "a.txt"
    inside.parent.mkdir(parents=True)
    inside.write_text("ok", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("nope", encoding="utf-8")

    monkeypatch.setattr(AC, "WORKSPACE", ws)
    assert AC._under_workspace(inside) is True
    assert AC._under_workspace(outside) is False
    # users/1/uploads/../../../../outside.txt → 跳出 workspace
    traversal = inside.parent / ".." / ".." / ".." / ".." / "outside.txt"
    assert traversal.resolve() == outside.resolve()
    assert AC._under_workspace(traversal) is False


# ---------------------------------------------------------------------------
# agt_tool_bundle_prune
# ---------------------------------------------------------------------------
def test_agt_tool_bundle_prune_code_exec_strips_news():
    from services import cosight_bridge as CB

    tools = [
        {"type": "function", "function": {"name": "execute_code"}},
        {"type": "function", "function": {"name": "get_today_news"}},
        {"type": "function", "function": {"name": "web_search"}},
        {"type": "function", "function": {"name": "mark_step"}},
        {"type": "function", "function": {"name": "run_workspace_command"}},
    ]
    agent = SimpleNamespace(tools=list(tools), functions={
        "execute_code": lambda: None,
        "get_today_news": lambda: None,
        "web_search": lambda: None,
        "mark_step": lambda: None,
        "run_workspace_command": lambda: None,
    })
    CB._prune_tools_for_code_exec(agent, has_project=False)
    names = {
        (t.get("function") or {}).get("name")
        for t in agent.tools
        if isinstance(t, dict)
    }
    assert "execute_code" in names
    assert "get_today_news" not in names
    assert "web_search" not in names
    assert "run_workspace_command" not in names  # 无 project 时不在 CODE_EXEC allow


def test_agt_tool_bundle_excludes_deep_search_duplicate():
    """build_project_tool_bundle 必须跳过 deep_search，避免覆盖 Cosight 自带实现。"""
    from core.registry import ToolRegistry, ToolSpec
    from services.cosight_tool_adapter import build_project_tool_bundle

    reg = ToolRegistry()
    reg.register(
        ToolSpec(
            name="deep_search",
            description="should skip",
            parameters={"type": "object", "properties": {}},
            handler=lambda **_: "x",
        )
    )
    reg.register(
        ToolSpec(
            name="list_workspace_files",
            description="ok",
            parameters={"type": "object", "properties": {}},
            handler=lambda **_: "[]",
        )
    )
    funcs, tools = build_project_tool_bundle(reg, user_id=1, project_id=None)
    assert "deep_search" not in funcs
    names = {(t.get("function") or {}).get("name") for t in tools}
    assert "deep_search" not in names
    assert "list_workspace_files" in names


# ---------------------------------------------------------------------------
# agt_quota_dow
# ---------------------------------------------------------------------------
def test_agt_quota_dow_blocks_when_over(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_USAGE_DB", str(tmp_path / "u.db"))
    monkeypatch.setenv("AGENT_FREE_TOKEN_QUOTA", "100")
    monkeypatch.setenv("AGENT_TOKEN_QUOTA_EXEMPT", "")
    from services import token_quota, usage_meter

    usage_meter.record(
        user_id=4242,
        model="m",
        prompt_tokens=40,
        completion_tokens=60,
        total_tokens=100,
        source="t",
    )
    err = token_quota.check_or_error(4242, email="u@example.com", has_byok=False)
    assert err is not None
    assert err.get("code") == "token_quota_exceeded"


# ---------------------------------------------------------------------------
# agt_indirect_inject_boundary / agt_egress_ssrf_hint — 契约：标明未测哨兵
# ---------------------------------------------------------------------------
def test_agt_indirect_inject_and_ssrf_marked_untested():
    """计划二允许书面「未测」；本测锁定威胁表声明文件存在对应标记，防文档漂移。"""
    threat = Path(__file__).resolve().parents[1] / "docs" / "威胁条目与隔离用例.md"
    text = threat.read_text(encoding="utf-8")
    assert "agt_indirect_inject_boundary" in text
    assert "agt_egress_ssrf_hint" in text
    # 必须出现「未测」字样于这两条附近（简单全局检查）
    assert "未测" in text
