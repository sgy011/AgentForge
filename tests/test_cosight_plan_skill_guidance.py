# -*- coding: utf-8 -*-
"""多智能体规划技能包：路由 / 反空转 / 写代码规范 / 扫描可多步。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_plan_skill_core_sections():
    from vendor.cosight_plan_skill_guidance import (
        build_plan_skill_addon,
        plan_skill_summary_for_tests,
    )

    s = plan_skill_summary_for_tests()
    assert s["has_anti_idle"]
    assert s["has_routing"]
    assert s["has_code"]
    assert s["has_scan"]
    assert s["allows_multi_step"]

    addon = build_plan_skill_addon(is_scan=True)
    assert "scan_document" in addon
    assert "反空转" in addon or "禁止" in addon
    assert "沙箱" in addon
    assert "2～3" in addon or "1～3" in addon


def test_scan_guidance_allows_multi_step_not_hard_one():
    from vendor.cosight_plan_skill_guidance import build_scan_guidance

    g = build_scan_guidance()
    assert "scan_document" in g
    assert "只允许 1 步" not in g
    assert "禁止" in g and ("execute_code" in g or "空转" in g)


def test_bridge_scan_format_uses_skill():
    from services import cosight_bridge as B

    fmt = B._scan_tool_format()
    assert "scan_document" in fmt
    assert "只允许 1 步" not in fmt
    # 规划技能应注入到非 analyze-only 路径的拼装逻辑中
    assert hasattr(B, "_scan_tool_format")


def test_orchestrate_preamble_mentions_quality():
    from vendor.cosight_plan_skill_guidance import build_general_orchestrate_preamble

    p = build_general_orchestrate_preamble()
    assert "质量优先" in p or "规划技能" in p


def test_news_project_survey_guidance_uses_dynamics_and_projects():
    from vendor.cosight_plan_skill_guidance import build_plan_skill_addon

    addon = build_plan_skill_addon(is_news_project_survey=True)
    assert "近期动态" in addon or "动态" in addon
    assert "相关项目" in addon or "项目" in addon
    assert "产业落地" in addon  # 出现在禁止项里
    assert "禁止" in addon
    # 不应再叠新闻简报「只 1 步」
    assert "只 1 步、只调 get_today_news" not in addon


def test_bridge_detects_ai_news_project_survey():
    from services import cosight_bridge as B

    q = "帮我调查一下最近有关人工智能的新闻或者项目输出一份调查报告"
    assert B._is_ai_news_project_survey_question(q) is True
    assert B._is_news_briefing_question(q) is False
    assert B._is_ai_news_project_survey_question("今天的 AI 新闻简报") is False


def test_code_exec_guidance_and_detect():
    from vendor.cosight_plan_skill_guidance import build_plan_skill_addon
    from services import cosight_bridge as B

    addon = build_plan_skill_addon(is_code_exec=True)
    assert "execute_code" in addon
    assert "不依赖创作空间" in addon or "与创作空间无关" in addon
    assert "禁止声称" in addon

    probe = (
        "平台没有现成工具。请你必须调用代码执行能力：用 Python 生成文件 sandbox_probe.txt"
    )
    assert B._is_code_exec_question(probe) is True
    assert B._is_code_exec_question("帮我获取今天的 AI 新闻") is False


def test_strip_studio_tools_and_code_exec_prune():
    from services import cosight_bridge as B

    class Ag:
        def __init__(self):
            self.tools = [
                {"type": "function", "function": {"name": n}}
                for n in (
                    "execute_code",
                    "write_workspace_file",
                    "run_workspace_command",
                    "get_today_news",
                    "mark_step",
                )
            ]
            self.functions = {
                "execute_code": lambda **k: "ok",
                "write_workspace_file": lambda **k: "no",
                "run_workspace_command": lambda **k: "no",
                "get_today_news": lambda **k: "n",
                "mark_step": lambda **k: "m",
            }

    ag = Ag()
    B._strip_studio_tools_without_project(ag)
    names = {(t.get("function") or {}).get("name") for t in ag.tools}
    assert "write_workspace_file" not in names
    assert "run_workspace_command" not in names
    assert "execute_code" in names

    ag2 = Ag()
    B._prune_tools_for_code_exec(ag2, has_project=False)
    names2 = {(t.get("function") or {}).get("name") for t in ag2.tools}
    assert "execute_code" in names2
    assert "mark_step" in names2
    assert "get_today_news" not in names2
    assert "run_workspace_command" not in names2
