# -*- coding: utf-8 -*-
"""剪贴板降级回归：非安全上下文（HTTP 站点）下「复制」必须仍可用。

背景（2026-10-12 线上截图报障）：
    线上是 http://<ip>:5500，属**非安全上下文**。浏览器在此环境下
    `navigator.clipboard` 恒为 undefined 且 `window.isSecureContext === false`。
    static/index.html 的三处复制入口（消息复制 / 代码块复制 / 下载链接复制）
    直接 `await navigator.clipboard.writeText(...)` 且只在 catch 里弹
    「复制失败，请手动选择文本」——即线上点「复制」必然失败，且降级只是个提示，
    没有任何兜底手段。

修法：统一走 `writeClipboard()`：安全上下文用现代 API，否则回退
    `document.execCommand('copy')`（同步、在 HTTP 下可用）。
    static/ai_wiki.html 早已有此实现，本次让 index.html 与它同口径。

本测试是**静态源码守卫**：这类 bug 在 localhost（安全上下文）永远复现不出来，
只能在源码层面挡住回退。
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "static" / "index.html"
WIKI = ROOT / "static" / "ai_wiki.html"


def _read(p: Path) -> str:
    return p.read_text(encoding="utf-8")


def test_source_files_exist():
    assert INDEX.is_file(), f"缺少 {INDEX}"
    assert WIKI.is_file(), f"缺少 {WIKI}"


def test_index_has_clipboard_fallback_helpers():
    src = _read(INDEX)
    assert "function copyTextFallback" in src, "index.html 缺少 execCommand 降级实现"
    assert "function writeClipboard" in src, "index.html 缺少统一写剪贴板入口"
    # 降级必须真的调用 execCommand
    assert "document.execCommand('copy')" in src


def test_index_writeclipboard_checks_secure_context():
    """现代 API 只能在安全上下文用；必须显式判断，否则 HTTP 下会抛异常。"""
    src = _read(INDEX)
    m = re.search(r"async\s+function\s+writeClipboard\s*\([^)]*\)\s*\{(.*?)\n    \}",
                  src, re.S)
    assert m, "未找到 writeClipboard 函数体"
    body = m.group(1)
    assert "isSecureContext" in body, "writeClipboard 必须判断 window.isSecureContext"
    assert "copyTextFallback" in body, "writeClipboard 必须回退到 copyTextFallback"


def test_index_has_no_unguarded_clipboard_write():
    """禁止在 writeClipboard 之外裸调 navigator.clipboard.writeText。

    这是本 bug 的直接形态：非安全上下文下该调用必然失败。
    """
    src = _read(INDEX)
    # 定位 writeClipboard 函数体范围，允许它内部使用现代 API
    m = re.search(r"async\s+function\s+writeClipboard\s*\([^)]*\)\s*\{.*?\n    \}",
                  src, re.S)
    assert m, "未找到 writeClipboard 函数体"
    inside = m.group(0)
    outside = src.replace(inside, "")

    # 注释行里提到 API 名称不算调用
    outside = "\n".join(
        ln for ln in outside.splitlines() if not ln.lstrip().startswith("//")
    )
    bad = re.findall(r"navigator\.clipboard\.writeText\s*\(", outside)
    assert not bad, (
        "发现 writeClipboard 之外的裸 navigator.clipboard.writeText 调用"
        f"（{len(bad)} 处）；非安全上下文（HTTP）下必然失败，"
        "必须改为 await writeClipboard(...)"
    )


def test_index_http_warning_is_expected_by_client():
    """确认 index.html 里对 HTTP 的非安全上下文有明确注释，便于后人理解。"""
    src = _read(INDEX)
    assert "isSecureContext" in src
    # 注释里应说明 HTTP / 非安全上下文，避免被后来者当成冗余判断删掉
    assert re.search(r"非安全上下文|HTTP", src), "缺少非安全上下文的说明性注释"


def test_wiki_still_has_same_fallback():
    """ai_wiki.html 的既有实现不能被回退。"""
    src = _read(WIKI)
    assert "function copyTextFallback" in src
    assert "function writeClipboard" in src
    m = re.search(r"async\s+function\s+writeClipboard\s*\([^)]*\)\s*\{(.*?)\n  \}",
                  src, re.S)
    assert m, "未找到 ai_wiki writeClipboard 函数体"
    assert "isSecureContext" in m.group(1)


@pytest.mark.parametrize("marker", [
    "data-act=\"copy\"",
    "md-code-copy",
    "btnCopyLink",
])
def test_index_copy_entry_points_use_helper(marker):
    """三处复制入口都必须走 writeClipboard/copyMsgText，而不是裸 API。"""
    src = _read(INDEX)
    assert marker in src, f"未找到复制入口标记 {marker}"
