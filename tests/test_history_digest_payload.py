# -*- coding: utf-8 -*-
"""历史截断摘要经路由透传。"""
from __future__ import annotations


def test_route_emits_history_truncated_for_single(monkeypatch):
    from core.agent_router import route_chat_stream

    class _Dummy:
        def chat_stream(self, *a, **k):
            yield {"type": "final", "reply": "ok", "history": [], "mode": "single"}

    events = list(
        route_chat_stream(
            _Dummy(),  # type: ignore[arg-type]
            "你好",
            history=[{"role": "user", "content": "hi"}] * 5,
            mode="single",
            history_truncated=True,
            history_digest="文件路径: /tmp/x.docx",
            history_total=50,
        )
    )
    types = [e.get("type") for e in events]
    assert "history_truncated" in types
    ht = next(e for e in events if e.get("type") == "history_truncated")
    assert ht.get("has_digest") is True
    assert "x.docx" in (ht.get("note") or "")


def test_release_gates_mentions_kb_gold():
    from pathlib import Path

    text = Path("scripts/check_release_gates.py").read_text(encoding="utf-8")
    assert "kb_gold_eval" in text or "_run_kb_gold" in text
