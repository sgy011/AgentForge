# -*- coding: utf-8 -*-
"""社区评论附图：schema / add_reply / 读取 / 删除清理。"""
from __future__ import annotations
from pathlib import Path
import pytest


@pytest.fixture()
def community(tmp_path, monkeypatch):
    from services import local_community as lc

    db = tmp_path / "community.db"
    attach = tmp_path / "attach"
    attach.mkdir()
    monkeypatch.setattr(lc, "COMMUNITY_DB", db)
    monkeypatch.setattr(lc, "ATTACH_DIR", attach)
    lc.init_db()
    return lc


def _make_png(path: Path) -> Path:
    # 最小合法 PNG
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01"
        b"\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00\x00"
        b"\x00\x0cIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N"
        b"\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    return path


def test_add_reply_with_images(community, tmp_path):
    lc = community
    pid = lc.create_post(
        user_id=1, author="Alice", title="t", body="body", category="其他"
    )
    img1 = _make_png(tmp_path / "a.png")
    img2 = _make_png(tmp_path / "b.png")
    rid = lc.add_reply(
        post_id=pid,
        user_id=2,
        author="Bob",
        body="看图",
        images=[
            {"name": "a.png", "path": str(img1)},
            {"name": "b.png", "path": str(img2)},
        ],
    )
    assert rid > 0
    post = lc.get_post(pid, viewer_id=1)
    assert post is not None
    roots = post["replies"]
    assert len(roots) == 1
    assert roots[0]["body"] == "看图"
    assert len(roots[0]["images"]) == 2
    assert roots[0]["images"][0]["url"].endswith("/images/0")
    got = lc.reply_image_abs_path(rid, 0)
    assert got is not None
    assert got[0].is_file()
    got2 = lc.reply_image_abs_path(rid, 1)
    assert got2 is not None


def test_reply_image_only(community, tmp_path):
    lc = community
    pid = lc.create_post(
        user_id=1, author="Alice", title="t", body="body", category="其他"
    )
    img = _make_png(tmp_path / "only.png")
    rid = lc.add_reply(
        post_id=pid,
        user_id=2,
        author="Bob",
        body="",
        images=[{"name": "only.png", "path": str(img)}],
    )
    post = lc.get_post(pid)
    assert post["replies"][0]["body"] == "[图片]"
    assert len(post["replies"][0]["images"]) == 1
    assert rid > 0


def test_delete_reply_cleans_images(community, tmp_path):
    lc = community
    pid = lc.create_post(
        user_id=1, author="Alice", title="t", body="body", category="其他"
    )
    img = _make_png(tmp_path / "del.png")
    path = str(img)
    rid = lc.add_reply(
        post_id=pid,
        user_id=1,
        author="Alice",
        body="x",
        images=[{"name": "del.png", "path": path}],
    )
    assert Path(path).is_file()
    assert lc.delete_reply(rid, 1)
    assert not Path(path).exists()


def test_empty_reply_rejected(community):
    lc = community
    pid = lc.create_post(
        user_id=1, author="Alice", title="t", body="body", category="其他"
    )
    with pytest.raises(ValueError):
        lc.add_reply(post_id=pid, user_id=2, author="Bob", body="", images=[])


def test_reply_file_attachment(community, tmp_path):
    lc = community
    pid = lc.create_post(
        user_id=1, author="Alice", title="t", body="body", category="其他"
    )
    doc = tmp_path / "note.pdf"
    doc.write_bytes(b"%PDF-1.4 test")
    rid = lc.add_reply(
        post_id=pid,
        user_id=2,
        author="Bob",
        body="",
        attachment={"name": "note.pdf", "path": str(doc)},
    )
    post = lc.get_post(pid)
    r0 = post["replies"][0]
    assert r0["body"] == "[附件]"
    assert r0["attachment_name"] == "note.pdf"
    assert r0["attachment_url"].endswith("/download")
    got = lc.reply_attachment_abs_path(rid)
    assert got is not None and got[0].is_file()
