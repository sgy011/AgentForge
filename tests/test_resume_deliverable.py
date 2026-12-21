# -*- coding: utf-8 -*-
"""简历交付物优先级：工具产出的「保留版式」Word 必须压过 Markdown 转出来的那份。

对应真实故障：Co-Sight 收尾阶段默认拿「最新 Markdown → 转 Word」当交付物，
把工具在原模板上原位改写的 Word 挤掉了，用户下载到的简历丢了原版式。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture()
def fake_downloads(tmp_path, monkeypatch):
    """把 downloads 目录指到临时目录，避免污染真实 workspace。"""
    import config

    dl = tmp_path / "downloads"
    dl.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "user_download_dir", lambda uid=None: dl, raising=False)
    return dl


@pytest.fixture(autouse=True)
def clean_registry():
    from services import deliverables

    deliverables.clear()
    yield
    deliverables.clear()


def test_register_and_find(fake_downloads, tmp_path):
    from services import deliverables

    f = tmp_path / "个人简历_优化.docx"
    f.write_bytes(b"docx")
    deliverables.register(f, kind="resume", format_preserved=True, user_id=1)

    hits = deliverables.find(kind="resume", user_id=1)
    assert len(hits) == 1
    assert hits[0]["name"] == "个人简历_优化.docx"
    assert hits[0]["format_preserved"] is True
    # 其它用户查不到
    assert deliverables.find(kind="resume", user_id=2) == []
    # 非简历类别查不到
    assert deliverables.find(kind="knowledge", user_id=1) == []
    # since_ts 之后才认
    assert deliverables.find(kind="resume", user_id=1, since_ts=hits[0]["ts"] + 60) == []
    # 文件被删掉后自动失效
    f.unlink()
    assert deliverables.find(kind="resume", user_id=1) == []


def test_prefer_tool_deliverable_wins(fake_downloads, tmp_path):
    from services import deliverables
    from services.cosight_bridge import _prefer_tool_deliverables

    src = tmp_path / "个人简历_优化.docx"
    src.write_bytes(b"docx")
    deliverables.register(src, kind="resume", format_preserved=True, user_id=1)

    out = _prefer_tool_deliverables(user_id=1, exts=(".docx", ".html"), since_ts=0.0)
    assert out == ["workspace/downloads/个人简历_优化.docx"]
    # 文件被复制进 downloads（用户可下载）
    assert (fake_downloads / "个人简历_优化.docx").is_file()


def test_prefer_skips_when_no_docx_requested(fake_downloads, tmp_path):
    from services import deliverables
    from services.cosight_bridge import _prefer_tool_deliverables

    src = tmp_path / "个人简历_优化.docx"
    src.write_bytes(b"docx")
    deliverables.register(src, kind="resume", format_preserved=True, user_id=1)
    assert _prefer_tool_deliverables(user_id=1, exts=(".html",)) == []


def test_prefer_accepts_rewrite_resume_over_empty(fake_downloads, tmp_path):
    """抽字重排版的简历也应登记并可被优先采用（压过「优化说明」）。"""
    from services import deliverables
    from services.cosight_bridge import _prefer_tool_deliverables

    src = tmp_path / "个人简历_优化.docx"
    src.write_bytes(b"docx")
    deliverables.register(src, kind="resume", format_preserved=False, user_id=1)
    out = _prefer_tool_deliverables(user_id=1, exts=(".docx",))
    assert out == ["workspace/downloads/个人简历_优化.docx"]


def test_analysis_report_is_not_resume_optimize_filename():
    """「简历优化分析报告.docx」不能当成可投递简历。"""
    from services.cosight_bridge import (
        _is_resume_notes_filename,
        _is_resume_optimize_filename,
    )

    assert _is_resume_notes_filename("简历优化分析报告.docx") is True
    assert _is_resume_notes_filename("ai_project_report.docx") is False
    assert _is_resume_optimize_filename("简历优化分析报告.docx") is False
    assert _is_resume_optimize_filename("简历_优化_5.docx") is True
    assert _is_resume_optimize_filename("ai_project_report.docx") is False


def test_project_analysis_does_not_prefer_resume(fake_downloads, tmp_path):
    """项目分析最终文档不得挂上一轮简历 Word。"""
    from services import deliverables
    from services.cosight_bridge import _prefer_tool_deliverables

    resume = tmp_path / "简历_优化.docx"
    resume.write_bytes(b"PK resume")
    report = tmp_path / "ai_project_report.docx"
    report.write_bytes(b"PK project")
    deliverables.register(resume, kind="resume", format_preserved=False, user_id=1)
    deliverables.register(report, kind="analysis", format_preserved=False, user_id=1)

    out = _prefer_tool_deliverables(
        user_id=1,
        exts=(".docx",),
        question="请分析我上传的项目（zip）：给出架构概览并导出分析报告 Word。",
    )
    assert out == ["workspace/downloads/ai_project_report.docx"]


def test_ensure_final_prefers_resume_over_notes_md(fake_downloads, tmp_path, monkeypatch):
    """工作区同时有优化说明.md 与 简历_优化.docx 时，最终文档必须是简历。"""
    from services.cosight_bridge import _ensure_final_documents

    ws = tmp_path / "ws"
    ws.mkdir()
    notes = ws / "简历优化说明_石国耀.md"
    notes.write_text("# 说明\n\n- 简历：\n- 优化说明：\n", encoding="utf-8")
    resume = fake_downloads / "个人简历_fdcc8e_优化.docx"
    resume.write_bytes(b"PK\x03\x04resume")

    # 避免真转 Word
    class _FakeToolkit:
        def __init__(self, *a, **k):
            pass

        def markdown_to_word(self, *a, **k):
            raise AssertionError("不应把优化说明转成最终 Word")

    monkeypatch.setattr(
        "vendor.cosight.cosight_app.cosight.tool.markdown_word_toolkit.MarkdownWordToolkit",
        _FakeToolkit,
        raising=False,
    )

    out = _ensure_final_documents(
        ws,
        user_id=1,
        question="请优化我上传的简历：在保留原版式的前提下改写",
        since_ts=0.0,
    )
    assert len(out) == 1
    assert out[0].endswith("个人简历_fdcc8e_优化.docx")
    assert "说明" not in Path(out[0]).name


def test_prefer_skips_notes_filename_even_if_registered(fake_downloads, tmp_path):
    from services import deliverables
    from services.cosight_bridge import _prefer_tool_deliverables

    notes = tmp_path / "简历优化说明_石国耀.docx"
    notes.write_bytes(b"notes")
    deliverables.register(notes, kind="resume", format_preserved=True, user_id=1)
    assert _prefer_tool_deliverables(user_id=1, exts=(".docx",)) == []


def test_find_prefers_newest_first(fake_downloads, tmp_path):
    from services import deliverables

    a = tmp_path / "a.docx"
    a.write_bytes(b"a")
    b = tmp_path / "b.docx"
    b.write_bytes(b"b")
    deliverables.register(a, kind="resume", format_preserved=True, user_id=1)
    deliverables.register(b, kind="resume", format_preserved=True, user_id=1)
    names = [x["name"] for x in deliverables.find(kind="resume", user_id=1)]
    # 同 kind + 同用户只保留最新一条（本轮只认最终稿）
    assert names == ["b.docx"]


def test_register_dedupes_same_kind_and_user(fake_downloads, tmp_path):
    """Actor 中途反复改稿会产出 _优化_2/_优化_3/_优化_4 —— 只该留最新一份。"""
    from services import deliverables

    for i in range(1, 5):
        f = tmp_path / f"个人简历_优化_{i}.docx"
        f.write_bytes(b"docx")
        deliverables.register(f, kind="resume", format_preserved=True, user_id=1)

    hits = deliverables.find(kind="resume", user_id=1)
    assert len(hits) == 1, "同一轮只应保留最新一份成品"
    assert hits[0]["name"] == "个人简历_优化_4.docx"


def test_register_keeps_other_users_and_kinds(fake_downloads, tmp_path):
    """去重只针对 (kind, user_id)，不能误删别的用户/别的类别。"""
    from services import deliverables

    a = tmp_path / "u1.docx"
    a.write_bytes(b"a")
    b = tmp_path / "u2.docx"
    b.write_bytes(b"b")
    c = tmp_path / "kb.md"
    c.write_bytes(b"c")
    deliverables.register(a, kind="resume", format_preserved=True, user_id=1)
    deliverables.register(b, kind="resume", format_preserved=True, user_id=2)
    deliverables.register(c, kind="knowledge", format_preserved=True, user_id=1)

    assert len(deliverables.find(kind="resume", user_id=1)) == 1
    assert len(deliverables.find(kind="resume", user_id=2)) == 1
    assert len(deliverables.find(kind="knowledge", user_id=1)) == 1


def test_prefer_returns_single_deliverable(fake_downloads, tmp_path):
    """交付只给一个文档：即使注册了多份，_prefer_tool_deliverables 也只返回一条。"""
    from services import deliverables
    from services.cosight_bridge import _prefer_tool_deliverables

    for i in range(1, 4):
        f = tmp_path / f"个人简历_优化_{i}.docx"
        f.write_bytes(b"docx")
        deliverables.register(f, kind="resume", format_preserved=True, user_id=1)

    out = _prefer_tool_deliverables(user_id=1, exts=(".docx", ".html"), since_ts=0.0)
    assert len(out) == 1, f"应当只交付一个文档，实际：{out}"
    assert out[0].endswith("个人简历_优化_3.docx")


def test_actor_prompt_has_resume_rule():
    """Co-Sight Actor 提示词必须含「简历优化用工具、禁止自己 Markdown 转 Word」的约束。"""
    from vendor.cosight.cosight_app.cosight.agent.actor.prompt.actor_prompt import (
        actor_system_prompt_zh,
    )

    text = actor_system_prompt_zh("/tmp/ws")
    assert "analyze_project_or_resume(analysis_type=resume)" in text
    assert "禁止自己写 Markdown" in text
    assert "禁止传 PDF" in text or "必须**传 .docx" in text


def test_last_step_allowlist_keeps_resume_tool():
    """末步工具裁剪不能把简历工具裁掉，否则只能退回 Markdown 转 Word。"""
    from services.cosight_bridge import _LAST_STEP_TOOL_ALLOW

    assert "analyze_project_or_resume" in _LAST_STEP_TOOL_ALLOW
