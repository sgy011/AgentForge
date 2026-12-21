# -*- coding: utf-8 -*-
"""阶段 3 · 内容治理与附件审核验收（pytest 版）。

对应评估报告 P2-6：附件（ZIP / 文档）内部文本未纳入审核 —— 可绕开发布前审核。
"""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from services import attachment_moderation as am
from services import content_moderation as cm


# ── 文本审核（回归保护：此前已修复「代课」漏拦）────────────────────
@pytest.mark.parametrize("bad", [
    "有没有人能帮我代课，价格好商量",
    "求代 课代签到服务",
    "出售四六级答案，包过",
    "加微信 ｖ信 刷单兼职日结",
])
def test_moderation_blocks_violations(bad):
    hit = cm.guard([bad], scene="pytest")
    assert hit and hit.get("blocked") is True, f"未拦截: {bad}"
    assert hit.get("label"), "命中后必须给出类别标签"


@pytest.mark.parametrize("ok", [
    "今天分享一个 Python 数据清洗的小技巧",
    "这门课的期末考试范围出来了，一起复习吧",
    "请问 FastAPI 的依赖注入怎么用？",
    "代",            # 单词不误伤
    "课代表",        # 正常词不误伤
])
def test_moderation_allows_clean(ok):
    assert cm.guard([ok], scene="pytest") is None, f"误伤: {ok}"


# ── 附件文本抽取 ───────────────────────────────────────────────────
def test_extract_plain_text(tmp_path):
    p = tmp_path / "a.md"
    p.write_text("hello 世界", encoding="utf-8")
    assert "hello" in am.extract_text(p)


def test_extract_docx(tmp_path):
    p = tmp_path / "d.docx"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("word/document.xml",
                    "<w:t>这是一段</w:t><w:t>正文内容</w:t>")
    text = am.extract_text(p)
    assert "正文内容" in text


def test_extract_zip_nested(tmp_path):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("readme.md", "项目说明：出售答案包过")
    p = tmp_path / "p.zip"
    p.write_bytes(inner.getvalue())
    assert "包过" in am.extract_text(p)


# ── 附件审核判定 ───────────────────────────────────────────────────
def test_scan_file_blocks_zip_with_violation(tmp_path):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("notes.txt", "需要代课的同学联系我")
    p = tmp_path / "bad.zip"
    p.write_bytes(inner.getvalue())
    hit = am.scan_file(p, "bad.zip", scene="attachment")
    assert hit and hit.get("blocked"), "ZIP 内部违规内容未被拦截"


def test_scan_file_allows_clean_file(tmp_path):
    p = tmp_path / "ok.txt"
    p.write_text("这是一份正常的课程笔记，讲解递归与动态规划。", encoding="utf-8")
    assert am.scan_file(p, "ok.txt") is None


def test_scan_skips_binary(tmp_path):
    p = tmp_path / "img.png"
    p.write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64)
    assert am.scan_file(p, "img.png") is None


def test_zip_bomb_guard(tmp_path):
    """解压限额生效：超多条目 / 超大条目不拖死进程。"""
    p = tmp_path / "many.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
        for i in range(am.ZIP_MAX_ENTRIES + 50):
            zf.writestr(f"f{i}.txt", "x" * 10)
    text = am.extract_text(p)
    assert text is not None  # 不抛异常即可（内部按条目数截断）


# ── 端到端：发帖携带违规附件必须被拒 ───────────────────────────────
def test_post_with_malicious_attachment_rejected(login_client):
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w") as zf:
        zf.writestr("readme.md", "提供代课代签到服务，联系我")
    files = {"attachment": ("share.zip", inner.getvalue(), "application/zip")}
    r = login_client.post(
        "/api/community/posts",
        data={"title": "分享一个项目", "body": "资料在这里", "category": "其他",
              "post_type": "share"},
        files=files,
    )
    assert r.status_code == 400, r.text
    body = r.json()
    assert body.get("blocked") is True
    assert body.get("where") == "attachment"


def test_post_with_clean_attachment_ok(login_client):
    files = {"attachment": ("notes.md", "# 课程笔记\n递归与动态规划入门\n".encode("utf-8"),
                            "text/markdown")}
    r = login_client.post(
        "/api/community/posts",
        data={"title": "分享我的课程笔记", "body": "整理不易，欢迎交流", "category": "其他",
              "post_type": "share"},
        files=files,
    )
    assert r.status_code == 200, r.text
    assert r.json().get("ok") is True
    pid = r.json()["id"]

    # 清理，避免污染临时社区库
    d = login_client.delete(f"/api/community/posts/{pid}")
    assert d.status_code in (200, 204), d.text


# ── 安全加固回归：超限请求体 ───────────────────────────────────────
def test_body_size_limit_middleware():
    """直接验证 BodySizeLimit 中间件（上传体积上限）。"""
    import asyncio

    from core.security import BodySizeLimitMiddleware

    class _App:
        async def __call__(self, scope, receive, send):
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"ok", "more_body": False})

    mw = BodySizeLimitMiddleware(_App(), max_bytes=1024)
    sent = []

    async def run() -> int:
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": True}

        async def send(msg):
            sent.append(msg)

        scope = {"type": "http", "method": "POST", "path": "/api/upload",
                 "headers": [(b"content-length", b"5000")], "client": ("1.1.1.1", 1)}
        await mw(scope, receive, send)
        return sent[0]["status"]

    assert asyncio.run(run()) == 413
    assert sent[0]["status"] == 413, "超大请求体未被拒绝"
