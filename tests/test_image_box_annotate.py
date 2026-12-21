# -*- coding: utf-8 -*-
"""图片加框：意图判定 + mark_step 过早拦截 + 确定性兜底。"""
from __future__ import annotations

import zipfile
from pathlib import Path

import numpy as np
import pytest

from services import cosight_bridge as B
from services import image_box_annotate as IBA
from vendor.cosight.cosight_app.cosight.tool.act_toolkit import (
    ActToolkit,
    is_mark_step_rejected,
    is_premature_blocked,
    is_premature_completed,
)


# 线上原话（勿改）
Q = (
    "\u628a\u6587\u4ef6\u5939\u91cc\u9762\u4e0e\u5f90\u653f\u5174\u76f8\u5173\u7684"
    "\u52a0\u5206\u6750\u6599\u6309\u7167\u56fe\u7247\u6837\u5b50\u6846\u8d77\u6765"
    "\u8fd4\u56de\u6846\u597d\u7684\u56fe\u7247"
)


def test_image_box_intent_and_zip_export():
    assert "\u6846\u8d77\u6765" in Q  # 框起来
    assert B._is_image_box_annotate_question(Q) is True
    assert B._user_wants_export_files(Q, []) is True
    fmt, exts = B._export_formats_for_question(Q, [])
    assert fmt == "zip"
    assert exts == (".zip",)


def test_premature_completed_inventory_only():
    notes = (
        "\u3010\u672c\u6b65\u76ee\u6807\u3011\u6309\u6837\u56fe\u7ed9\u5f90\u653f\u5174"
        "\u52a0\u5206\u6750\u6599\u52a0\u7ea2\u6846\u3002"
        "\u3010\u5df2\u5b8c\u6210\u30111) \u5df2\u89e3\u538b 2.zip \u5171 27 \u5f20\uff1b"
        "2) \u6837\u5f0f\u5df2\u89e3\u6790\uff1b\u7ed9\u51fa\u56fe\u7247\u6e05\u5355\u3002"
    )
    assert is_premature_completed("completed", notes) is True
    assert is_premature_blocked("blocked", notes + " \u6682\u6807 blocked\uff0c\u5f85\u6267\u884c") is True


def test_completed_with_zip_path_allowed():
    notes = (
        "\u5df2\u753b\u6846 6 \u5f20\uff0c\u6253\u5305 downloads/xu_zhengxing_boxed.zip\uff0c"
        "\u542b e451_\u6846\u9009.png"
    )
    assert is_premature_completed("completed", notes) is False


def test_toolkit_rejects_premature_completed():
    class _P:
        def __init__(self):
            self.called = False

        def mark_step(self, *a, **k):
            self.called = True

    plan = _P()
    tk = ActToolkit(plan=plan)
    out = tk.mark_step(
        0,
        "completed",
        "\u5df2\u89e3\u538b 2.zip\uff0c\u6e05\u70b9\u5f90\u653f\u5174\u76f8\u5173\u6750\u6599"
        "\u6e05\u5355\uff0c\u6837\u56fe\u6837\u5f0f\u5df2\u89e3\u6790\u3002",
    )
    assert is_mark_step_rejected(out)
    assert plan.called is False


def test_process_response_continues_after_reject(monkeypatch):
    from vendor.cosight.cosight_app.cosight.agent.base.base_agent import BaseAgent

    agent = object.__new__(BaseAgent)
    results = [
        {
            "role": "tool",
            "name": "mark_step",
            "tool_call_id": "x",
            "content": "\u5df2\u62d2\u7edd mark_step(completed)\uff1a\u7b14\u8bb0\u53ea\u6709\u6e05\u70b9",
        }
    ]
    monkeypatch.setattr(agent, "_execute_tool_calls", lambda *a, **k: results)

    class _Resp:
        content = ""
        tool_calls = [{"id": "x", "function": {"name": "mark_step", "arguments": "{}"}}]
        reasoning_content = None

    messages = []
    out, skipped = agent._process_response(_Resp(), messages, step_index=1)
    assert out is None
    assert skipped is False
    assert any(
        m.get("role") == "user"
        and "execute_code" in (m.get("content") or "")
        for m in messages
    )


def test_repair_adopts_existing_zip(tmp_path):
    up = tmp_path / "uploads"
    dl = tmp_path / "downloads"
    ws = tmp_path / "ws"
    up.mkdir()
    dl.mkdir()
    ws.mkdir()
    z = dl / "xu_zhengxing_boxed.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("README.txt", "ok")
        zf.writestr("a_boxed.png", b"fake")
    pubs = IBA.repair_image_box_annotate(
        work_space=ws, upload_dir=up, download_dir=dl, question=Q
    )
    assert pubs
    assert (ws / "downloads" / "xu_zhengxing_boxed.zip").is_file()


def test_repair_draws_known_boxes(tmp_path):
    cv2 = pytest.importorskip("cv2")
    up = tmp_path / "uploads"
    dl = tmp_path / "downloads"
    ws = tmp_path / "ws"
    up.mkdir()
    dl.mkdir()
    ws.mkdir()
    name = "e451319da5b90a6cf208ec59ec5d8540_720.png"
    img = np.zeros((1706, 1280, 3), dtype=np.uint8)
    img[:] = (240, 240, 240)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    raw = tmp_path / name
    buf.tofile(str(raw))
    zpath = up / "2.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.write(raw, arcname=f"2/{name}")
    pubs = IBA.repair_image_box_annotate(
        work_space=ws, upload_dir=up, download_dir=dl, question=Q
    )
    assert pubs
    out_zip = dl / "xu_zhengxing_boxed.zip"
    assert out_zip.is_file()
    with zipfile.ZipFile(out_zip) as zf:
        names = zf.namelist()
    assert any("\u6846\u9009" in n or "boxed" in n.lower() for n in names)
