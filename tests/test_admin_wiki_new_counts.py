# -*- coding: utf-8 -*-
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path


def test_count_md_with_new(tmp_path, monkeypatch):
    from services import admin_wiki_entries as m

    wiki = tmp_path / "wiki"
    cat = wiki / "02_frameworks" / "rag"
    cat.mkdir(parents=True)
    monkeypatch.setattr(m, "_wiki_root", lambda: wiki)

    today = datetime.now(tz=timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    old = (datetime.now(tz=timezone(timedelta(hours=8))) - timedelta(days=20)).strftime(
        "%Y-%m-%d"
    )
    (cat / "new.md").write_text(
        f"---\ntitle: \"n\"\ningested_at: {today}\n---\n# n\n", encoding="utf-8"
    )
    (cat / "old.md").write_text(
        f"---\ntitle: \"o\"\ningested_at: {old}\n---\n# o\n", encoding="utf-8"
    )

    pages, new_today, new_7d = m._count_md_with_new(cat)
    assert pages == 2
    assert new_today == 1
    assert new_7d == 1

    cats = m._count_subdir_cats(wiki / "02_frameworks", parent_name="02_frameworks")
    assert len(cats) == 1
    assert cats[0]["new_7d"] == 1
    assert cats[0]["pages"] == 2
