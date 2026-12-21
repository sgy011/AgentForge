# -*- coding: utf-8 -*-
"""业务入口必须默认走原位保版式，而不是直接抽字重排版。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from docx import Document
from docx.shared import Pt


def _tiny_resume(tmp_path: Path) -> Path:
    doc = Document()
    p = doc.add_paragraph()
    r = p.add_run("石国耀")
    r.font.size = Pt(16)
    r.font.bold = True
    doc.add_paragraph("电话：17780733091")
    doc.add_paragraph("自我评价")
    doc.add_paragraph("具备全链路工程化能力。")
    path = tmp_path / "个人简历.docx"
    doc.save(str(path))
    return path


def test_optimize_resume_docx_uses_inplace_by_default(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_RESUME_ASPOSE", raising=False)
    src = _tiny_resume(tmp_path)
    out_bytes = src.read_bytes()  # layout-identical bytes for finish path
    calls = {"inplace": 0, "text_rewrite": 0}

    def _fake_inplace(path, *, request_text, llm_call, instructions=""):
        calls["inplace"] += 1
        assert path == src
        assert "版式" in request_text or "块" in request_text
        assert callable(llm_call)
        return out_bytes, "- 已原位优化自我评价", {"blocks": 4, "changed": 1}

    def _boom_text_rewrite(*_a, **_k):
        calls["text_rewrite"] += 1
        raise AssertionError("不应回退到抽字重排版")

    with patch("tools.docx_inplace_fill.optimize_docx_inplace", _fake_inplace), patch(
        "tools.research.DASHSCOPE_API_KEY", "test-key"
    ), patch("tools.research.DOWNLOAD_DIR", tmp_path):
        from tools.research import _optimize_resume_on_uploaded_docx

        # 避免真实 LLM：inplace 被 patch；若仍走 text rewrite 会炸
        with patch(
            "tools.research.analyze_project_or_resume", _boom_text_rewrite
        ):
            result = _optimize_resume_on_uploaded_docx(
                src, instructions="保留原版式，突出后端"
            )

    assert calls["inplace"] == 1
    assert calls["text_rewrite"] == 0
    assert result.get("format_preserved") is True
    assert result.get("ok") is True
    assert Path(result["docx_path"]).is_file()
    assert "保留原模板版式" in (result.get("message") or "")


def test_optimize_resume_docx_falls_back_when_inplace_fails(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENT_RESUME_ASPOSE", raising=False)
    src = _tiny_resume(tmp_path)

    def _fail_inplace(*_a, **_k):
        raise RuntimeError("mock inplace fail")

    def _fake_rewrite(*_a, **_k):
        return {
            "ok": True,
            "message": "已生成优化简历",
            "format_preserved": False,
            "docx_filename": "x.docx",
        }

    with patch("tools.docx_inplace_fill.optimize_docx_inplace", _fail_inplace), patch(
        "tools.research.DASHSCOPE_API_KEY", "test-key"
    ), patch(
        "tools.research.analyze_project_or_resume", _fake_rewrite
    ), patch(
        "tools.research._extract_docx_text_python",
        return_value="姓名\n电话\n自我评价\n具备工程化能力，能独立完成需求分析与落地。" * 2,
    ):
        from tools.research import _optimize_resume_on_uploaded_docx

        result = _optimize_resume_on_uploaded_docx(src)

    assert result.get("format_preserved") is False
    assert result.get("fallback_from_inplace") is True
    assert "RuntimeError" in (result.get("message") or "")
