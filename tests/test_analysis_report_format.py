# -*- coding: utf-8 -*-
from vendor.analysis_report_format import (
    beautify_analysis_report,
    looks_like_analysis_report,
)


def test_looks_like_analysis_report():
    short = "总体评分 80\n" + ("x" * 50)
    assert not looks_like_analysis_report(short)
    long = (
        "## 1. 总体评分\n总分 72。\n\n## 2. 项目速览\nTripAgent…\n\n"
        "## 3. 能力雷达\n…\n\n## 6. 改进路线\n…"
        + ("细节。" * 120)
    )
    assert looks_like_analysis_report(long)


def test_expand_stuck_dim_scores_to_table():
    body = (
        "## 1. 总体评分\n"
        "总分 72。完成度 16架构合理性 14工程规范 12创新与亮点 16代码/文档质量 14。\n\n"
        "## 2. 项目速览\n"
        "这是一个演示项目。" + ("补充说明。" * 80)
    )
    out = beautify_analysis_report(body)
    assert "| 维度 | 得分 |" in out
    assert "| 完成度 | 16 |" in out
    assert "| 架构合理性 | 14 |" in out
    assert "完成度 16架构合理性" not in out


def _pad(s: str = "补充说明。", n: int = 90) -> str:
    return s * n


def test_jammed_scores_without_spaces():
    body = (
        "## 1. 总体评分\n"
        "完成度16架构合理性14工程规范12创新与亮点16代码/文档质量14\n\n"
        "## 2. 项目速览\n"
        "材料。" + _pad()
    )
    out = beautify_analysis_report(body)
    assert "| 完成度 | 16 |" in out
    assert "| 工程规范 | 12 |" in out


def test_heading_break_and_scores_json_table():
    body = (
        "前文结束。## 2. 项目速览\n内容。"
        + _pad()
        + '\n\n总体评分见上。\nSCORES_JSON: {"技术深度": 70, "工程规范": 65, "业务表达": 72, '
        '"创新亮点": 68, "文档完整度": 60, "可落地性": 55}\n'
        "## 6. 改进路线\n下一步。"
    )
    assert looks_like_analysis_report(body)
    out = beautify_analysis_report(body)
    assert "## 2. 项目速览" in out
    assert "\n#\n" not in out  # 勿把 ## 拆成孤立 #
    assert "### 六维能力得分" in out
    assert "| 技术深度 | 70 |" in out
    assert "SCORES_JSON:" in out


def test_idempotent():
    body = (
        "## 1. 总体评分\n\n"
        "| 维度 | 得分 |\n| --- | ---: |\n| 完成度 | 16 |\n"
        "| 架构合理性 | 14 |\n| 工程规范 | 12 |\n\n"
        "## 2. 项目速览\n"
        "材料。" + _pad()
    )
    once = beautify_analysis_report(body)
    twice = beautify_analysis_report(once)
    assert once.count("| 维度 | 得分 |") == twice.count("| 维度 | 得分 |")


def test_normalize_answer_applies_beautify():
    from services.kb_tutor import normalize_answer

    body = (
        "## 1. 总体评分\n"
        "总分 72。完成度 16架构合理性 14工程规范 12创新与亮点 16代码/文档质量 14。\n\n"
        "## 2. 项目速览\n"
        "材料。" + _pad()
    )
    out = normalize_answer(body)
    assert "| 完成度 | 16 |" in out
