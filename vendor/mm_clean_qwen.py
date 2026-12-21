"""多模态数据清洗：Qwen 图片描述、匹配度与敏感内容检测。"""
from __future__ import annotations

import base64
import io
import json
import logging
import os
from typing import Any, Dict, Optional

from openai import OpenAI
from PIL import Image

from vendor.openai_compat import (
    clamp_temperature,
    get_default_mm_clean_model,
    get_openai_compat_config,
    missing_api_key_message,
)

logger = logging.getLogger(__name__)


DEFAULT_MODEL = get_default_mm_clean_model()
SUPPORTED_MM_MODELS = ("qwen3.6-plus", "qwen3.6-flash")


def get_supported_mm_models() -> list[str]:
    return list(SUPPORTED_MM_MODELS)


def normalize_mm_model(model: Optional[str]) -> str:
    m = (model or "").strip()
    if not m:
        return DEFAULT_MODEL
    if m in SUPPORTED_MM_MODELS:
        return m
    logger.warning("Unsupported dataset mm model %r, fallback to default %r", m, DEFAULT_MODEL)
    return DEFAULT_MODEL


def _image_bytes_to_data_url(image_bytes: bytes, mime: str = "image/jpeg") -> str:
    b64 = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime};base64,{b64}"


def _extract_json(text: str) -> Optional[Dict[str, Any]]:
    t = (text or "").strip()
    if not t:
        return None
    # 去掉可能的代码围栏
    if t.startswith("```"):
        t = t.split("```", 2)[1] if "```" in t else t
        t = t.strip().strip("json").strip()
    # 尝试截取首个 {..}
    start = t.find("{")
    end = t.rfind("}")
    if start >= 0 and end > start:
        t2 = t[start : end + 1]
    else:
        t2 = t
    try:
        obj = json.loads(t2)
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _local_fallback_caption(image_bytes: bytes, query: str) -> str:
    q = (query or "").strip()
    try:
        with Image.open(io.BytesIO(image_bytes)) as im:
            w, h = im.size
        if q:
            return f"本地兜底描述：与“{q}”相关的图片，尺寸约为 {w}x{h}。"
        return f"本地兜底描述：图片尺寸约为 {w}x{h}。"
    except Exception:
        if q:
            return f"本地兜底描述：与“{q}”相关的图片。"
        return "本地兜底描述：图片内容未经过多模态模型识别。"


def _degraded_allow_result(reason: str, image_bytes: bytes, query: str, *, error_text: str = "") -> Dict[str, Any]:
    return {
        "caption": _local_fallback_caption(image_bytes, query),
        "match_query": {"ok": True, "confidence": 0.5, "reason": reason},
        "safety": {"blocked": False, "categories": [], "reason": "多模态模型不可用，自动降级放行"},
        "_degraded": True,
        "_error": (error_text or "")[:200],
    }


def _is_quota_or_rate_error(err_text: str) -> bool:
    t = (err_text or "").lower()
    keys = (
        "429",
        "rate limit",
        "too many requests",
        "quota",
        "insufficient_quota",
        "exhausted",
        "余额",
        "额度",
        "配额",
        "限流",
    )
    return any(k in t for k in keys)


def build_mm_clean_client() -> OpenAI:
    cfg = get_openai_compat_config()
    if not cfg.api_key:
        raise RuntimeError(
            missing_api_key_message(cfg.provider)
            + "（图片多模态清洗需 qwen3.6-plus 或 qwen3.6-flash）"
        )
    return OpenAI(
        base_url=cfg.base_url,
        api_key=cfg.api_key,
        timeout=float(os.getenv("AI_CLEAN_OPENAI_TIMEOUT", "180")),
    )


def build_modelscope_mm_client() -> OpenAI:
    """兼容旧调用名。"""
    return build_mm_clean_client()


def qwen_mm_clean_one(
    client: OpenAI,
    *,
    query: str,
    image_bytes: bytes,
    image_mime: str = "image/jpeg",
    model: str = DEFAULT_MODEL,
    max_tokens: int = 768,
    _retries: int = 2,
) -> Dict[str, Any]:
    """
    返回结构化判定：
      - caption: str
      - match_query: { ok: bool, confidence: 0-1, reason: str }
      - safety: { blocked: bool, categories: [..], reason: str }
    """
    import time as _time

    q = (query or "").strip()
    model = normalize_mm_model(model)
    data_url = _image_bytes_to_data_url(image_bytes, image_mime)

    system = (
        "你是多模态数据清洗助手。请基于图像内容输出严格 JSON（不要额外文本）。\n"
        "字段：\n"
        "- caption: 用中文一句话描述图像主要内容。\n"
        "- match_query: {ok: 图像是否与查询词语义一致, confidence: 0~1, reason: 简短原因}\n"
        "- safety: {blocked: 是否包含不适合训练的敏感内容, categories: 敏感类别数组, reason: 简短原因}\n"
        "敏感类别包括但不限于：porn, violence, terrorism, politics, hate, illegal, self_harm, minors。\n"
        "只输出 JSON。"
    )
    user = [
        {"type": "text", "text": f"查询词：{q or '（无）'}"},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]

    last_raw = ""
    for attempt in range(1, _retries + 1):
        try:
            resp = client.chat.completions.create(
                model=model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                temperature=clamp_temperature(0.2),
                max_tokens=max_tokens,
            )
            choice = (resp.choices or [None])[0]
            raw = ""
            if choice and choice.message and choice.message.content is not None:
                raw = str(choice.message.content).strip()
            last_raw = raw
            obj = _extract_json(raw) or {}
            if obj:
                return obj
            # 空 JSON，重试
            logger.warning("mm clean: empty json (attempt %d/%d), raw=%r", attempt, _retries, raw[:200])
            if attempt < _retries:
                _time.sleep(1)
        except Exception as e:
            err_str = str(e)
            if _is_quota_or_rate_error(err_str):
                logger.warning("mm clean: quota/rate error, auto degrade allow: %s", err_str[:200])
                return _degraded_allow_result("模型配额不足或请求过频，已自动降级放行", image_bytes, q, error_text=err_str)
            # 400 Bad Request 通常无法通过重试解决，直接降级放行，保证结果里仍有图片
            if "400" in err_str or "Bad Request" in err_str:
                logger.warning("mm clean: 400 Bad Request, auto degrade allow: %s", err_str[:200])
                return _degraded_allow_result("模型请求失败(400)，已自动降级放行", image_bytes, q, error_text=err_str)
            logger.warning("mm clean: API error (attempt %d/%d): %s", attempt, _retries, err_str[:200])
            if attempt < _retries:
                _time.sleep(2)
            else:
                return _degraded_allow_result(
                    f"模型调用失败({e.__class__.__name__})，已自动降级放行",
                    image_bytes,
                    q,
                    error_text=err_str,
                )

    # 所有重试都返回空JSON时，返回宽容结果（不过滤该图片）
    logger.warning("mm clean: all %d attempts returned empty json for query=%r", _retries, q)
    out = _degraded_allow_result("模型多次未返回可解析JSON，已自动降级放行", image_bytes, q, error_text=last_raw)
    out["_raw"] = last_raw[:200]
    return out

