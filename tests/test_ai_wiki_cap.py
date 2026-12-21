# -*- coding: utf-8 -*-
from __future__ import annotations

import time
from pathlib import Path


def test_prune_keeps_high_engagement(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    fw = wiki / "02_frameworks" / "agent"
    fw.mkdir(parents=True)
    # 6 个普通条目
    for i in range(6):
        (fw / f"item_{i}.md").write_text(f"# item {i}\n", encoding="utf-8")
        # 错开 mtime：越小越旧
        ts = time.time() - (6 - i) * 86400
        Path(fw / f"item_{i}.md").touch()
        import os

        os.utime(fw / f"item_{i}.md", (ts, ts))

    # 受保护 admin 条目
    admin = wiki / "02_frameworks" / "admin"
    admin.mkdir(parents=True)
    (admin / "manual.md").write_text("# manual\n", encoding="utf-8")

    monkeypatch.setenv("AGENT_WIKI_SECTION_CAP", "3")
    # 重载 config 常量较麻烦：直接传 max_keep

    from services import ai_wiki_cap, ai_wiki_engagement

    monkeypatch.setattr(ai_wiki_cap, "_wiki_root", lambda: wiki)
    monkeypatch.setattr(
        ai_wiki_engagement,
        "get_stats",
        lambda path="", url="", client_id="": {
            "clicks": 50 if "item_5" in path else 0,
            "favorites": 2 if "item_5" in path else 0,
            "score": 100 if "item_5" in path else 0,
        },
    )
    monkeypatch.setattr(
        ai_wiki_engagement,
        "engagement_points",
        lambda clicks=0, favorites=0: float(clicks) * 2 + float(favorites) * 18,
    )

    dry = ai_wiki_cap.prune_section("code", max_keep=3, dry_run=True)
    assert dry["ok"]
    assert dry["before"] == 7  # 6 + admin
    assert len(dry["removed"]) == 4

    out = ai_wiki_cap.prune_section("code", max_keep=3, dry_run=False)
    assert out["ok"]
    assert out["after"] == 3
    assert (admin / "manual.md").is_file()
    assert (fw / "item_5.md").is_file()
    assert len(list(fw.glob("*.md"))) == 2


def test_prune_noop_under_cap(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    papers = wiki / "03_papers"
    papers.mkdir(parents=True)
    (papers / "a.md").write_text("# a\n", encoding="utf-8")

    from services import ai_wiki_cap

    monkeypatch.setattr(ai_wiki_cap, "_wiki_root", lambda: wiki)
    out = ai_wiki_cap.prune_section("frontier", max_keep=520, dry_run=False)
    assert out["ok"]
    assert out["before"] == 1
    assert out["removed"] == []
    assert (papers / "a.md").is_file()
