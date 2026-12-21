# -*- coding: utf-8 -*-
"""BM25 / hybrid_local 知识库检索：分词与向量通道接线。"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from services import kb_local_search as KB


def _chunk(**kw) -> KB.Chunk:
    defaults = dict(
        chunk_id="c0",
        path=Path("x.md"),
        rel="x.md",
        title="",
        heading="",
        text="",
        tags=[],
        url="",
        ingested_at="",
        content_hash="h",
        mtime=0.0,
        tokens=[],
    )
    defaults.update(kw)
    return KB.Chunk(**defaults)


def test_tokenize_prefers_cjk_bigrams_over_unigrams():
    toks = KB._tokenize("注意力机制")
    assert "注意" in toks
    assert "机制" in toks
    assert "注" not in toks
    assert "意" not in toks


def test_tokenize_keeps_unigram_when_only_one_char():
    assert "学" in KB._tokenize("学")


def test_tokenize_keeps_english_words():
    toks = KB._tokenize("Transformer attention RAG")
    assert "transformer" in toks
    assert "attention" in toks
    assert "rag" in toks


def test_bm25_ranks_relevant_chunk_higher():
    chunks = [
        _chunk(
            chunk_id="a0",
            path=Path("a.md"),
            rel="a.md",
            title="杂闻",
            text="今天天气不错，去公园散步。",
            tokens=KB._tokenize("今天天气不错，去公园散步。"),
            content_hash="a",
        ),
        _chunk(
            chunk_id="b0",
            path=Path("b.md"),
            rel="wiki/attention.md",
            title="注意力机制",
            heading="## 自注意力",
            text="注意力机制用 Query Key Value 计算相关性权重，是 Transformer 核心。",
            tags=["大模型"],
            tokens=KB._tokenize(
                "注意力机制用 Query Key Value 计算相关性权重，是 Transformer 核心。"
            ),
            content_hash="b",
        ),
    ]
    q_tokens = KB._expand_query_tokens("什么是注意力机制")
    scores = KB._bm25_scores(chunks, q_tokens)
    assert scores.get(1, 0) > scores.get(0, 0)


def test_try_vector_ranks_uses_embed_query_vector(monkeypatch):
    calls = {"n": 0}

    def fake_embed(q: str):
        calls["n"] += 1
        assert "注意力" in q
        return [0.1, 0.2, 0.3]

    monkeypatch.setenv("AGENT_KB_VECTOR", "1")

    import sys
    import types

    vs_mod = types.ModuleType("vendor.kb_vector_store")
    vs_mod.get_or_create_collection = lambda: object()
    vs_mod.query = lambda col, query_embedding=None, top_k=20: [
        SimpleNamespace(metadata={"source_path": "wiki/attention.md"})
    ]
    emb_mod = types.ModuleType("vendor.kb_embeddings")
    emb_mod.embed_query_vector = fake_embed
    monkeypatch.setitem(sys.modules, "vendor.kb_vector_store", vs_mod)
    monkeypatch.setitem(sys.modules, "vendor.kb_embeddings", emb_mod)

    chunks = [
        _chunk(
            path=Path("wiki/attention.md"),
            rel="wiki/attention.md",
            title="注意力机制",
            text="注意力",
            tokens=["注意", "力机", "机制"],
        )
    ]
    ranked = KB._try_vector_ranks("注意力机制", chunks, top_n=5)
    assert calls["n"] == 1
    assert ranked == [0]


def test_try_vector_ranks_off_when_disabled(monkeypatch):
    monkeypatch.setenv("AGENT_KB_VECTOR", "0")
    assert KB._try_vector_ranks("x", []) == []
