# -*- coding: utf-8 -*-
"""视觉客户端：模型候选链 / 温度回退 / 按用途分供应商（不联网）。

回归背景：
    1. Kimi 下线了 moonshot-v1-*-vision-preview 且只允许 temperature=1，
       写死参数会让「上传图片识别 + scan_document OCR」全程静默失败
    2. 通用对话模型做 OCR 会整页丢字、单页要 35~96s（用户端表现为请求超时）
       → OCR 必须走千问专属 OCR 模型（qwen3.5-ocr，实测 1s 且全对）
"""
from __future__ import annotations

import pytest

from services import vision_client as vc


class _Msg:
    content = "识别文本"


class _Choice:
    message = _Msg()


class _Resp:
    choices = [_Choice()]


class _Client:
    """记录每次调用的 kwargs，并按给定规则抛错。"""

    def __init__(self, log, dead_models=(), allowed_temps=(None, 1.0)):
        self.log = log
        self.dead_models = set(dead_models)
        self.allowed_temps = allowed_temps
        self.chat = self

    @property
    def completions(self):  # 兼容 client.chat.completions.create
        return self

    def create(self, **kw):
        self.log.append(kw)
        if kw.get("model") in self.dead_models:
            raise RuntimeError("Error code: 404 - Not found the model")
        if kw.get("temperature") not in self.allowed_temps:
            raise RuntimeError("invalid temperature: only 1 is allowed")
        return _Resp()


@pytest.fixture(autouse=True)
def _reset_pref():
    vc._PREFERRED.clear()
    yield
    vc._PREFERRED.clear()


@pytest.fixture
def _env(monkeypatch):
    monkeypatch.setenv("VISION_API_KEY", "sk-kimi-test")
    monkeypatch.setenv("VISION_API_BASE_URL", "https://api.moonshot.cn/v1")
    monkeypatch.setenv("QWEN_API_KEY", "sk-qwen-test")
    monkeypatch.setenv("QWEN_BASE_URL", "https://maas.example.com/compatible-mode/v1")
    for k in (
        "AGENT_OCR_MODEL",
        "AGENT_OCR_FALLBACKS",
        "AGENT_VISION_MODEL",
        "COSIGHT_VISION_MODEL",
        "VISION_MODEL",
        "VISION_MODEL_NAME",
    ):
        monkeypatch.delenv(k, raising=False)


def _patch_openai(monkeypatch, **kw):
    log: list = []
    monkeypatch.setattr("openai.OpenAI", lambda **_kw: _Client(log, **kw), raising=True)
    return log


def test_ocr_chain_prefers_qwen_ocr(_env):
    models = vc.candidate_models("ocr")
    assert models[0] == "qwen3.5-ocr"
    assert "qwen-vl-ocr-latest" in models


def test_chat_chain_uses_kimi(_env, monkeypatch):
    monkeypatch.setenv("AGENT_VISION_MODEL", "kimi-k2.6")
    monkeypatch.setenv("AGENT_VISION_FALLBACKS", "kimi-k3")
    assert vc.candidate_models("chat")[0] == "kimi-k2.6"


def test_legacy_model_skipped(_env, monkeypatch):
    monkeypatch.setenv("AGENT_VISION_MODEL", "moonshot-v1-32k-vision-preview")
    assert "moonshot-v1-32k-vision-preview" not in vc.candidate_models("chat")


def test_qwen_model_uses_qwen_credentials(_env):
    key, base = vc._credentials("ocr", "qwen3.5-ocr")
    assert key == "sk-qwen-test"
    assert "maas.example.com" in base


def test_kimi_model_uses_kimi_credentials(_env):
    key, base = vc._credentials("chat", "kimi-k2.6")
    assert key == "sk-kimi-test"
    assert "moonshot" in base


def test_falls_back_to_next_model(_env, monkeypatch):
    monkeypatch.setenv("AGENT_OCR_MODEL", "qwen3.5-ocr")
    log = _patch_openai(monkeypatch, dead_models={"qwen3.5-ocr"})
    text = vc.vision_chat([{"role": "user", "content": "hi"}], kind="ocr", temperature=0)
    assert text == "识别文本"
    assert log[-1]["model"] == "qwen-vl-ocr-latest"


def test_falls_back_temperature(_env, monkeypatch):
    monkeypatch.setenv("AGENT_VISION_MODEL", "kimi-k2.6")
    log = _patch_openai(monkeypatch)
    vc.vision_chat([{"role": "user", "content": "hi"}], kind="chat", temperature=0.05)
    # 第一次 0.05 被拒，第二次退到 1.0 成功
    assert log[0]["temperature"] == 0.05
    assert log[1]["temperature"] == 1.0


def test_preferred_combo_is_reused(_env, monkeypatch):
    monkeypatch.setenv("AGENT_VISION_MODEL", "kimi-k2.6")
    log = _patch_openai(monkeypatch)
    vc.vision_chat([{"role": "user", "content": "a"}], kind="chat", temperature=0.05)
    assert vc._PREFERRED["chat"] == ("kimi-k2.6", 1.0)
    n = len(log)
    vc.vision_chat([{"role": "user", "content": "b"}], kind="chat", temperature=0.05)
    assert len(log) == n + 1
    assert log[-1]["temperature"] == 1.0


def test_raises_when_all_candidates_fail(_env, monkeypatch):
    monkeypatch.setenv("AGENT_OCR_MODEL", "qwen3.5-ocr")
    monkeypatch.setenv("AGENT_OCR_FALLBACKS", "qwen-vl-ocr-latest")
    _patch_openai(
        monkeypatch,
        dead_models={"qwen3.5-ocr", "qwen-vl-ocr-latest"},
        allowed_temps=(0,),
    )
    with pytest.raises(RuntimeError) as e:
        vc.vision_chat([{"role": "user", "content": "hi"}], kind="ocr", temperature=0)
    assert "视觉模型调用失败" in str(e.value)
