# -*- coding: utf-8 -*-
"""Cosight 同窗附件注入 + 长对话截断提示。"""
from __future__ import annotations

from pathlib import Path

from services import cosight_bridge as B
from config import WORKSPACE


def test_compose_exec_question_joins_parts():
    out = B._compose_cosight_exec_question(
        "总结附件",
        attach_block="【附件 1】a.txt\n---- 文件内容开始 ----\nhi\n---- 文件内容结束 ----",
        hist_note="【上下文窗口】截断提示",
    )
    assert out.startswith("总结附件")
    assert "hi" in out
    assert "截断提示" in out


def test_history_window_note_only_at_limit():
    assert B._history_window_note([{"role": "user", "content": "x"}] * 39) == ""
    note = B._history_window_note([{"role": "user", "content": "x"}] * 40)
    assert "截断" in note
    assert "40" in note


def test_enrich_current_turn_injects_body(tmp_path, monkeypatch):
    root = Path(WORKSPACE) / "_probe_cosight_attach"
    root.mkdir(parents=True, exist_ok=True)
    f = root / "carry.txt"
    f.write_text("COSIGHT_SECRET_4422 body", encoding="utf-8")
    q = f"请摘要\n文件路径: {f.as_posix()}"
    block, metas = B._build_cosight_attachment_enrichment(q, [])
    assert metas and metas[0].get("mode") == "full"
    assert "COSIGHT_SECRET_4422" in block
    exec_q = B._compose_cosight_exec_question(q, attach_block=block)
    assert "COSIGHT_SECRET_4422" in exec_q


def test_enrich_followup_inherits_full(tmp_path):
    root = Path(WORKSPACE) / "_probe_cosight_attach"
    root.mkdir(parents=True, exist_ok=True)
    f = root / "prev.txt"
    f.write_text("PREV_BODY_7788", encoding="utf-8")
    hist = [
        {"role": "user", "content": f"分析\n文件路径: {f.as_posix()}"},
        {"role": "assistant", "content": "好的"},
    ]
    block, metas = B._build_cosight_attachment_enrichment("重新按模板编写", hist)
    assert metas and metas[0].get("inferred") is True
    assert metas[0].get("mode") == "full"
    assert "PREV_BODY_7788" in block


def test_enrich_non_followup_listing_only():
    root = Path(WORKSPACE) / "_probe_cosight_attach"
    root.mkdir(parents=True, exist_ok=True)
    f = root / "prev2.txt"
    f.write_text("SHOULD_NOT_LEAK", encoding="utf-8")
    hist = [
        {"role": "user", "content": f"看这个\n文件路径: {f.as_posix()}"},
        {"role": "assistant", "content": "ok"},
    ]
    block, metas = B._build_cosight_attachment_enrichment("帮我写一首关于秋天的诗", hist)
    assert metas and metas[0].get("mode") == "listing"
    assert "SHOULD_NOT_LEAK" not in block
