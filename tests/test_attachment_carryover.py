# -*- coding: utf-8 -*-
"""多轮对话附件复用：本轮没带附件时，沿用最近一轮的附件。

背景（真实反馈）：用户在群里看板说「重新按照模板编写」，
Agent 回「请把要填写的内容稿（内容文档）和模板文件都上传给我」——
尽管这两个文件上一轮刚被处理过。

根因：前端把附件拼成「文件路径: xxx」文本行塞进**当轮**消息，
下一轮不带附件时，那条消息里既没有路径也没有内容。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from services.attachment_context import (  # noqa: E402
    parse_attachment_paths,
    recent_attachment_paths,
)

P1 = "workspace/uploads/实验七_a96e57.docx"
P2 = "workspace/uploads/实验七模板_b48657.docx"


def _hist(*contents: str) -> list:
    out = []
    for i, c in enumerate(contents):
        out.append({"role": "user" if i % 2 == 0 else "assistant", "content": c})
    return out


def test_parse_basic():
    msg = f"按模板编写\n文件路径: {P1}\n文件路径: {P2}"
    assert parse_attachment_paths(msg) == [P1, P2]


def test_parse_dedup_and_order():
    msg = f"文件路径: {P1}\n文件路径: {P2}\n文件路径: {P1}"
    assert parse_attachment_paths(msg) == [P1, P2]


def test_parse_variants():
    assert parse_attachment_paths("文件：a.docx") == ["a.docx"]
    assert parse_attachment_paths("附件: `b.docx`") == ["b.docx"]
    assert parse_attachment_paths("没有附件") == []


def test_carryover_from_previous_turn():
    """上一轮带附件、本轮纯文字 → 应继承上一轮的附件。"""
    h = _hist(
        f"按模板编写\n文件路径: {P1}\n文件路径: {P2}",
        "模板填表已完成！",
        "重新按照模板编写",
    )
    assert recent_attachment_paths(h) == [P1, P2]


def test_no_carryover_when_current_turn_has_attachments():
    """本轮自己带了附件 → 不该去翻历史（由 build_attachment_context 优先用本轮）。"""
    h = _hist(
        f"第一次\n文件路径: /old/a.docx",
        "好的",
        f"第二次\n文件路径: {P1}",
    )
    # recent_attachment_paths 只负责「回溯」，本轮有附件时其返回值不会被采用；
    # 这里断言它仍能正确拿到最近一轮的（即本轮自己）
    assert recent_attachment_paths(h) == [P1]


def test_no_carryover_beyond_window():
    """超出回溯窗口的附件不应被继承（避免误用很早以前上传的文件）。"""
    h = [
        {"role": "user", "content": f"很久以前\n文件路径: {P1}"},
        {"role": "assistant", "content": "好的"},
        {"role": "user", "content": "第一句"},
        {"role": "assistant", "content": "嗯"},
        {"role": "user", "content": "第二句"},
        {"role": "assistant", "content": "嗯"},
        {"role": "user", "content": "现在这句"},
    ]
    assert recent_attachment_paths(h) == []


def test_empty_history():
    assert recent_attachment_paths([]) == []
    assert recent_attachment_paths(None) == []


def test_history_without_any_attachment():
    h = _hist("你好", "你好呀", "帮我写个函数")
    assert recent_attachment_paths(h) == []


def test_build_context_falls_back_to_history(monkeypatch):
    """build_attachment_context：本轮无附件 → 用历史附件，并标记 inferred。"""
    from services import attachment_context as AC

    called = {}

    def _fake_read(raw):
        called.setdefault("paths", []).append(raw)
        return {
            "name": Path(raw).name,
            "path": raw,
            "size": 100,
            "kind": "docx",
            "ok": True,
            "text": f"正文({Path(raw).name})",
            "truncated": False,
            "note": "",
        }

    monkeypatch.setattr(AC, "read_attachment", _fake_read)

    h = _hist(f"按模板编写\n文件路径: {P1}\n文件路径: {P2}", "已完成", "重新按模板编写")
    block, metas = AC.build_attachment_context("重新按模板编写", history=h)

    assert called["paths"] == [P1, P2], "没有回退到历史附件"
    assert all(m["inferred"] is True for m in metas), metas
    assert "不要要求用户重新上传" in block, "缺少『不要要求用户重传』的指令"
    assert "本次消息未带新附件" in block


def test_build_context_prefers_current_turn(monkeypatch):
    """本轮带了附件 → 用本轮的，且 inferred=False。"""
    from services import attachment_context as AC

    def _fake_read(raw):
        return {
            "name": Path(raw).name,
            "path": raw,
            "size": 100,
            "kind": "docx",
            "ok": True,
            "text": "正文",
            "truncated": False,
            "note": "",
        }

    monkeypatch.setattr(AC, "read_attachment", _fake_read)
    h = _hist(f"旧\n文件路径: /old/x.docx", "好的")

    block, metas = AC.build_attachment_context(f"新\n文件路径: {P1}", history=h)
    assert [m["path"] for m in metas] == [P1]
    assert metas[0]["inferred"] is False
    assert "不要要求用户重新上传" not in block


def test_build_context_no_attachment_anywhere(monkeypatch):
    from services import attachment_context as AC

    block, metas = AC.build_attachment_context("普通问题", history=_hist("你好"))
    assert block == "" and metas == []


# ────────────────────────────────────────────────────────────────
# 路径解析加固：真实形态覆盖（原实现用行锚定，首行带正文/同行多路径会漏）
# ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "text,expected",
    [
        # 前端标准形态
        (
            "按模板编写\n文件路径: workspace/uploads/a.docx\n文件路径: workspace/uploads/b.docx",
            ["workspace/uploads/a.docx", "workspace/uploads/b.docx"],
        ),
        # 首行与正文同行（原行锚定会漏掉这个）
        (
            "帮我处理 文件路径: workspace/uploads/a.docx\n文件路径: workspace/uploads/b.docx",
            ["workspace/uploads/a.docx", "workspace/uploads/b.docx"],
        ),
        # 同行挤多个（原实现会把第二个路径吞进第一个）
        ("文件路径: a.docx 文件路径: b.docx", ["a.docx", "b.docx"]),
        ("文件路径: a.docx 文件路径: b.docx 附件: c.docx", ["a.docx", "b.docx", "c.docx"]),
        # 含空格的路径不能被 \S+ 截断
        (
            "文件路径: workspace/uploads/实验七 模板.docx",
            ["workspace/uploads/实验七 模板.docx"],
        ),
        # Windows 反斜杠路径
        (
            r"文件路径: D:/Dj/agent/workspace/uploads/a.docx",
            ["D:/Dj/agent/workspace/uploads/a.docx"],
        ),
        ("文件路径: `workspace/a.docx`", ["workspace/a.docx"]),
        ("附件: a.docx\n文件：b.docx", ["a.docx", "b.docx"]),
        ("文本\n文件路径: workspace/uploads/a.docx", ["workspace/uploads/a.docx"]),
        # 路径后跟说明文字，说明不该被吞进路径
        ("文件路径: a.docx\n请把它转成 PDF", ["a.docx"]),
        ("你好，帮我写代码", []),
        ("", []),
    ],
)
def test_parse_attachment_paths_real_world_shapes(text, expected):
    assert parse_attachment_paths(text) == expected


def test_parse_keeps_order_and_dedups():
    s = "文件路径: a.docx\n文件路径: b.docx\n文件路径: a.docx"
    assert parse_attachment_paths(s) == ["a.docx", "b.docx"]


# ══════════════════════════════════════════════════════════════════
# 话题延续性判断：换话题时不应再塞上一轮附件「全文」
# ══════════════════════════════════════════════════════════════════
import services.attachment_context as AC  # noqa: E402


@pytest.mark.parametrize(
    "text, expected",
    [
        # —— 续作：应注入全文 ——
        ("重新按照模板编写", True),
        ("把它导出成 PDF", True),
        ("这份再改一下格式", True),
        ("上面那份的第三步展开写", True),
        ("两者能合并吗", True),          # 有文件指代，即使是疑问句
        ("导出PDF", True),                # 极短指令
        ("把 TWO 份都转成 PDF", True),
        # —— 换话题：只给清单提醒 ——
        ("Python 里 list 和 tuple 的区别是什么？", False),
        ("介绍一下什么是 Transformer", False),
        ("讲讲 TCP 三次握手的原理", False),
        ("今天天气怎么样？", False),
        ("如何写一个装饰器？", False),
        ("帮我写一首关于秋天的诗", False),  # 既无指代也无续作动作
    ],
)
def test_looks_like_followup(text, expected):
    assert AC.looks_like_followup(text) is expected


def test_listing_mode_skips_full_text(tmp_path, monkeypatch):
    """换话题时：仍要知道有哪些文件（不必重传），但不得注入正文。"""
    monkeypatch.setattr(AC, "WORKSPACE", tmp_path)
    doc = tmp_path / "实验七.docx"
    doc.write_bytes(b"PK\x03\x04" + b"secret-body" * 500)  # 足够长，便于识别

    # 上一轮带附件，本轮换成完全无关的知识问答
    hist = _hist(
        f"按模板编写\n文件路径: {doc}\n文件路径: {doc}",
        "填好了",
        "Python 里 list 和 tuple 的区别是什么？",
    )
    block, metas = AC.build_attachment_context(
        "Python 里 list 和 tuple 的区别是什么？", history=hist
    )

    assert metas, "换话题也应保留文件清单，避免用户被要求重传"
    assert all(m["mode"] == "listing" for m in metas)
    assert "secret-body" not in block, "换话题时不该注入附件正文"
    assert doc.name in block, "清单里应能看到文件名"


def test_followup_keeps_full_text(tmp_path, monkeypatch):
    """明确续作时保持原行为：注入正文。"""
    monkeypatch.setattr(AC, "WORKSPACE", tmp_path)
    doc = tmp_path / "报告.txt"
    doc.write_text("这是报告正文里的独特标记 XYZ-42", encoding="utf-8")

    hist = _hist(
        f"总结一下\n文件路径: {doc}",
        "好的",
        "再详细一点",
    )
    block, metas = AC.build_attachment_context("再详细一点", history=hist)
    assert all(m["mode"] == "full" for m in metas)
    assert "XYZ-42" in block, "续作时应注入真实正文"


def test_this_round_attachment_always_full(tmp_path, monkeypatch):
    """本轮自带附件 → 无论措辞如何都要注入正文。"""
    monkeypatch.setattr(AC, "WORKSPACE", tmp_path)
    doc = tmp_path / "报告.txt"
    doc.write_text("正文标记 ABC-99", encoding="utf-8")

    block, metas = AC.build_attachment_context(
        f"这份讲了什么？\n文件路径: {doc}", history=[]
    )
    assert all(m["mode"] == "full" for m in metas)
    assert all(m["inferred"] is False for m in metas)
    assert "ABC-99" in block
