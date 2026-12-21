# -*- coding: utf-8 -*-
"""项目分析技能指引：结构与雷达键一致性。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_build_project_system_has_eight_sections_and_radar():
    from vendor.project_skill_guidance import RADAR_KEYS, build_project_system

    s = build_project_system()
    for i in range(1, 9):
        assert f"## {i}." in s
    assert "SCORES_JSON" in s
    for k in RADAR_KEYS:
        assert k in s
    assert "证据优先" in s or "材料未体现" in s
    assert "Idea" in s and "MVP" in s
    assert "中文全称" in s or "白话" in s
    assert "阶段速查" in s
    assert "最小可用" in s


def test_radar_keys_match_profile_radar():
    from services.profile_radar import RADAR_DIMENSIONS
    from vendor.project_skill_guidance import RADAR_KEYS

    assert tuple(RADAR_KEYS) == tuple(RADAR_DIMENSIONS)


def test_focus_split_and_addon():
    from vendor.project_skill_guidance import (
        build_project_user_addon,
        split_material_and_focus,
    )

    body, focus = split_material_and_focus(
        "项目源码若干……", "请重点关注安全与测试"
    )
    assert "源码" in body or "项目" in body
    assert "安全" in focus
    addon = build_project_user_addon(focus=focus, title_hint="演示系统")
    assert "额外关注" in addon
    assert "演示系统" in addon


def test_research_wired_to_project_guidance():
    src = Path(ROOT / "tools" / "research.py").read_text(encoding="utf-8")
    assert "project_skill_guidance" in src
    assert "build_project_system" in src
    from vendor import ai_analysis_prompts as p

    assert "证据优先" in p.PROJECT_ANALYSIS_SYSTEM or "材料未体现" in p.PROJECT_ANALYSIS_SYSTEM
    assert "stage" in p.PROJECT_ANALYSIS_SYSTEM
