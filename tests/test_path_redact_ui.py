# -*- coding: utf-8 -*-
"""面向用户的文案不得暴露服务器绝对路径。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def test_redact_boot_upload_path():
    from services.cosight_bridge import _redact_paths_for_ui

    src = (
        "正在执行：对上传的简历 "
        "(/boot/SGY/ToolStack/workspace/users/5/uploads/简历.pdf) "
        "进行原版式保留的优化"
    )
    out = _redact_paths_for_ui(src)
    assert "/boot/" not in out
    assert "ToolStack" not in out
    assert "users/5" not in out
    assert "简历.pdf" in out


def test_redact_keeps_api_download():
    from services.cosight_bridge import _redact_paths_for_ui

    s = "- [个人简历_优化.docx](/api/download/%E4%B8%AA%E4%BA%BA%E7%AE%80%E5%8E%86_%E4%BC%98%E5%8C%96.docx)"
    assert _redact_paths_for_ui(s) == s


def test_plan_to_dict_redacts_step_text():
    from services.cosight_bridge import _plan_to_dict

    class P:
        title = "优化 /boot/SGY/ToolStack/workspace/users/5/uploads/简历.pdf"
        steps = ["处理 /boot/SGY/ToolStack/workspace/users/5/uploads/个人简历.docx"]
        step_statuses = {steps[0]: "in_progress"}
        step_notes = {}
        result = ""

    d = _plan_to_dict(P())
    assert "/boot/" not in d["title"]
    assert "简历.pdf" in d["title"]
    assert "/boot/" not in d["steps"][0]["text"]
    assert "个人简历.docx" in d["steps"][0]["text"]


def test_frontend_has_redact_helper():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "function redactPathsForUi" in html
    assert "appendProcessNote" in html
    # 处理过程笔记必须走脱敏
    body = html.split("function appendProcessNote", 1)[1].split("function ", 1)[0]
    assert "redactPathsForUi" in body


def test_footer_keeps_download_when_body_had_same_file(tmp_path, monkeypatch):
    """正文里已有同名下载链时，最终文档仍必须能出按钮（不能去重成空）。"""
    from services import cosight_bridge as B
    from services import deliverables
    import config

    deliverables.clear()
    dl = tmp_path / "downloads"
    dl.mkdir()
    monkeypatch.setattr(config, "user_download_dir", lambda uid=None: dl, raising=False)
    f = dl / "个人简历_优化_10.docx"
    f.write_bytes(b"PK")
    deliverables.register(f, kind="resume", format_preserved=True, user_id=1)

    body = (
        "简历已生成 Word（保留原版式）："
        "[个人简历_优化_10.docx](/api/download/%E4%B8%AA%E4%BA%BA%E7%AE%80%E5%8E%86_%E4%BC%98%E5%8C%96_10.docx)\n\n"
        "## 本次主要优化点\n\n- 已改写\n"
    )
    out = B._prefer_clean_reply(
        tmp_path,
        body,
        user_id=1,
        question="优化简历并导出 Word",
        since_ts=0.0,
    )
    assert "## 最终文档" in out
    assert "/api/download/" in out
    # 正文里的重复下载链应被摘掉，只留最终文档一处
    before, _, after = out.partition("## 最终文档")
    assert "/api/download/" not in before
    assert "/api/download/" in after
    deliverables.clear()
