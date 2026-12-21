# -*- coding: utf-8 -*-
"""项目跟踪 / 动态前沿栏目内：个人兴趣 + 相近用户重排（无独立推荐页）。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def test_no_standalone_recommend_section():
    from services.ai_wiki_browse import SECTIONS

    assert "recommend" not in SECTIONS
    assert "code" in SECTIONS and "frontier" in SECTIONS


def test_overview_has_no_recommend_tab():
    from services import ai_wiki_browse as B

    ids = [s["id"] for s in B.overview()["sections"]]
    assert "recommend" not in ids
    assert ids.index("code") < ids.index("frontier")


def test_score_blob_boosts_matching_prefs():
    from services import ai_wiki_browse as B

    prefs = {"实训交流": 1.0, "大模型与AIGC": 0.1}
    hi = B._score_wiki_blob("02_frameworks/agent/foo.md agent 开源", prefs, mtime=__import__("time").time())
    lo = B._score_wiki_blob("02_frameworks/agent/foo.md agent 开源", {"计算机视觉": 1.0}, mtime=__import__("time").time())
    assert hi > lo


def test_reorder_tree_nodes_puts_match_first():
    from services import ai_wiki_browse as B

    nodes = [
        {"type": "file", "name": "视觉论文", "path": "03_papers/cv.md", "children": []},
        {"type": "file", "name": "Agent 框架", "path": "02_frameworks/agent/x.md", "children": []},
    ]
    out = B._reorder_tree_nodes(nodes, {"实训交流": 1.0})
    assert out[0]["path"].endswith("agent/x.md")


def test_personalize_section_groups(monkeypatch):
    from services import ai_wiki_browse as B

    monkeypatch.setattr(
        "services.ai_news_rank.blended_community_prefs",
        lambda uid: {"实训交流": 1.0},
    )
    monkeypatch.setattr(
        "services.ai_news_rank.similar_users_category_prefs",
        lambda uid, **kw: {"实训交流": 0.9},
    )
    groups = [
        {
            "type": "group",
            "name": "视觉",
            "path": "vision",
            "children": [
                {"type": "file", "name": "CV", "path": "03_papers/cv.md", "children": []},
            ],
        },
        {
            "type": "group",
            "name": "Agent",
            "path": "02_frameworks/agent",
            "children": [
                {"type": "file", "name": "Agent", "path": "02_frameworks/agent/a.md", "children": []},
            ],
        },
    ]
    out, personalized, cats, peer = B._personalize_section_groups(groups, user_id=1)
    assert personalized is True
    assert peer is True
    assert "实训交流" in cats
    assert out[0]["path"].startswith("02_frameworks")
    picks = B._section_top_picks(out, limit=3)
    assert picks and picks[0]["path"].endswith("a.md")


def test_tree_code_returns_personalize_fields(monkeypatch):
    from services import ai_wiki_browse as B

    monkeypatch.setattr(
        B,
        "_personalize_section_groups",
        lambda groups, user_id=None: (groups, True, ["大模型与AIGC"], True),
    )
    monkeypatch.setattr(B, "_section_top_picks", lambda groups, limit=8: [{"title": "t", "path": "p.md", "score": 1}])
    # 避免真实 wiki 依赖：空 groups 也可
    monkeypatch.setattr(B, "_section_roots", lambda sid: [])
    # stub code branch by forcing empty fw — call frontier path instead
    t = B.tree("frontier", user_id=1)
    assert t["ok"] is True
    assert "personalized" in t
    assert "picks" in t
    assert "note" in t
