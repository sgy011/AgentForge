# -*- coding: utf-8 -*-
from __future__ import annotations

from pathlib import Path

import pytest


def test_create_list_delete(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "02_frameworks" / "开发工具").mkdir(parents=True)
    from services import admin_wiki_entries as m

    monkeypatch.setattr(m, "_wiki_root", lambda: wiki)

    out = m.create_entry(
        section="code",
        title="测试项目",
        body="这是正文内容。",
        category="开发工具",
    )
    assert out["ok"]
    assert out["path"].startswith("02_frameworks/开发工具/")
    assert "/admin/" not in out["path"]
    assert Path(wiki / out["path"]).name.startswith("admin_")
    listed = m.list_entries(section="code")
    assert listed["count"] == 1
    assert listed["items"][0]["title"] == "测试项目"
    assert listed["items"][0]["category"] == "开发工具"
    assert listed["items"][0]["source"] == "manual"

    # 禁止删除非人工条目路径
    rogue = wiki / "02_frameworks" / "other.md"
    rogue.parent.mkdir(parents=True, exist_ok=True)
    rogue.write_text("# x\n", encoding="utf-8")
    with pytest.raises(ValueError):
        m.delete_entry(path="02_frameworks/other.md")

    m.delete_entry(path=out["path"])
    assert m.list_entries(section="code")["count"] == 0


def test_auto_classify_without_category(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "02_frameworks" / "应用与垂直领域").mkdir(parents=True)
    (wiki / "02_frameworks" / "模型训练与微调").mkdir(parents=True)
    from services import admin_wiki_entries as m

    monkeypatch.setattr(m, "_wiki_root", lambda: wiki)

    out = m.create_entry(
        section="code",
        title="利用无人机图像和改进YOLOv8的玉米雄穗识别",
        body="基于无人机航拍与改进 YOLOv8 的农业目标检测。",
        category="",
    )
    assert out["ok"]
    assert "/admin/" not in out["path"]
    assert "应用与垂直领域" in out["path"] or "apps" in out["path"]


def test_frontier_section(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    from services import admin_wiki_entries as m

    monkeypatch.setattr(m, "_wiki_root", lambda: wiki)
    out = m.create_entry(
        section="frontier",
        title="前沿笔记",
        body="论文摘要…",
    )
    assert "03_papers/zh/" in out["path"]
    assert "/admin/" not in out["path"]
    assert (wiki / out["path"]).is_file()


def test_migrate_legacy_admin(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    legacy = wiki / "02_frameworks" / "admin"
    legacy.mkdir(parents=True)
    (wiki / "02_frameworks" / "应用与垂直领域").mkdir(parents=True)
    md = legacy / "admin_yolo_20260101.md"
    md.write_text(
        "# 利用无人机图像和改进YOLOv8的玉米雄穗识别\n\n检测玉米雄穗。\n",
        encoding="utf-8",
    )
    from services import admin_wiki_entries as m

    monkeypatch.setattr(m, "_wiki_root", lambda: wiki)
    got = m.migrate_legacy_admin_entries()
    assert got["count"] >= 1
    assert not md.exists()
    listed = m.list_entries(section="code")
    assert listed["count"] == 1
    assert "/admin/" not in listed["items"][0]["path"]


def test_overview_and_update(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "02_frameworks" / "tools").mkdir(parents=True)
    (wiki / "02_frameworks" / "awesome").mkdir(parents=True)
    from services import admin_wiki_entries as m

    monkeypatch.setattr(m, "_wiki_root", lambda: wiki)
    monkeypatch.setattr(
        "services.ai_wiki_browse.overview",
        lambda: {
            "ok": True,
            "sections": [
                {"id": "base", "name": "基础知识", "pages": 3, "exists": True},
                {"id": "code", "name": "项目跟踪", "pages": 2, "exists": True},
            ],
        },
    )
    m.create_entry(section="code", title="A", body="aaa cli tool debugger")
    m.create_entry(section="frontier", title="B", body="bbb")
    ov = m.overview()
    assert ov["ok"]
    assert ov["manual_code"] == 1
    assert ov["manual_frontier"] == 1
    assert ov["manual_total"] == 2
    assert ov["total_pages"] == 5

    created = m.list_entries(section="code")["items"][0]
    got = m.get_entry(path=created["path"])
    assert got["title"] == "A"
    assert "aaa" in got["body"]

    m.update_entry(path=created["path"], title="A改", body="新正文", category="精选列表")
    listed = m.list_entries(section="code")
    assert listed["items"][0]["title"] == "A改"
    assert listed["items"][0]["category"] == "精选列表"
    assert listed["items"][0]["path"].startswith("02_frameworks/awesome/")

    with pytest.raises(ValueError):
        m.update_entry(path="02_frameworks/other.md", title="x", body="y")


def test_upload_md_txt(tmp_path, monkeypatch):
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "02_frameworks" / "data-pipeline").mkdir(parents=True)
    from services import admin_wiki_entries as m

    monkeypatch.setattr(m, "_wiki_root", lambda: wiki)

    out = m.create_entry_from_upload(
        section="code",
        filename="note.md",
        raw_bytes="# 上传标题\n\n> 分类：数据与文档\n\n正文一段。\n".encode("utf-8"),
    )
    assert out["ok"]
    assert out["title"] == "上传标题"
    assert "/admin/" not in out["path"]
    listed = m.list_entries(section="code")
    assert listed["count"] == 1
    assert listed["items"][0]["category"] == "数据与文档"

    out2 = m.create_entry_from_upload(
        section="frontier",
        filename="plain.txt",
        raw_bytes="纯文本内容足够长。".encode("utf-8"),
        title="文本条目",
    )
    assert out2["ok"]
    assert "03_papers/zh/" in out2["path"]
    m.delete_entry(path=out2["path"])
    assert m.list_entries(section="frontier")["count"] == 0

    with pytest.raises(ValueError):
        m.create_entry_from_upload(
            section="code",
            filename="bad.exe",
            raw_bytes=b"MZ",
        )
