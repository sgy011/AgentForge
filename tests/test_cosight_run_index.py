# -*- coding: utf-8 -*-
"""Cosight run 索引：续作复用 + manifest。"""
from __future__ import annotations

import json
import time
from pathlib import Path


def test_resolve_new_run(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    import config
    from services import cosight_run_index as idx

    monkeypatch.setattr(config, "WORKSPACE", tmp_path)
    info = idx.resolve_run_dir(7, reuse=False)
    assert info["reused"] is False
    assert Path(info["path"]).is_dir()
    assert str(info["run_id"]).startswith("run_")


def test_reuse_last_run_within_age(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("COSIGHT_REUSE_RUN", "1")
    import config
    from services import cosight_run_index as idx

    monkeypatch.setattr(config, "WORKSPACE", tmp_path)
    first = idx.resolve_run_dir(3, reuse=False)
    man = idx.write_run_manifest(
        first["path"],
        user_id=3,
        question="生成讲义",
        reused=False,
        deliverables=["a.docx"],
        tool_ok=2,
        tool_fail=0,
    )
    assert man["turns"] == 1
    last = json.loads((tmp_path / "users" / "3" / "cosight" / "last_run.json").read_text(
        encoding="utf-8"
    ))
    assert last["run_id"] == first["run_id"]

    second = idx.resolve_run_dir(3, reuse=True)
    assert second["reused"] is True
    assert second["path"] == first["path"]

    man2 = idx.write_run_manifest(
        second["path"],
        user_id=3,
        question="再加导航",
        reused=True,
        deliverables=["a.docx", "a.html"],
        tool_ok=1,
        tool_fail=0,
    )
    assert man2["turns"] == 2
    assert man2["reused"] is True


def test_reuse_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("COSIGHT_REUSE_RUN", "0")
    import config
    from services import cosight_run_index as idx

    monkeypatch.setattr(config, "WORKSPACE", tmp_path)
    first = idx.resolve_run_dir(1, reuse=False)
    idx.write_run_manifest(first["path"], user_id=1, question="q")
    second = idx.resolve_run_dir(1, reuse=True)
    assert second["reused"] is False
    assert second["path"] != first["path"]


def test_stale_last_run_not_reused(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("COSIGHT_REUSE_MAX_HOURS", "1")
    import config
    from services import cosight_run_index as idx

    monkeypatch.setattr(config, "WORKSPACE", tmp_path)
    first = idx.resolve_run_dir(9, reuse=False)
    idx.write_run_manifest(first["path"], user_id=9, question="old")
    # 回写过期 created_at
    last_p = tmp_path / "users" / "9" / "cosight" / "last_run.json"
    data = json.loads(last_p.read_text(encoding="utf-8"))
    data["created_at"] = time.time() - 10 * 3600
    last_p.write_text(json.dumps(data), encoding="utf-8")
    second = idx.resolve_run_dir(9, reuse=True)
    assert second["reused"] is False


def test_summarize_tool_trace():
    from services.cosight_run_index import summarize_tool_trace

    s = summarize_tool_trace(
        [
            {"tool": "a", "ok": True},
            {"tool": "b", "ok": False},
            {"tool": "c"},
        ]
    )
    assert s["tool_ok"] == 1
    assert s["tool_fail"] == 1


def test_history_window_note_with_digest():
    from services.cosight_bridge import _history_window_note

    note = _history_window_note(
        [{"role": "user", "content": "x"}] * 40,
        truncated=True,
        digest="文件路径: /ws/uploads/a.docx",
        history_total=55,
    )
    assert "上下文窗口" in note
    assert "截断前摘要" in note
    assert "a.docx" in note
    assert "55" in note
