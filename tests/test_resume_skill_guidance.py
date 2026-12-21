# -*- coding: utf-8 -*-
"""简历技能指引：JD 分离与提示词要点。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_split_jd_after_separator():
    from vendor.resume_skill_guidance import split_resume_and_jd

    mat = (
        "张三\n求职意向：后端\n项目经历：做过 FastAPI\n"
        "\n---\n\n"
        "职位描述\n岗位要求：精通 Python、FastAPI，熟悉 LLM Agent\n"
        "职责：负责接口开发与性能优化"
    )
    resume, jd, role = split_resume_and_jd(mat, "")
    assert "张三" in resume
    assert "FastAPI" in resume
    assert "岗位要求" in jd or "职位描述" in jd
    assert "LLM" in jd


def test_split_jd_before_separator():
    from vendor.resume_skill_guidance import split_resume_and_jd

    mat = (
        "职位描述\n任职要求：3 年 Java 经验，熟悉 Spring Cloud\n"
        "\n---\n\n"
        "个人信息\n姓名：李四\n教育经历\n某某大学"
    )
    resume, jd, role = split_resume_and_jd(mat, "")
    assert "李四" in resume
    assert "Java" in jd
    assert "Spring" in jd


def test_split_jd_from_instructions():
    from vendor.resume_skill_guidance import build_resume_user_addon, split_resume_and_jd

    resume_text = "王五\n项目：电商后台\n技能：Python"
    jd = "目标岗位：Python 后端\n岗位职责：开发微服务\n任职要求：熟悉 Django 与 Redis"
    body, jd_out, role = split_resume_and_jd(resume_text, jd)
    assert "王五" in body
    assert "Django" in jd_out
    assert role == "Python 后端" or "Python" in (role or jd_out)
    addon = build_resume_user_addon(jd=jd_out, target_role=role)
    assert "【职位描述 JD】" in addon
    assert "勿虚构" in addon


def test_short_role_hint():
    from vendor.resume_skill_guidance import split_resume_and_jd

    body, jd, role = split_resume_and_jd("简历正文若干字" * 5, "优化成 Java 后端")
    assert not jd
    assert "Java" in role


def test_prompts_contain_skill_phrases():
    from vendor import ai_analysis_prompts as p

    assert "内容质量" in p.RESUME_ANALYSIS_SYSTEM
    assert "ATS" in p.RESUME_ANALYSIS_SYSTEM
    assert "jd_match" in p.RESUME_ANALYSIS_SYSTEM
    assert "不虚构" in p.RESUME_ANALYSIS_SYSTEM or "勿编造" in p.RESUME_ANALYSIS_SYSTEM
    assert "面试预判" in p.RESUME_ANALYSIS_SYSTEM
    assert "岗位定制" in p.RESUME_REWRITE_SYSTEM or "JD" in p.RESUME_REWRITE_SYSTEM
    assert "面试预判" in p.RESUME_REWRITE_SYSTEM
    assert "强动词" in p.RESUME_REWRITE_INPLACE_REQUEST
    assert "职位描述 JD" in p.RESUME_REWRITE_INPLACE_REQUEST
    assert "面试预判" in p.RESUME_REWRITE_INPLACE_REQUEST


def test_resume_review_prompt_has_rich_interview_forecast():
    import tools.research as research

    src = Path(research.__file__).read_text(encoding="utf-8")
    assert "面试预判" in src
    assert "升级追问" in src
    assert "作答要点" in src


def test_research_resume_review_prompt_has_five_dim():
    import tools.research as research

    src = Path(research.__file__).read_text(encoding="utf-8")
    assert "内容质量(0–30)" in src or "内容质量" in src
    assert "岗位匹配" in src
    assert "split_resume_and_jd" in src
