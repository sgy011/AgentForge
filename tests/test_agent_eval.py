# -*- coding: utf-8 -*-
"""轨迹评测打分器与 regression 套件契约。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from services import agent_eval as AE


def test_extract_and_normalize_tools():
    names = AE.extract_tool_names(
        [
            {"tool": "Web-Search"},
            {"name": "functions.md_to_docx"},
            {"tool_name": "AI_NEWS_TODAY"},
            {"foo": 1},
        ]
    )
    assert names == ["web_search", "md_to_docx", "ai_news_today"]


def test_inclusion_and_order_and_forbid():
    trace = [
        {"tool": "analyze_project_or_resume"},
        {"tool": "md_to_docx"},
    ]
    inc = AE.score_tool_inclusion(
        AE.extract_tool_names(trace),
        ["analyze_project_or_resume"],
        any_of_groups=[["md_to_docx", "template_fill"]],
    )
    assert inc["ok"] is True
    order = AE.score_tool_order(
        AE.extract_tool_names(trace),
        [["analyze_project_or_resume", "md_to_docx"]],
    )
    assert order["ok"] is True
    bad_order = AE.score_tool_order(
        ["md_to_docx", "analyze_project_or_resume"],
        [["analyze_project_or_resume", "md_to_docx"]],
    )
    assert bad_order["ok"] is False
    forbid = AE.score_forbid_tools(["text_process", "deep_search"], ["deep_search"])
    assert forbid["ok"] is False


def test_score_case_passes_and_fails(tmp_path):
    ok_case = {
        "id": "ok1",
        "question": "导出 Word",
        "expect": {
            "want_files": True,
            "exts": [".docx"],
            "tools_any_of": [["md_to_docx"]],
        },
        "fixture": {
            "reply": "已生成 Word 文档，可直接下载使用。",
            "tool_trace": [{"tool": "md_to_docx", "ok": True}],
            "files": [{"name": "a.docx", "size": 4096}],
        },
    }
    r = AE.score_case(ok_case, workspace=tmp_path / "ok", run_verify=True)
    assert r["ok"] is True
    assert r["verify"]["ok"] is True

    bad = {
        "id": "bad1",
        "question": "导出 PDF",
        "expect": {"want_files": True, "exts": [".pdf"], "tools_must": ["export_pdf"]},
        "fixture": {
            "reply": "好了",
            "tool_trace": [{"tool": "web_search", "ok": True}],
            "files": [],
        },
    }
    r2 = AE.score_case(bad, workspace=tmp_path / "bad", run_verify=True)
    assert r2["ok"] is False


def test_regression_suite_runs():
    report = AE.run_suite("regression")
    assert report.get("total", 0) >= 5
    # 故意失败样例标了 expect_fail → 套件整体应 ok
    assert report.get("ok") is True
    assert report.get("unexpected_fail") == []
    assert report.get("unexpected_pass") == []
    failed_ids = {r["id"] for r in report["results"] if not r["ok"]}
    expect_fail_ids = {r["id"] for r in report["results"] if r.get("expect_fail")}
    assert failed_ids == expect_fail_ids
    assert "export_missing_file_fail" in expect_fail_ids
    assert "empty_reply_blocked" in expect_fail_ids
    assert "export_shell_docx_fail" in expect_fail_ids
    assert "kb_qa_forbid_orphan_export" in expect_fail_ids
    passed_ids = {r["id"] for r in report["results"] if r["ok"]}
    assert "export_docx_must_file" in passed_ids
    assert "chat_no_file_ok" in passed_ids
    assert "forbid_deep_search_on_single_like" in passed_ids
    assert "kb_tutor_answer_ok" in passed_ids
    assert "resume_docx_deliverable" in passed_ids


def test_build_live_expect_and_score_live():
    exp = AE.build_live_expect(
        want_files=True, exts=[".docx"], is_analyze=True, news=False
    )
    assert exp["want_files"] is True
    assert "analyze_project_or_resume" in exp["tools_must"]
    assert any("md_to_docx" in g for g in exp["tools_any_of"])

    live = AE.score_live(
        question="分析项目并导出 Word",
        reply="项目分析完成，已导出总结文档，可下载查看。",
        tool_trace=[
            {"tool": "analyze_project_or_resume", "ok": True},
            {"tool": "md_to_docx", "ok": True},
        ],
        expect=exp,
        verify={"ok": True, "level": "L0", "blocking": [], "issues": []},
    )
    assert live["ok"] is True
    assert live["trajectory"]["ok"] is True
    ev = AE.shadow_event(live)
    assert ev["type"] == "eval_shadow"
    assert ev["ok"] is True


def test_maybe_shadow_respects_flag(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENT_EVAL_SHADOW", raising=False)
    assert AE.maybe_shadow_score(
        question="q",
        reply="足够长的回复用于影子评测占位即可。",
        tool_trace=[],
        want_files=False,
        exts=(),
        news=False,
    ) is None
    log = tmp_path / "shadow.jsonl"
    monkeypatch.setenv("AGENT_EVAL_SHADOW", "1")
    monkeypatch.setenv("AGENT_EVAL_SHADOW_LOG", str(log))
    out = AE.maybe_shadow_score(
        question="今天有什么 AI 新闻",
        reply="今日要点若干条，覆盖开源模型与产业动态，并附来源摘要。",
        tool_trace=[{"tool": "ai_news_today", "ok": True}],
        want_files=False,
        exts=(),
        news=True,
        verify={"ok": True, "blocking": [], "issues": []},
        user_id=42,
    )
    assert out is not None
    assert out["trajectory"]["ok"] is True
    assert log.is_file()
    row = json.loads(log.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert row["user_id"] == 42
    assert "score" in row


def test_capability_suite_gate():
    report = AE.run_suite("capability")
    assert report.get("total", 0) >= 5
    assert report.get("ok") is True
    assert report.get("unexpected_fail") == []
    assert report.get("unexpected_pass") == []
    ids = {r["id"] for r in report["results"]}
    assert "cap_kb_eval_tool" in ids
    assert "cap_get_today_news_must" in ids
    assert "cap_resume_docx" in ids
    assert "cap_organize_knowledge_html" in ids
    ef = {r["id"] for r in report["results"] if r.get("expect_fail")}
    failed = {r["id"] for r in report["results"] if not r["ok"]}
    assert failed == ef
    assert "cap_tiny_html_shell_fail" in ef


def test_runner_script_help():
    import importlib.util
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "scripts" / "run_agent_eval.py"
    spec = importlib.util.spec_from_file_location("run_agent_eval", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert callable(mod.main)
