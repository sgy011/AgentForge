# -*- coding: utf-8 -*-
"""KB 机读 citations + 金标门禁 ok 语义。"""
from __future__ import annotations

from pathlib import Path


def test_search_local_kb_emits_citations(tmp_path, monkeypatch):
    import config
    from services import kb_local_search as KB

    zsk = tmp_path / "zsk"
    wiki = zsk / "wiki" / "05_open_csai"
    wiki.mkdir(parents=True)
    (wiki / "attention.md").write_text(
        "---\ntitle: 注意力\ndepth: full\n---\n\n# 注意力机制\n\n"
        "自注意力用 Query Key Value 计算相关性权重，是 Transformer 核心组件。\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "KB_DOCS_DIR", zsk)
    KB._INDEX_CACHE.clear()
    r = KB.search_local_kb("注意力机制", top_k=3)
    assert r.get("ok")
    assert r.get("hits", 0) >= 1
    cites = r.get("citations") or []
    assert cites
    c0 = cites[0]
    for key in ("source_path", "chunk_id", "score", "excerpt", "rank"):
        assert key in c0
    assert "attention" in (c0.get("source_path") or "").lower() or c0.get("excerpt")


def test_eval_gold_qa_gate_fail_when_min_recall_high(tmp_path, monkeypatch):
    import config
    from services import kb_iterate
    from services import kb_local_search as KB

    zsk = tmp_path / "zsk"
    (zsk / ".eval").mkdir(parents=True)
    (zsk / "wiki").mkdir(parents=True)
    (zsk / ".eval" / "gold_qa.json").write_text(
        '[{"question":"不可能命中的问题XYZ999","expect_path_substr":"no_such_path_zzz"}]',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "KB_DOCS_DIR", zsk)
    monkeypatch.setattr(kb_iterate, "_zsk_root", lambda: zsk)
    KB._INDEX_CACHE.clear()
    out = kb_iterate.eval_gold_qa(min_recall=0.99)
    assert out.get("ok") is False
    assert out.get("gate") == "fail"
    assert "min_recall" in out


def test_eval_gold_qa_gate_pass_empty_or_hit(tmp_path, monkeypatch):
    import config
    from services import kb_iterate
    from services import kb_local_search as KB

    zsk = tmp_path / "zsk"
    (zsk / ".eval").mkdir(parents=True)
    wiki = zsk / "wiki" / "t"
    wiki.mkdir(parents=True)
    (wiki / "AlphaGenome.md").write_text(
        "---\ntitle: AlphaGenome\ndepth: full\n---\n\n"
        "# AlphaGenome Atlas DNA\n\nDNA foundation model notes for retrieval gold.\n",
        encoding="utf-8",
    )
    (zsk / ".eval" / "gold_qa.json").write_text(
        '[{"question":"AlphaGenome Atlas DNA","expect_path_substr":"AlphaGenome"}]',
        encoding="utf-8",
    )
    monkeypatch.setattr(config, "KB_DOCS_DIR", zsk)
    monkeypatch.setattr(kb_iterate, "_zsk_root", lambda: zsk)
    KB._INDEX_CACHE.clear()
    out = kb_iterate.eval_gold_qa(min_recall=0.5)
    assert out.get("ok") is True
    assert out.get("gate") == "pass"
    assert out.get("hit", 0) >= 1
    assert out["cases"][0].get("citations") is not None
