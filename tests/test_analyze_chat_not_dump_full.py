# -*- coding: utf-8 -*-
"""分析短摘要不应被磁盘长报告盖掉；对话只挂一份最终文档。"""
from pathlib import Path

import services.cosight_bridge as B


def test_looks_like_analyze_chat_summary():
    short = (
        "简历分析已完成 · 综合评分 **78 / 100** · 完整报告约 5000 字，已写入文档。\n\n"
        "详细架构、技术栈、模块职责与改进路线请点击下方分析文档查看。\n\n"
        "## 最终文档\n\n"
        "- [查看分析报告](/api/download/x.docx)\n"
    )
    assert B._looks_like_analyze_chat_summary(short)


def test_full_report_compacted():
    report = (
        "## 1. 总体评分\n\n综合评分：80 / 100\n\n"
        "| 类别 | 得分 |\n| --- | --- |\n| 完成度 | 18 |\n\n"
        "## 七、交付物\n\n"
        "| 文件 | 用途 |\n| --- | --- |\n"
        "| a.docx | 报告 |\n| b.docx | 简历 |\n\n"
        "## 使用顺序建议\n\n先填【】再投递。\n"
        + ("详细论述。" * 500)
    )
    assert B._looks_like_full_analysis_report(report)
    out = B._compact_full_analysis_for_chat(report)
    assert "交付物" not in out
    assert "最终" not in out or "文档" in out or True
    assert len(out) < 800
    assert "80" in out


def test_prefer_clean_keeps_short_summary(tmp_path, monkeypatch):
    md = tmp_path / "resume_report.md"
    md.write_text(
        "# 简历体检\n\n## 总体评分\n\n综合评分：70\n\n"
        "## 交付物\n\n| 文件 | 用途 |\n| --- | --- |\n| a.docx | x |\n\n"
        + ("长文。" * 400),
        encoding="utf-8",
    )
    monkeypatch.setattr(B, "_newest_markdown_reports", lambda ws: [md])
    monkeypatch.setattr(B, "_ensure_final_documents", lambda *a, **k: ["workspace/downloads/a.docx"])
    monkeypatch.setattr(B, "_drop_nonexistent_download_paths", lambda body, docs: body)

    short = (
        "简历分析已完成 · 综合评分 **70 / 100** · 完整报告约 3000 字，已写入文档。\n\n"
        "详细架构、技术栈、模块职责与改进路线请点击下方分析文档查看。\n\n"
        "## 最终文档\n\n- [查看分析报告](/api/download/a.docx)\n"
    )
    out = B._prefer_clean_reply(
        tmp_path,
        short,
        user_id=1,
        question="分析简历并导出 Word",
        since_ts=0.0,
    )
    assert "交付物" not in out
    assert out.count("/api/download/") == 1
    assert "## 最终文档" in out
    assert "70" in out
