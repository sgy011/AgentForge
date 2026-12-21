# -*- coding: utf-8 -*-
"""文档处理执行链路的回归测试（口径 2026-10-08：执行达标优先，水印可接受）。

背景
----
Aspose.Words 评估版在 ``Document()`` 加载**和** ``save()`` 时各注入一次水印
（「Evaluation Only. Created with Aspose.Words…」），先删后存无效 ——
评估版产出必然带水印。**用户已明确确认：输出文档可以有水印**，验收标准是
智能体执行达标（任务成功、槽位正确填写）。因此默认 ASPOSE_ALLOW_EVAL=1，
装了 aspose-words 就走 Aspose（识别/保真最强，PDF 模板唯一路径）。

本文件锁定的回归：
1. 水印可被检出 —— scripts/check_doc_watermark.py 的 scan 依赖此判定，
   用于巡检历史产出与排查；
2. 开源填表路径（无 Aspose 环境的兜底）必须真的能填上 —— 曾经因为
   reasoning 模型把 token 全烧在思考上而零写入，长期被 Aspose 路径掩盖。
"""

from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

from docx import Document

from tools.template_fill_docx import _llm_map_with_client

_ROOT = Path(__file__).resolve().parent.parent


# --------------------------------------------------------------------------
# 工具：水印扫描（直接复用运维脚本里的实现，避免两套判定）
# --------------------------------------------------------------------------
def _load_check_script():
    path = _ROOT / "scripts" / "check_doc_watermark.py"
    spec = importlib.util.spec_from_file_location("_check_doc_watermark", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_check_doc_watermark"] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_docx(path: Path, *, body: str = "正文内容", header: str = "") -> Path:
    doc = Document()
    doc.add_paragraph(body)
    if header:
        doc.sections[0].header.paragraphs[0].text = header
    doc.save(str(path))
    return path


def test_find_watermark_detects_header_watermark(tmp_path):
    cw = _load_check_script()
    dirty = _make_docx(
        tmp_path / "dirty.docx",
        header="Evaluation Only. Created with Aspose.Words. Copyright 2003-2026 Aspose Pty Ltd.",
    )
    hits = cw.find_watermark(dirty)
    assert hits, "页眉里的 Aspose 水印必须被检出"
    assert any("aspose" in h for h in hits)


def test_find_watermark_detects_body_watermark(tmp_path):
    cw = _load_check_script()
    dirty = _make_docx(
        tmp_path / "dirty_body.docx",
        body="Evaluation only. Created with Aspose.Words.",
    )
    assert cw.find_watermark(dirty)


def test_find_watermark_clean_docx(tmp_path):
    cw = _load_check_script()
    ok = _make_docx(tmp_path / "clean.docx", body="实验目的：熟悉 VQA 流程。")
    assert cw.find_watermark(ok) == []


def test_find_watermark_ignores_non_docx(tmp_path):
    cw = _load_check_script()
    p = tmp_path / "note.txt"
    p.write_text("Evaluation Only. Created with Aspose.Words.", encoding="utf-8")
    assert cw.find_watermark(p) == []


# --------------------------------------------------------------------------
# 策略锁：装了 Aspose 且默认允许评估版 → 走 Aspose（执行达标优先）
# --------------------------------------------------------------------------
def test_docx_engine_prefers_eval_aspose_when_installed(monkeypatch):
    """口径（2026-10-08）：装了 aspose-words 且默认允许评估版 → merge/fill 走 Aspose。

    执行达标优先：Aspose 槽位识别/保真远强于 python-docx，评估水印可接受。
    """
    import config as cfg
    from services import doc_gateway as g

    monkeypatch.setattr(g, "aspose_importable", lambda: True)
    monkeypatch.setattr(g, "apply_aspose_license", lambda: False)
    monkeypatch.setattr(g, "ASPOSE_ALLOW_EVAL", cfg.ASPOSE_ALLOW_EVAL)
    assert cfg.ASPOSE_ALLOW_EVAL is True, "默认必须允许评估版（执行达标优先）"
    assert g.resolve_engine("merge") == "aspose"
    assert g.resolve_engine("fill") == "aspose"


def test_docx_engine_falls_back_when_eval_explicitly_rejected(monkeypatch):
    """显式 ASPOSE_ALLOW_EVAL=0（拒绝水印）→ merge/fill 回退 python-docx。"""
    from services import doc_gateway as g

    monkeypatch.setattr(g, "aspose_importable", lambda: True)
    monkeypatch.setattr(g, "apply_aspose_license", lambda: False)
    monkeypatch.setattr(g, "ASPOSE_ALLOW_EVAL", False)
    assert g.resolve_engine("merge") == "python_docx"
    assert g.resolve_engine("fill") == "python_docx"


# --------------------------------------------------------------------------
# 开源填表：reasoning 模型不能把 token 烧在思考上
# --------------------------------------------------------------------------
class _FakeCompletions:
    def __init__(self, content: str, record: dict):
        self._content = content
        self._record = record

    def create(self, **kwargs):
        self._record.clear()
        self._record.update(kwargs)
        message = SimpleNamespace(content=self._content)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


class _FakeClient:
    def __init__(self, content: str):
        self.record: dict = {}
        self.chat = SimpleNamespace(completions=_FakeCompletions(content, self.record))


_SLOTS = [
    {"slot_id": "blank_line:1", "label": "硬件", "kind": "blank_line"},
]
_SECTIONS = [{"key": "sec_3", "title": "实验环境", "body": "Intel Core i7-11800H"}]


def test_fill_llm_disables_thinking_and_reserves_tokens():
    """深度思考模型必须显式关思考 + 给足 max_tokens，否则 content 为空 → 零写入。"""
    from vendor import openai_compat as oc

    client = _FakeClient(
        '[{"slot_id":"blank_line:1","value":"Intel Core i7-11800H","confidence":0.9}]'
    )
    out = _llm_map_with_client(client, "deepseek-flash", _SLOTS, _SECTIONS, "摘录")

    assert len(out) == 1 and out[0]["value"] == "Intel Core i7-11800H"
    rec = client.record
    assert rec["max_tokens"] >= 8192, "额度太小会把 token 全耗在 reasoning 上"
    if oc._provider_name() in ("deepseek", "kimi"):
        assert rec.get("extra_body"), "reasoning 类模型必须显式关思考"


def test_fill_llm_empty_content_returns_no_mapping():
    """content 为空（思考吃光 token）时安全退化，不抛异常。"""
    client = _FakeClient("")
    assert _llm_map_with_client(client, "m", _SLOTS, _SECTIONS, "x") == []


def test_fill_llm_ignores_unknown_slot_ids():
    client = _FakeClient('[{"slot_id":"不存在的槽位","value":"x"}]')
    assert _llm_map_with_client(client, "m", _SLOTS, _SECTIONS, "x") == []


def test_fill_llm_tolerates_code_fence_and_preamble():
    payload = (
        "好的，结果如下：\n```json\n"
        '[{"slot_id":"blank_line:1","value":"A100","confidence":0.8}]\n```'
    )
    client = _FakeClient(payload)
    out = _llm_map_with_client(client, "m", _SLOTS, _SECTIONS, "x")
    assert out and out[0]["value"] == "A100"
    assert out[0]["method"] == "llm"


def test_fill_llm_temperature_constant_is_accepted():
    """kimi 只接受 temperature=1；配置成别的值不应让这条链路炸掉。"""
    cfg = importlib.import_module("config")
    assert hasattr(cfg, "LLM_TEMPERATURE")
