# -*- coding: utf-8 -*-
from services.analyze_chat_summary import build_analyze_chat_reply


def test_project_reply_is_short_with_docx():
    report = (
        "## 1. 总体评分\n\n"
        "- 总分：72 / 100\n\n"
        "| 类别 | 得分 | 要点 |\n"
        "| --- | --- | --- |\n"
        "| 完成度 | 17/20 | 主链路可用 |\n"
        "| 架构合理性 | 16/20 | 六层分层 |\n\n"
        "## 4. 亮点\n\n"
        "- 网关与工具分层清晰\n"
        "- ContextVar 请求隔离\n\n"
        "## 5. 风险与问题\n\n"
        "- 工具全量直接 import\n\n"
        + ("详细论述。" * 200)
    )
    out = build_analyze_chat_reply(
        {
            "analysis_type": "project",
            "report": report,
            "message": "分析完成。已计入个人能力雷达。",
            "docx_filename": "TripAgent_项目分析报告.docx",
            "title": "TripAgent",
        }
    )
    assert "72" in out
    assert "查看分析报告" in out
    assert "/api/download/" in out
    assert "## 最终文档" in out
    assert "<table>" in out and "<th>" in out and "完成度" in out
    assert len(out) < 2500
    assert "详细论述。" * 20 not in out


def test_resume_optimize_shows_change_summary_only():
    out = build_analyze_chat_reply(
        {
            "analysis_type": "resume",
            "change_summary": "- 强化 STAR\n- 修正笔误",
            "report": "## 本次主要优化点\n\n- x\n\n---\n\n## 个人信息\n\n张三\n" + ("经历。" * 80),
            "docx_filename": "张三_优化.docx",
            "message": "简历优化完成",
        }
    )
    assert "强化 STAR" in out
    assert "张三_优化.docx" in out
    assert "个人信息" not in out
