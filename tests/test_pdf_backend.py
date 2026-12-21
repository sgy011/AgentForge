# -*- coding: utf-8 -*-
"""docx→PDF 后端选择（Aspose 有证 > LibreOffice > Aspose 评估版）的回归测试。"""
from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from services import doc_gateway as G


@pytest.fixture(autouse=True)
def _reset_caches(monkeypatch):
    """每个用例都从干净状态出发：清 LibreOffice 探测缓存、重置许可证状态。"""
    monkeypatch.setattr(G, "_libreoffice_bin", None, raising=False)
    monkeypatch.setattr(G, "_license_applied", False, raising=False)
    monkeypatch.setattr(G, "_license_ok", None, raising=False)
    yield
    monkeypatch.setattr(G, "_libreoffice_bin", None, raising=False)


def _no_aspose(monkeypatch):
    monkeypatch.setattr(G, "aspose_importable", lambda: False)
    monkeypatch.setattr(G, "aspose_ready_for_output", lambda: False)
    monkeypatch.setattr(G, "apply_aspose_license", lambda: False)


def _eval_aspose(monkeypatch):
    """装了 Aspose 但没有正式许可证（评估版）。"""
    monkeypatch.setattr(G, "aspose_importable", lambda: True)
    monkeypatch.setattr(G, "apply_aspose_license", lambda: False)
    monkeypatch.setattr(G, "aspose_ready_for_output", lambda: True)


def _licensed_aspose(monkeypatch):
    monkeypatch.setattr(G, "aspose_importable", lambda: True)
    monkeypatch.setattr(G, "apply_aspose_license", lambda: True)
    monkeypatch.setattr(G, "aspose_ready_for_output", lambda: True)


def _with_lo(monkeypatch, path="/usr/bin/soffice"):
    monkeypatch.setattr(G, "libreoffice_available", lambda: True)
    monkeypatch.setattr(G, "_find_libreoffice", lambda: path)


def test_auto_prefers_licensed_aspose(monkeypatch):
    """有正式许可证时 Aspose 优先（保真度最高）。"""
    _licensed_aspose(monkeypatch)
    _with_lo(monkeypatch)
    monkeypatch.setattr(G, "DOC_PDF_BACKEND", "auto")
    assert G.resolve_pdf_engine() == "aspose"


def test_auto_falls_back_to_libreoffice_when_unlicensed(monkeypatch):
    """核心诉求：无许可证时不能产出带水印的 PDF，应改用 LibreOffice。"""
    _eval_aspose(monkeypatch)
    _with_lo(monkeypatch)
    monkeypatch.setattr(G, "DOC_PDF_BACKEND", "auto")
    assert G.resolve_pdf_engine() == "libreoffice"


def test_auto_last_resort_is_eval_aspose(monkeypatch):
    """两个开源条件都不满足时，退回评估版 Aspose（可用但带水印）。"""
    _eval_aspose(monkeypatch)
    monkeypatch.setattr(G, "libreoffice_available", lambda: False)
    monkeypatch.setattr(G, "_find_libreoffice", lambda: "")
    monkeypatch.setattr(G, "DOC_PDF_BACKEND", "auto")
    assert G.resolve_pdf_engine() == "aspose"


def test_no_backend_at_all(monkeypatch):
    _no_aspose(monkeypatch)
    monkeypatch.setattr(G, "libreoffice_available", lambda: False)
    monkeypatch.setattr(G, "_find_libreoffice", lambda: "")
    monkeypatch.setattr(G, "DOC_PDF_BACKEND", "auto")
    assert G.resolve_pdf_engine() == "python_docx"


def test_explicit_none_disables_pdf(monkeypatch):
    _licensed_aspose(monkeypatch)
    _with_lo(monkeypatch)
    monkeypatch.setattr(G, "DOC_PDF_BACKEND", "none")
    assert G.resolve_pdf_engine() == "python_docx"


def test_explicit_libreoffice_requires_binary(monkeypatch):
    _licensed_aspose(monkeypatch)
    monkeypatch.setattr(G, "libreoffice_available", lambda: False)
    monkeypatch.setattr(G, "_find_libreoffice", lambda: "")
    monkeypatch.setattr(G, "DOC_PDF_BACKEND", "libreoffice")
    with pytest.raises(RuntimeError, match="soffice"):
        G.resolve_pdf_engine()


def test_explicit_aspose_requires_install(monkeypatch):
    _no_aspose(monkeypatch)
    monkeypatch.setattr(G, "DOC_PDF_BACKEND", "aspose")
    with pytest.raises(RuntimeError, match="aspose-words"):
        G.resolve_pdf_engine()


def test_docx_tasks_use_aspose_when_eval_accepted(monkeypatch):
    """
    显式接受评估水印（ASPOSE_ALLOW_EVAL=1 由调用方打开）时才走 Aspose。
    前提是「评估版可用」这件事由 ASPOSE_ALLOW_EVAL 统一决定，而不是各分支各判一次。
    """
    _eval_aspose(monkeypatch)
    _with_lo(monkeypatch)
    monkeypatch.setattr(G, "DOC_ENGINE", "auto")
    assert G.resolve_engine("merge") == "aspose"
    assert G.resolve_engine("fill") == "aspose"


def _installed_but_rejected(monkeypatch):
    """装了 Aspose、无正式许可证，且显式 ASPOSE_ALLOW_EVAL=0（拒绝水印）。"""
    monkeypatch.setattr(G, "aspose_importable", lambda: True)
    monkeypatch.setattr(G, "apply_aspose_license", lambda: False)
    monkeypatch.setattr(G, "ASPOSE_ALLOW_EVAL", False)
    monkeypatch.setattr(G, "aspose_ready_for_output", lambda: False)


def test_docx_tasks_fall_back_when_eval_rejected(monkeypatch):
    """显式拒绝评估水印（ASPOSE_ALLOW_EVAL=0）且无许可证 → merge/fill 回退 python-docx。"""
    _installed_but_rejected(monkeypatch)
    _with_lo(monkeypatch)
    monkeypatch.setattr(G, "DOC_ENGINE", "auto")
    assert G.resolve_engine("merge") == "python_docx"
    assert G.resolve_engine("fill") == "python_docx"


def test_docx_tasks_use_aspose_when_licensed(monkeypatch):
    _licensed_aspose(monkeypatch)
    monkeypatch.setattr(G, "DOC_ENGINE", "auto")
    assert G.resolve_engine("merge") == "aspose"
    assert G.resolve_engine("fill") == "aspose"


def test_engine_status_exposes_pdf_fields(monkeypatch):
    _eval_aspose(monkeypatch)
    _with_lo(monkeypatch)
    monkeypatch.setattr(G, "DOC_PDF_BACKEND", "auto")
    st = G.engine_status()
    for key in (
        "libreoffice_available",
        "pdf_engine",
        "pdf_watermark_free",
        "pdf_available",
    ):
        assert key in st, f"engine_status 缺少字段 {key}"
    assert st["pdf_engine"] == "libreoffice"
    assert st["pdf_watermark_free"] is True
    assert st["pdf_available"] is True


def test_engine_status_marks_eval_pdf_as_watermarked(monkeypatch):
    _eval_aspose(monkeypatch)
    monkeypatch.setattr(G, "libreoffice_available", lambda: False)
    monkeypatch.setattr(G, "_find_libreoffice", lambda: "")
    monkeypatch.setattr(G, "DOC_PDF_BACKEND", "auto")
    st = G.engine_status()
    assert st["pdf_engine"] == "aspose"
    assert st["pdf_watermark_free"] is False


def _run_fill(monkeypatch, tmp_path, allow_eval: bool) -> str:
    """在受控闸门下跑一次 fill_word_template，返回实际落到的引擎。"""
    import services.doc_gateway as G

    monkeypatch.setattr(G, "aspose_importable", lambda: True)
    monkeypatch.setattr(G, "apply_aspose_license", lambda: False)  # 无正式许可证
    monkeypatch.setattr(G, "ASPOSE_ALLOW_EVAL", allow_eval)
    monkeypatch.setattr(G, "aspose_ready_for_output", lambda: allow_eval)
    monkeypatch.setattr(G, "DOC_ENGINE", "auto")

    src = tmp_path / "src.docx"
    tpl = tmp_path / "模板.docx"
    import docx as _d

    for p in (src, tpl):
        d = _d.Document()
        d.add_paragraph("内容")
        d.save(str(p))

    captured = {}

    def _fake_py_fill(source_path, template_path, output_name, use_llm):
        captured["engine"] = "python_docx"
        return {"ok": True, "engine": "python_docx"}

    def _fake_aw_fill(source_path, template_path, output_name, use_llm, file_paths=None):
        captured["engine"] = "aspose"
        return {"ok": True, "engine": "aspose"}

    import tools.template_fill as TF
    import tools.template_fill_docx as TFD

    # 两个入口都是在函数体内 import 的，必须打在源模块上
    monkeypatch.setattr(TFD, "fill_template_docx", _fake_py_fill, raising=True)
    monkeypatch.setattr(TF, "fill_template_impl", _fake_aw_fill, raising=True)
    monkeypatch.setattr(G, "resolve_local_path", lambda x: Path(str(x)))

    G.fill_word_template(source_path=str(src), template_path=str(tpl), use_llm=False)
    return captured.get("engine", "?")


def test_fill_uses_aspose_when_eval_accepted(monkeypatch, tmp_path):
    """
    显式接受评估水印（ASPOSE_ALLOW_EVAL=1）且装了 aspose-words → 填表走 Aspose。
    （python-docx 路径槽位识别弱得多，实测同一份素材会「零写入」直接失败，
    所以这个开关保留给内部自测用。）
    """
    assert _run_fill(monkeypatch, tmp_path, allow_eval=True) == "aspose"


def test_fill_falls_back_when_eval_rejected(monkeypatch, tmp_path):
    """ASPOSE_ALLOW_EVAL=0 且无许可证 → 不接受水印，回退 python-docx 开源填表。"""
    assert _run_fill(monkeypatch, tmp_path, allow_eval=False) == "python_docx"


def test_config_defaults():
    cfg = importlib.import_module("config")
    assert hasattr(cfg, "DOC_PDF_BACKEND")
    assert hasattr(cfg, "LIBREOFFICE_BIN")
    assert hasattr(cfg, "DOC_PDF_TIMEOUT")
    assert cfg.DOC_PDF_TIMEOUT > 0


def test_eval_aspose_is_allowed_by_default():
    """锁定口径（2026-10-08 用户确认）：智能体执行达标优先，评估水印可接受。

    ASPOSE_ALLOW_EVAL 默认必须是 1/True：Aspose 槽位识别/格式保真远强于
    python-docx（开源路径实测简单素材也会零写入），PDF 模板更是只有 Aspose
    一条路。为去水印牺牲执行成功率是本末倒置。
    若将来要默认拒绝水印，请同步改 resolve_engine 注释、线上 .env 与本断言。
    """
    cfg = importlib.import_module("config")
    assert cfg.ASPOSE_ALLOW_EVAL is True, (
        "ASPOSE_ALLOW_EVAL 默认必须是 1/True：执行达标优先，评估水印可接受。"
    )
    assert cfg.ASPOSE_WORDS_LICENSE == "" or Path(cfg.ASPOSE_WORDS_LICENSE).is_file()
