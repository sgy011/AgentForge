"""知识库向量化：魔塔 ModelScope Qwen Embedding 接口。"""
from __future__ import annotations

import logging
import os
import time
from typing import List, Optional, Tuple

import httpx
from openai import OpenAI
from openai import (
    APIConnectionError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    RateLimitError,
)

logger = logging.getLogger(__name__)

DEFAULT_MODELSCOPE_BASE = "https://api-inference.modelscope.cn/v1"
DEFAULT_KB_EMBED_MODEL = "Qwen/Qwen3-Embedding-8B"


def normalize_modelscope_base_url(override: Optional[str] = None) -> str:
    """魔塔 OpenAI 兼容 base 须为 …/v1。"""
    raw = (override or os.getenv("MODELSCOPE_BASE_URL") or DEFAULT_MODELSCOPE_BASE).strip().rstrip("/")
    if not raw:
        return DEFAULT_MODELSCOPE_BASE
    if raw.endswith("/v1"):
        return raw
    if "api-inference.modelscope.cn" in raw and "/v1" not in raw:
        return raw + "/v1"
    return raw


def kb_embed_enabled() -> bool:
    flag = (os.getenv("KB_EMBED_ENABLED") or "1").strip().lower()
    return flag not in ("0", "false", "no", "off")


def modelscope_token_looks_invalid(token: str) -> Optional[str]:
    """若 Token 形态明显不对，返回提示文案。"""
    t = (token or "").strip()
    if not t:
        return "未配置 MODELSCOPE_TOKEN"
    if t.startswith("sk-sp-"):
        return "当前为百炼 Token Plan Key，不能用于魔塔向量；请在 modelscope.cn/my/myaccesstoken 创建 ms- 令牌"
    if t.startswith("sk-") and not t.startswith("ms-"):
        return "当前 Token 形如 OpenAI/百炼 Key(sk-)，魔塔推理 API 需 ms- 开头的 Access Token"
    if not t.startswith("ms-"):
        return "魔塔推理 API 通常使用 ms- 开头的 Access Token，请核对是否复制完整"
    return None


def resolve_modelscope_token() -> str:
    """兼容 MODELSCOPE_TOKEN / MODELSCOPE_API_TOKEN / MODELSCOPE_SDK_TOKEN / MODELSCOPE_API_KEY。"""
    for key in (
        "MODELSCOPE_TOKEN",
        "MODELSCOPE_API_TOKEN",
        "MODELSCOPE_SDK_TOKEN",
        "MODELSCOPE_API_KEY",
    ):
        raw = (os.getenv(key) or "").strip().strip('"').strip("'")
        if raw:
            return raw
    return ""


def _embed_http_timeout() -> float:
    try:
        return float(os.getenv("KB_EMBED_TIMEOUT") or "20")
    except ValueError:
        return 20.0


def _embed_trust_env() -> bool:
    """默认不走系统 HTTP_PROXY，避免经代理访问魔塔时 SSL 握手超时。"""
    return (os.getenv("KB_EMBED_TRUST_ENV") or "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def resolve_dashscope_embed_key() -> str:
    for key in ("DASHSCOPE_API_KEY", "QWEN_API_KEY", "BAILIAN_API_KEY"):
        raw = (os.getenv(key) or "").strip().strip('"').strip("'")
        if raw:
            return raw
    return ""


def build_modelscope_embed_client() -> OpenAI:
    """知识库向量：魔塔 ModelScope Qwen Embedding（与百炼对话分离）。"""
    token = resolve_modelscope_token()
    if not token:
        raise RuntimeError(
            "未配置魔塔 Token（MODELSCOPE_TOKEN），知识库向量不可用。"
            "请在 https://modelscope.cn/my/myaccesstoken 创建 SDK 令牌并写入 .env；"
            "模型名 KB_EMBED_MODEL 示例：Qwen/Qwen3-Embedding-8B"
        )
    base_url = normalize_modelscope_base_url()
    timeout = _embed_http_timeout()
    http_client = httpx.Client(timeout=timeout, trust_env=_embed_trust_env())
    return OpenAI(
        api_key=token,
        base_url=base_url,
        max_retries=0,
        timeout=timeout,
        http_client=http_client,
    )


def build_dashscope_embed_client() -> OpenAI:
    """知识库向量：百炼 / DashScope OpenAI 兼容 Embedding。"""
    key = resolve_dashscope_embed_key()
    if not key:
        raise RuntimeError("未配置 DASHSCOPE_API_KEY / QWEN_API_KEY，无法使用百炼向量")
    base = (
        os.getenv("DASHSCOPE_EMBED_BASE_URL")
        or os.getenv("DASHSCOPE_BASE_URL")
        or "https://dashscope.aliyuncs.com/compatible-mode/v1"
    ).strip().rstrip("/")
    if not base.endswith("/v1"):
        base = base + "/v1"
    timeout = _embed_http_timeout()
    http_client = httpx.Client(timeout=timeout, trust_env=_embed_trust_env())
    return OpenAI(
        api_key=key,
        base_url=base,
        max_retries=0,
        timeout=timeout,
        http_client=http_client,
    )


def resolve_embed_backend() -> Tuple[str, OpenAI, str]:
    """选择向量后端：(provider, client, model)。

    优先顺序：
      1) KB_EMBED_PROVIDER=dashscope|modelscope 显式指定
      2) 有 DASHSCOPE/QWEN Key → dashscope + text-embedding-v3
      3) 有 MODELSCOPE_TOKEN → modelscope
    """
    pref = (os.getenv("KB_EMBED_PROVIDER") or "").strip().lower()
    ds_key = resolve_dashscope_embed_key()
    ms_tok = resolve_modelscope_token()

    def _dashscope() -> Tuple[str, OpenAI, str]:
        model = (
            os.getenv("KB_EMBED_MODEL")
            or os.getenv("DASHSCOPE_EMBED_MODEL")
            or "text-embedding-v3"
        ).strip()
        # 魔塔模型名不能用于百炼
        if "/" in model or model.lower().startswith("qwen3-embedding"):
            model = "text-embedding-v3"
        return "dashscope", build_dashscope_embed_client(), model

    def _modelscope() -> Tuple[str, OpenAI, str]:
        return "modelscope", build_modelscope_embed_client(), get_embed_model()

    if pref in ("dashscope", "bailian", "qwen"):
        return _dashscope()
    if pref in ("modelscope", "mscp", "ms"):
        return _modelscope()
    if ds_key:
        return _dashscope()
    if ms_tok:
        return _modelscope()
    raise RuntimeError(
        "知识库向量不可用：请配置 DASHSCOPE_API_KEY/QWEN_API_KEY，或 MODELSCOPE_TOKEN"
    )


def build_embed_client() -> Tuple[OpenAI, str]:
    """兼容旧调用：返回 (client, model)。"""
    _prov, client, model = resolve_embed_backend()
    return client, model


def build_tutor_chat_client() -> Tuple[OpenAI, str]:
    """云智学习对话：百炼 OpenAI 兼容 + kimi-k2.6（或 AI_TUTOR_CHAT_MODEL）。"""
    from vendor.ai_text_cleaner import build_openai_client  # noqa: PLC0415
    from vendor.openai_compat import get_default_tutor_model  # noqa: PLC0415

    client, _ = build_openai_client()
    model = get_default_tutor_model()
    return client, model


def get_embed_model() -> str:
    m = (
        os.getenv("KB_EMBED_MODEL")
        or os.getenv("MODELSCOPE_EMBED_MODEL")
        or DEFAULT_KB_EMBED_MODEL
    ).strip()
    return m


def embed_texts(client: OpenAI, texts: List[str], *, model: str) -> List[List[float]]:
    if not texts:
        return []

    # 百炼 text-embedding-v* 单次 batch 上限 10；魔塔可更大
    default_bs = 10
    try:
        base = str(getattr(getattr(client, "base_url", None), "host", "") or "")
        if "modelscope" in base:
            default_bs = 32
    except Exception:
        pass
    batch_size = int(os.getenv("KB_EMBED_BATCH_SIZE") or default_bs)
    batch_size = max(1, min(128, batch_size))
    max_retries = int(os.getenv("KB_EMBED_MAX_RETRIES") or 4)
    max_retries = max(0, min(8, max_retries))

    out: List[List[float]] = []
    for i in range(0, len(texts), batch_size):
        batch = texts[i : i + batch_size]
        attempt = 0
        while True:
            try:
                # ModelScope 推理 API 要求 encoding_format 为 float/base64，勿传空字符串
                resp = client.embeddings.create(
                    model=model,
                    input=batch,
                    encoding_format="float",
                )
                out.extend([d.embedding for d in resp.data])
                break
            except (APITimeoutError, APIConnectionError) as e:
                raise RuntimeError(
                    f"魔塔 ModelScope 向量连接超时或失败（可设 KB_EMBED_TRUST_ENV=0 绕过代理）：{e}"
                ) from e
            except AuthenticationError as e:
                raise RuntimeError(
                    "魔塔 ModelScope 向量鉴权失败（401）。请检查 .env 中 MODELSCOPE_TOKEN 是否为"
                    " https://modelscope.cn/my/myaccesstoken 的 SDK 令牌（非百炼 Key）。"
                    f" 详情：{e}"
                ) from e
            except BadRequestError as e:
                raise RuntimeError(f"Embeddings 请求失败（BadRequest）：{e}") from e
            except RateLimitError as e:
                attempt += 1
                if attempt > max_retries:
                    raise RuntimeError(
                        f"Embeddings 触发限流（429），重试次数已用尽：{e}"
                    ) from e
                time.sleep(1.2 * (2 ** (attempt - 1)))
    return out


def log_modelscope_embed_config() -> None:
    """启动时打印知识库向量配置（便于确认 .env 是否生效）。"""
    if not kb_embed_enabled():
        logger.info("知识库向量：已关闭 (KB_EMBED_ENABLED=0)")
        return
    token = resolve_modelscope_token()
    model = get_embed_model()
    if not token:
        logger.warning(
            "知识库向量：未配置 MODELSCOPE_TOKEN，检索将跳过。"
            "请在 https://modelscope.cn/my/myaccesstoken 创建 ms- 令牌"
        )
        return
    hint = modelscope_token_looks_invalid(token)
    if hint:
        logger.warning("知识库向量：%s（模型 %s）", hint, model)
        return
    logger.info("知识库向量：魔塔 %s… 模型 %s", token[:8], model)


def embed_query_vector(text: str) -> Optional[List[float]]:
    """单条查询向量；失败时返回 None（对话可降级为无知识库检索）。"""
    q = (text or "").strip()
    if not q or not kb_embed_enabled():
        return None
    try:
        prov, client, model = resolve_embed_backend()
        if prov == "modelscope":
            bad = modelscope_token_looks_invalid(resolve_modelscope_token())
            if bad:
                logger.warning("ModelScope 向量跳过：%s", bad)
                return None
        return embed_texts(client, [q], model=model)[0]
    except Exception as e:
        logger.warning("知识库向量不可用，本次跳过向量检索：%s", e)
        return None
