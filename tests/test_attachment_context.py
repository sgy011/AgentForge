# -*- coding: utf-8 -*-
"""上传附件内容注入对话上下文（修复「上传了但智能读不到」）。"""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest


def _docx(path: Path, paragraphs) -> None:
    body = "".join(f"<w:p>{p}</w:p>" for p in paragraphs)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
        z.writestr("word/document.xml", f"<w:document>{body}</w:document>")


@pytest.fixture()
def attach_env(tmp_path, monkeypatch):
    """把 WORKSPACE 指向临时目录，并关掉视觉识别（避免联网）。"""
    from services import attachment_context as ac

    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("AGENT_ATTACH_VISION", "0")
    # 模块级常量在 import 时固化，这里直接改写
    monkeypatch.setattr(ac, "WORKSPACE", tmp_path, raising=False)
    monkeypatch.setattr(ac, "VISION_ENABLED", False, raising=False)
    up = tmp_path / "uploads"
    up.mkdir(parents=True, exist_ok=True)
    return ac, up


def test_parse_paths_dedup(attach_env):
    ac, up = attach_env
    a, b = up / "a.txt", up / "b.txt"
    paths = ac.parse_attachment_paths(
        f"文件路径: {a}\n文件路径: {b}\n文件路径: {a}\n看看"
    )
    assert paths == [str(a), str(b)]


def test_text_and_docx_and_zip(attach_env):
    ac, up = attach_env
    (up / "报告.txt").write_text("Q1 120万，Q2 180万", encoding="utf-8")
    _docx(up / "文档.docx", ["第一章 机器学习入门。", "监督与无监督的区别。"])
    with zipfile.ZipFile(up / "包.zip", "w") as z:
        z.writestr("a.txt", "第一条数据")

    msg = "\n".join(
        f"文件路径: {up / n}" for n in ("报告.txt", "文档.docx", "包.zip")
    ) + "\n总结这些文件"
    block, metas = ac.build_attachment_context(msg)
    assert block and "Q1 120万" in block
    assert "第一章 机器学习入门" in block
    assert "a.txt" in block and "第一条数据" in block
    assert all(m["ok"] for m in metas), metas


def test_reject_outside_workspace(attach_env):
    ac, up = attach_env
    outside = Path(__file__).resolve().parents[1] / "README.md"
    info = ac.read_attachment(str(outside))
    # 不在 workspace 内 → 拒绝读取，且不带出内容
    assert not info.get("text")
    if outside.exists():
        assert "workspace" in (info.get("note") or "")


def test_image_without_vision_hint(attach_env):
    ac, up = attach_env
    img = up / "图.png"
    img.write_bytes(bytes.fromhex("89504e470d0a1a0a") + b"x" * 20)
    block, metas = ac.build_attachment_context(f"文件路径: {img}\n这是什么")
    assert "scan_document" in block
    assert metas and metas[0]["kind"] == "image"


def test_missing_file_note(attach_env):
    ac, up = attach_env
    info = ac.read_attachment(str(up / "不存在.txt"))
    assert info["ok"] is False and "不存在" in (info.get("note") or "")


def test_truncation(attach_env, monkeypatch):
    ac, up = attach_env
    monkeypatch.setattr(ac, "MAX_CHARS_PER_FILE", 100, raising=False)
    p = up / "长.txt"
    p.write_text("甲乙丙丁" * 500, encoding="utf-8")
    info = ac.read_attachment(str(p))
    assert info["ok"] and info["truncated"] is True
    assert len(info["text"]) <= 100


def test_total_cap(attach_env, monkeypatch):
    ac, up = attach_env
    monkeypatch.setattr(ac, "MAX_CHARS_TOTAL", 300, raising=False)
    for i in range(4):
        (up / f"f{i}.txt").write_text("数据行 " * 200, encoding="utf-8")
    msg = "\n".join(f"文件路径: {up / f'f{i}.txt'}" for i in range(4))
    block, metas = ac.build_attachment_context(msg)
    assert len(metas) == 4
    # 后面的附件被总量上限省略
    assert "已省略" in block


def test_tool_read_uploaded_file(attach_env):
    from tools import research

    ac, up = attach_env
    (up / "x.txt").write_text("工具读取到的正文", encoding="utf-8")
    out = research.read_uploaded_file(str(up / "x.txt"))
    assert out["ok"] is True and "工具读取到的正文" in out["content"]
    bad = research.read_uploaded_file("")
    assert bad["ok"] is False
