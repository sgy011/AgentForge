# -*- coding: utf-8 -*-
"""面试/答辩技能指引：模式推断与提示词要点。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_detect_mode_from_tag_and_hint():
    from vendor.interview_skill_guidance import detect_mode

    assert detect_mode("【模拟答辩】\n材料", explicit="") == "defense"
    assert detect_mode("【模拟面试】\n材料", explicit="") == "interview"
    assert detect_mode("", explicit="defense") == "defense"
    assert detect_mode("", explicit="模拟答辩") == "defense"
    assert detect_mode("", explicit="模拟面试") == "interview"


def test_questions_system_mode_mix():
    from vendor.interview_skill_guidance import build_questions_system

    d = build_questions_system(mode="defense", n=8)
    assert "恰好 8 道" in d
    assert "弱点" in d or "选型" in d
    assert "session_title" in d
    i = build_questions_system(mode="interview", n=5)
    assert "恰好 5 道" in i
    assert "工程落地" in i or "实现细节" in i


def test_report_addon_differs_by_mode():
    from vendor.interview_skill_guidance import build_report_user_addon

    d = build_report_user_addon(mode="defense")
    i = build_report_user_addon(mode="interview")
    assert "Top 暴露点" in d or "暴露" in d
    assert "招聘倾向" in i or "下一轮" in i
    assert "专业知识" in d and "专业知识" in i


def test_prompts_and_research_wired():
    from vendor import ai_analysis_prompts as p

    assert "弱点" in p.INTERVIEW_QUESTIONS_SYSTEM or "工程落地" in p.INTERVIEW_QUESTIONS_SYSTEM
    assert "放水" in p.INTERVIEW_TURN_SYSTEM or "过声称" in p.INTERVIEW_TURN_SYSTEM
    assert "Top 暴露点" in p.INTERVIEW_REPORT_STYLE_DEFENSE
    src = Path(ROOT / "tools" / "research.py").read_text(encoding="utf-8")
    assert "interview_skill_guidance" in src
    assert "build_questions_system" in src
    app = Path(ROOT / "app.py").read_text(encoding="utf-8")
    assert "build_turn_system_addon" in app
    assert "build_report_user_addon" in app
