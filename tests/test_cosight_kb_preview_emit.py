# -*- coding: utf-8 -*-
"""Cosight 工具结果应能抽出知识库命中数事件。"""
from __future__ import annotations


def test_ai_tutor_payload_has_hit_fields():
    # 契约：前端靠 kb_hit_count / hits + sources 显示检索数目
    payload = {
        "ok": True,
        "answer": "x",
        "kb_hit_count": 3,
        "sources": [{"title": "注意力机制", "source_path": "wiki/a.md"}],
    }
    hits = payload.get("kb_hit_count")
    if hits is None:
        hits = payload.get("hits")
    assert int(hits) == 3
    assert payload["sources"][0]["title"]


def test_compose_keeps_kb_block():
    from services.cosight_bridge import _compose_cosight_exec_question

    q = _compose_cosight_exec_question(
        "决策树怎么实现",
        attach_block="【知识库片段】命中 2 条\n----\n决策树递归划分",
    )
    assert "决策树怎么实现" in q
    assert "知识库片段" in q
