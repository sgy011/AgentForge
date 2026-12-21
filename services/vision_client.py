# -*- coding: utf-8 -*-
"""统一的视觉模型调用客户端（看图 / OCR 共用）。

背景（踩过的三个坑）
    1. `moonshot-v1-32k-vision-preview` 已下线 → 404，且 Kimi 只接受 temperature=1 → 400
    2. 用通用对话模型（kimi-k2.6/k3）做 OCR：**文字识别不出来**（整页丢字），
       而且慢——实测单页 35~96 秒，用户端表现为「网络中断或请求超时」
    3. 千问平台的专属 OCR 模型 `qwen3.5-ocr`：**1.0s 完成、关键数字 3/3 全对**

    所以这里按**用途**分两套模型链：
        - "ocr"  → 优先千问 OCR 模型（快、准），失败再退视觉通用模型
        - "chat" → 通用看图（描述画面、读截图），走 Kimi 多模态

约定
    - 返回纯文本；全部候选失败时抛 RuntimeError（带最后一次错误），由调用方决定降级策略
    - 候选链短且有序，正常情况下第 1 个就成功；成功的 (模型, 温度) 会被记住，避免重复试错
"""
from __future__ import annotations

import logging
import os
import re
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 已下线/大概率不存在的历史模型名（避免每次都白跑一次 404）
_LEGACY_MODEL_RE = re.compile(r"^moonshot-v1-.*-vision-preview$", re.I)

# 用途 → 兜底候选链
_DEFAULT_FALLBACKS: Dict[str, Tuple[str, ...]] = {
    "ocr": ("qwen3.5-ocr", "qwen-vl-ocr-latest", "qwen3-vl-flash"),
    "chat": ("kimi-k2.6", "kimi-k3"),
}

# 用途 → 读取「主模型」的环境变量（按优先级）
_PRIMARY_ENV: Dict[str, Tuple[str, ...]] = {
    "ocr": ("AGENT_OCR_MODEL", "VISION_OCR_MODEL"),
    "chat": ("AGENT_VISION_MODEL", "COSIGHT_VISION_MODEL", "VISION_MODEL", "VISION_MODEL_NAME"),
}

# 用途 → 读取「附加候选」的环境变量
_EXTRA_ENV: Dict[str, str] = {
    "ocr": "AGENT_OCR_FALLBACKS",
    "chat": "AGENT_VISION_FALLBACKS",
}

# 供应商 → 取 Key / Base 的环境变量（按使用频次排序，第一个有 Key 的胜出）
_PROVIDERS: Tuple[Tuple[str, str, str], ...] = (
    ("QWEN_API_KEY", "QWEN_BASE_URL", "https://maas.qianwenaiapi.com/compatible-mode/v1"),
    ("KIMI_API_KEY", "KIMI_BASE_URL", "https://api.moonshot.cn/v1"),
    ("MOONSHOT_API_KEY", "MOONSHOT_BASE_URL", "https://api.moonshot.cn/v1"),
)


def _clean(v: Optional[str]) -> str:
    return (v or "").strip()


# config 里的 VISION_* 可能是「其它供应商」的 Key，只在环境变量完全没配时兜底一次
_config_fallback_used = False


def _provider_creds(provider: int) -> Tuple[str, str]:
    """按序号取供应商凭据；provider=-1 表示用 VISION_* 主配置。

    注意：**环境变量优先**。config 模块在导入时就把 .env 固化成常量了，
    直接用它会让运行期 monkeypatch/改 .env 失效（测试里踩过）。
    """
    global _config_fallback_used
    if provider < 0:
        env_key = _clean(os.getenv("VISION_API_KEY"))
        env_base = _clean(os.getenv("VISION_API_BASE_URL"))
        if env_key:
            return env_key, env_base.rstrip("/")
        if not _config_fallback_used:
            _config_fallback_used = True
            try:
                from config import VISION_API_BASE_URL, VISION_API_KEY

                if VISION_API_KEY:
                    return VISION_API_KEY, (VISION_API_BASE_URL or "").rstrip("/")
            except Exception:  # noqa: BLE001
                pass
        provider = 0
    env_key, env_base, default_base = _PROVIDERS[provider]
    return _clean(os.getenv(env_key)), (_clean(os.getenv(env_base)) or default_base).rstrip("/")


def candidate_models(kind: str = "chat") -> List[str]:
    """按用途给出模型候选链（去重、保序）。"""
    kind = "ocr" if kind == "ocr" else "chat"
    try:
        from config import VISION_MODEL  # 延迟导入，避免循环依赖
    except Exception:  # noqa: BLE001
        VISION_MODEL = ""

    raw: List[Optional[str]] = []
    for env_name in _PRIMARY_ENV[kind]:
        raw.append(os.getenv(env_name))
    if kind == "chat":
        raw.append(VISION_MODEL)

    extra = os.getenv(_EXTRA_ENV[kind], "")
    fallbacks = [x.strip() for x in extra.split(",") if x.strip()] or list(
        _DEFAULT_FALLBACKS[kind]
    )

    out: List[str] = []
    for name in list(raw) + fallbacks:
        name = _clean(name)
        if not name or name in out or _LEGACY_MODEL_RE.match(name):
            continue
        out.append(name)
    return out or list(_DEFAULT_FALLBACKS[kind])


def _credentials(kind: str, model: str) -> Tuple[str, str]:
    """按「用途 + 模型名前缀」推断该走哪个供应商。

    - 模型名以 qwen 开头 → 必须走千问（Kimi 平台没有这些模型）
    - 模型名以 kimi/moonshot 开头 → 走 Kimi
    - 其余按 kind 的主配置兜底（chat 走 VISION_*，ocr 走千问）
    """
    low = (model or "").lower()

    if low.startswith("qwen"):
        return _provider_creds(0)
    if low.startswith(("kimi", "moonshot")):
        # 先看 VISION_*（历史配置就是 Kimi），再退 KIMI_* / MOONSHOT_*
        key, base = _provider_creds(-1)
        if key and ("moonshot" in base or "kimi" in base):
            return key, base
        for i in (1, 2):
            key, base = _provider_creds(i)
            if key:
                return key, base
        return _provider_creds(1)

    # chat 默认 VISION_*（历史上就是 Kimi）；ocr 兜底千问
    if kind == "chat":
        key, base = _provider_creds(-1)
        if key:
            return key, base

    for i in range(len(_PROVIDERS)):
        key, base = _provider_creds(i)
        if key:
            return key, base
    return "", ""


# 上一次成功的 (用途, 模型, 温度)，避免每次调用都先白跑一次失败请求
_PREFERRED: Dict[str, Tuple[str, Optional[float]]] = {}


def _temperature_chain(preferred: Optional[float]) -> List[Optional[float]]:
    """温度候选链：先按调用方期望，失败后退到 1.0（Kimi 只允许 1），再退到不传。"""
    chain: List[Optional[float]] = []
    for t in (preferred, 1.0, None):
        if t not in chain:
            chain.append(t)
    return chain


def vision_chat(
    messages: List[Dict[str, Any]],
    *,
    max_tokens: int = 800,
    temperature: Optional[float] = 0.2,
    timeout: float = 60.0,
    kind: str = "chat",
    extra_body: Optional[Dict[str, Any]] = None,
) -> str:
    """调用视觉大模型，返回纯文本。全部候选失败时抛 RuntimeError。

    kind="ocr"  → 走 OCR 专属模型（默认千问 qwen3.5-ocr），快且不丢字
    kind="chat" → 通用看图（默认 Kimi 多模态）
    extra_body  → 透传网关扩展（如 ocr_options.task=table_parsing）；不支持则自动回退
    """
    kind = "ocr" if kind == "ocr" else "chat"
    from openai import OpenAI  # 延迟导入

    models = candidate_models(kind)
    temps = list(_temperature_chain(temperature))
    pref = _PREFERRED.get(kind)
    if pref and pref[0] in models:
        models.remove(pref[0])
        models.insert(0, pref[0])
        temps = [pref[1]] + [t for t in temps if t != pref[1]]

    last_err: Optional[str] = None
    clients: Dict[Tuple[str, str], Any] = {}
    body_modes: List[Optional[Dict[str, Any]]] = []
    if extra_body:
        body_modes.append(extra_body)
    body_modes.append(None)

    for model in models:
        key, base = _credentials(kind, model)
        if not key:
            last_err = f"{model}: 未找到可用凭据"
            continue
        ck = (key, base)
        client = clients.get(ck)
        if client is None:
            client = OpenAI(api_key=key, base_url=base or None, timeout=timeout)
            try:
                from vendor.openai_compat import instrument_openai_client

                instrument_openai_client(client, source="vision")
            except Exception:
                pass
            clients[ck] = client
        for body in body_modes:
            for temp in temps:
                try:
                    kwargs: Dict[str, Any] = {
                        "model": model,
                        "messages": messages,
                        "max_tokens": max_tokens,
                    }
                    if temp is not None:
                        kwargs["temperature"] = temp
                    if body:
                        kwargs["extra_body"] = body
                    resp = client.chat.completions.create(**kwargs)
                    text = (resp.choices[0].message.content or "").strip()
                    if not text:
                        last_err = f"{model}: 返回空文本"
                        continue
                    _PREFERRED[kind] = (model, temp)
                    return text
                except Exception as e:  # noqa: BLE001
                    last_err = f"{model} (temp={temp}, body={bool(body)}): {e}"
                    logger.warning("vision call failed - %s", last_err)

    raise RuntimeError(f"视觉模型调用失败：{last_err}")
