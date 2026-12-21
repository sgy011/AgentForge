# -*- coding: utf-8 -*-
from pathlib import Path

from services import ai_kb_monitor as mon


def test_normalize_arxiv_variants():
    a = mon._normalize_item_url("https://arxiv.org/abs/2401.12345v2")
    b = mon._normalize_item_url("http://arxiv.org/pdf/2401.12345.pdf")
    c = mon._normalize_item_url("https://export.arxiv.org/abs/2401.12345")
    assert a == "arxiv:2401.12345"
    assert b == a
    assert c == a


def test_normalize_github_and_tracking():
    a = mon._normalize_item_url("https://github.com/OpenAI/Whisper.git")
    b = mon._normalize_item_url("https://www.github.com/openai/whisper/tree/main?utm_source=x")
    assert a == "github.com/openai/whisper"
    assert b == a


def test_cross_source_item_key_same_url():
    u = "https://arxiv.org/abs/2401.99999"
    k1 = mon._item_key("arxiv_ai", u, "Paper A")
    k2 = mon._item_key("hf_papers", u, "Paper A different title")
    assert k1 == k2


def test_library_index_blocks_duplicate(tmp_path: Path):
    root = tmp_path / "zsk"
    wiki = root / "wiki" / "03_papers"
    wiki.mkdir(parents=True)
    (wiki / "exist.md").write_text(
        "---\n"
        'title: "Existing Paper"\n'
        "url: https://arxiv.org/abs/2401.55555\n"
        "kind: papers\n"
        "---\n\n# Existing Paper\n",
        encoding="utf-8",
    )
    keys = mon._build_library_dedup_index(root)
    assert mon._item_in_library(
        {"url": "https://arxiv.org/pdf/2401.55555.pdf", "title": "Other"},
        kind="papers",
        library_keys=keys,
    )
    assert not mon._item_in_library(
        {"url": "https://arxiv.org/abs/2401.00001", "title": "Fresh"},
        kind="papers",
        library_keys=keys,
    )


def test_write_item_skips_existing_path(tmp_path: Path, monkeypatch):
    root = tmp_path / "zsk"
    paths = mon._ensure_dirs(root)
    src = {"id": "arxiv_ai", "name": "arXiv", "kind": "papers"}
    item = {
        "title": "Hello Dup",
        "url": "https://arxiv.org/abs/2401.77777",
        "summary": "摘要内容足够长。" * 8,
        "published": "2024-01-01",
    }
    p1 = mon._write_item(root=root, paths=paths, source=src, item=item)
    assert p1 is not None and p1.is_file()
    p2 = mon._write_item(root=root, paths=paths, source=src, item=item)
    assert p2 is None
