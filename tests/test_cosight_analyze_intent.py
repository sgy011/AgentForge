# -*- coding: utf-8 -*-
"""多智能体项目分析：应直达 analyze_project_or_resume，勿去读 chat_history。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_detect_project_analyze_and_reanalyze():
    from services import cosight_bridge as B

    assert B._is_analyze_tool_question(
        "\u8bf7\u5bf9\u4e0a\u4f20\u7684\u9879\u76ee\u505a\u8be6\u7ec6\u9879\u76ee\u5206\u6790\u5e76\u5bfc\u51fa Word"
    )
    assert B._is_analyze_tool_question(
        "\u91cd\u65b0\u5206\u6790\u8fd9\u4e2a\u9879\u76ee"
    )
    assert B._is_analyze_tool_question(
        "\u4f18\u5316\u8fd9\u4efd\u7b80\u5386"
    )
    assert not B._is_analyze_tool_question(
        "\u4eca\u5929\u6709\u4ec0\u4e48 AI \u65b0\u95fb"
    )


def test_followup_compare_with_history():
    from services import cosight_bridge as B

    hist = [
        {
            "role": "assistant",
            "content": "TripAgent \u9879\u76ee\u5206\u6790\u62a5\u544a\u2026\u2026\u5df2\u751f\u6210 Word",
        }
    ]
    assert B._is_analyze_tool_question(
        "\u8bf7\u5bf9\u6bd4\u57fa\u7ebf\u7ed9\u51fa\u5dee\u5206\u8bf4\u660e", hist
    )


def test_analyze_format_forbids_chat_history():
    from services.cosight_bridge import ANALYZE_TOOL_FORMAT

    assert "analyze_project_or_resume" in ANALYZE_TOOL_FORMAT
    assert "chat_history" in ANALYZE_TOOL_FORMAT
    assert "1 \u6b65" in ANALYZE_TOOL_FORMAT


def test_analyze_wants_docx_export():
    from services import cosight_bridge as B

    q = "\u8bf7\u5bf9\u4e0a\u4f20\u7684\u9879\u76ee\u505a\u8be6\u7ec6\u9879\u76ee\u5206\u6790"
    assert B._user_wants_export_files(q) is True
    fmt, exts = B._export_formats_for_question(q)
    assert ".docx" in exts
    assert fmt == "docx"


def test_prefer_tool_report_and_block_meta():
    from services.cosight_bridge import (
        _looks_like_blocked_analyze_meta,
        _prefer_analyze_tool_report,
    )

    meta = (
        "\u3010\u672c\u6b65\u76ee\u6807\u3011\u5bf9\u6bd4\u57fa\u7ebf\n"
        "\u3010\u963b\u585e\u539f\u56e0\u3011\u627e\u4e0d\u5230\u65b0\u5206\u6790\u7ed3\u8bba\n"
        "chat_history.json"
    )
    assert _looks_like_blocked_analyze_meta(meta)

    report = (
        "## 1. \u603b\u4f53\u8bc4\u5206\n\n"
        "- \u603b\u5206\uff1a72 / 100\n\n"
        "| \u7c7b\u522b | \u5f97\u5206 | \u8981\u70b9 |\n"
        "| --- | --- | --- |\n"
        "| \u5b8c\u6210\u5ea6 | 17/20 | \u4e3b\u94fe\u8def\u53ef\u7528 |\n"
        "| \u67b6\u6784\u5408\u7406\u6027 | 16/20 | \u516d\u5c42\u5206\u5c42 |\n\n"
        "## 4. \u4eae\u70b9\n\n"
        "- \u7f51\u5173\u4e0e\u5de5\u5177\u5206\u5c42\u6e05\u6670\n"
        "- ContextVar \u8bf7\u6c42\u9694\u79bb\n\n"
        "## 5. \u98ce\u9669\u4e0e\u95ee\u9898\n\n"
        "- \u5de5\u5177\u5168\u91cf\u76f4\u63a5 import\n\n"
        + ("\u6b63\u6587\u5185\u5bb9\u3002" * 40)
    )
    trace = [
        {
            "tool": "analyze_project_or_resume",
            "ok": True,
            "result": {
                "analysis_type": "project",
                "report": report,
                "message": "\u5206\u6790\u5b8c\u6210\u3002\u5df2\u8ba1\u5165\u4e2a\u4eba\u80fd\u529b\u96f7\u8fbe\u3002",
                "docx_filename": "TripAgent_\u9879\u76ee\u5206\u6790\u62a5\u544a.docx",
                "title": "TripAgent",
            },
        }
    ]
    out = _prefer_analyze_tool_report(trace)
    # 对话摘要：有分数与下载，不贴长正文
    assert "72" in out
    assert "\u67e5\u770b\u5206\u6790\u62a5\u544a" in out or ".docx" in out
    assert "## \u6700\u7ec8\u6587\u6863" in out
    assert out.count("\u6b63\u6587\u5185\u5bb9") < 5
    assert "\u963b\u585e\u539f\u56e0" not in out
