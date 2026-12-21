"""百炼 OpenAI 兼容 API：统一 LLM 客户端配置与模型选择。"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Optional

import httpx

DEFAULT_DASHSCOPE_CHAT_MODEL = "deepseek-flash"
DEFAULT_DASHSCOPE_FAST_MODEL = "deepseek-flash"
DEFAULT_DASHSCOPE_KIMI_MODEL = "kimi-k2.6"
DEFAULT_DEEPSEEK_CHAT_MODEL = "deepseek-flash"
DEFAULT_DEEPSEEK_BASE = "https://api.deepseek.com"
DEFAULT_DASHSCOPE_COMPAT_BASE = "https://dashscope.aliyuncs.com/compatible-mode"
DEFAULT_MOONSHOT_BASE = "https://api.moonshot.cn"
DEFAULT_VISION_MODEL = "kimi-k2.6"
# Token Plan / Coding Plan 专属 Key（sk-sp-）— 华北2（北京）
DEFAULT_DASHSCOPE_TOKEN_PLAN_BASE = (
    "https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode"
)


@dataclass(frozen=True)
class OpenAICompatConfig:
    provider: str
    base_url: str
    api_key: str


def _provider_name(provider: Optional[str] = None) -> str:
    p = (provider or os.getenv("AI_API_PROVIDER") or "deepseek").strip().lower()
    if p in ("kimi", "moonshot"):
        return "kimi"
    if p in ("deepseek", "auto", ""):
        return "deepseek"
    if p in ("dashscope", "qwen", "aliyun"):
        return "qwen"
    # 自动推断：优先 DeepSeek，其次 Kimi / 百炼
    base = (
        os.getenv("OPENAI_BASE_URL")
        or os.getenv("DEEPSEEK_BASE_URL")
        or os.getenv("KIMI_BASE_URL")
        or os.getenv("MOONSHOT_BASE_URL")
        or os.getenv("DASHSCOPE_BASE_URL")
        or ""
    ).lower()
    if "deepseek" in base or (os.getenv("DSZ_KEY") or os.getenv("DEEPSEEK_API_KEY") or "").strip():
        return "deepseek"
    if "moonshot" in base or (os.getenv("KIMI_API_KEY") or os.getenv("MOONSHOT_API_KEY") or "").strip():
        return "kimi"
    return "deepseek"


def get_default_chat_model(*, provider: Optional[str] = None) -> str:
    p = _provider_name(provider)
    if p == "qwen":
        return (os.getenv("QWEN_MODEL") or "qwen3.8-max").strip()
    if p == "kimi":
        return (
            os.getenv("AGENT_CHAT_MODEL")
            or os.getenv("KIMI_MODEL")
            or DEFAULT_DASHSCOPE_KIMI_MODEL
        ).strip()
    return (
        os.getenv("AGENT_CHAT_MODEL")
        or os.getenv("DEEPSEEK_MODEL")
        or DEFAULT_DEEPSEEK_CHAT_MODEL
    ).strip()


def get_default_vision_model() -> str:
    """看图 / OCR：默认 Kimi 视觉模型。"""
    return (
        os.getenv("AGENT_VISION_MODEL")
        or os.getenv("COSIGHT_VISION_MODEL")
        or os.getenv("VISION_MODEL")
        or os.getenv("VISION_MODEL_NAME")
        or DEFAULT_VISION_MODEL
    ).strip()


def get_default_clean_model(*, provider: Optional[str] = None) -> str:
    """文档文稿处理（清理 / 生成 / 改写 / 模板）。"""
    _ = provider
    return (
        os.getenv("AI_CLEAN_MODEL")
        or os.getenv("AGENT_CHAT_MODEL")
        or get_default_chat_model()
    ).strip()


def get_default_tutor_model(*, provider: Optional[str] = None) -> str:
    """云智学习对话。"""
    _ = provider
    return (
        os.getenv("AI_TUTOR_CHAT_MODEL")
        or os.getenv("AGENT_CHAT_MODEL")
        or get_default_chat_model()
    ).strip()


def get_default_news_model(*, provider: Optional[str] = None) -> str:
    """每日资讯 / 新闻摘要。"""
    _ = provider
    return (
        os.getenv("NEWS_CHAT_MODEL")
        or os.getenv("AGENT_CHAT_MODEL")
        or get_default_chat_model()
    ).strip()


def get_default_mm_clean_model() -> str:
    """图片数据集多模态清洗（可选；默认仍跟对话模型）。"""
    return (
        os.getenv("DATASET_QWEN_MODEL")
        or os.getenv("AGENT_CHAT_MODEL")
        or get_default_chat_model()
    ).strip()


def get_default_analysis_model(*, provider: Optional[str] = None) -> str:
    """项目分析、简历分析、面试 / 答辩对话与报告。"""
    _ = provider
    return (
        os.getenv("AI_ANALYSIS_CHAT_MODEL")
        or os.getenv("AGENT_CHAT_MODEL")
        or get_default_chat_model()
    ).strip()


def get_interview_questions_model(*, provider: Optional[str] = None) -> str:
    """面试/答辩出题。"""
    _ = provider
    return (
        os.getenv("AI_INTERVIEW_QUESTIONS_MODEL")
        or os.getenv("AI_ANALYSIS_FAST_MODEL")
        or os.getenv("AGENT_CHAT_MODEL")
        or get_default_chat_model()
    ).strip()


def _dashscope_api_key(*, for_analysis: bool = False) -> str:
    """兼容旧名：实际返回当前 provider 的 API Key。"""
    if _provider_name() == "kimi":
        return (
            os.getenv("KIMI_API_KEY")
            or os.getenv("MOONSHOT_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or os.getenv("DASHSCOPE_API_KEY")
            or ""
        ).strip()
    if _provider_name() == "qwen":
        return (
            os.getenv("QWEN_API_KEY")
            or os.getenv("DASHSCOPE_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or ""
        ).strip()
    if _provider_name() == "deepseek":
        return (
            os.getenv("DSZ_KEY")
            or os.getenv("DEEPSEEK_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or os.getenv("DASHSCOPE_API_KEY")
            or ""
        ).strip()
    if for_analysis:
        return (
            os.getenv("AI_ANALYSIS_DASHSCOPE_API_KEY")
            or os.getenv("DASHSCOPE_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or ""
        ).strip()
    return (
        os.getenv("DSZ_KEY")
        or os.getenv("DEEPSEEK_API_KEY")
        or os.getenv("DASHSCOPE_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or os.getenv("KIMI_API_KEY")
        or os.getenv("MOONSHOT_API_KEY")
        or ""
    ).strip()


def _is_generic_dashscope_compat_url(url: str) -> bool:
    """是否为百炼通用 compatible-mode（非 Token Plan 专用域名）。"""
    u = url.replace("\\", "/").lower()
    if "token-plan" in u or "maas.aliyuncs.com" in u:
        return False
    return "dashscope.aliyuncs.com" in u and "compatible-mode" in u


def _token_plan_base_url() -> str:
    return (
        os.getenv("DASHSCOPE_TOKEN_PLAN_BASE_URL")
        or os.getenv("DASHSCOPE_CODING_PLAN_BASE_URL")
        or DEFAULT_DASHSCOPE_TOKEN_PLAN_BASE
    ).strip()


def _resolve_dashscope_base_url(api_key: str) -> str:
    explicit = (os.getenv("DASHSCOPE_BASE_URL") or "").strip()
    force_tp = os.getenv("DASHSCOPE_USE_TOKEN_PLAN", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    # 兼容旧变量名
    force_tp = force_tp or os.getenv("DASHSCOPE_USE_CODING_PLAN", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    use_token_plan = force_tp or api_key.startswith("sk-sp-")

    if explicit and not _is_generic_dashscope_compat_url(explicit):
        return _normalize_v1_base_url(explicit, default=DEFAULT_DASHSCOPE_COMPAT_BASE)

    if use_token_plan:
        return _normalize_v1_base_url(
            _token_plan_base_url(), default=DEFAULT_DASHSCOPE_TOKEN_PLAN_BASE
        )

    if explicit:
        return _normalize_v1_base_url(explicit, default=DEFAULT_DASHSCOPE_COMPAT_BASE)
    return _normalize_v1_base_url(
        DEFAULT_DASHSCOPE_COMPAT_BASE, default=DEFAULT_DASHSCOPE_COMPAT_BASE
    )


def validate_dashscope_api_key(
    api_key: str, *, model: Optional[str] = None
) -> None:
    if not api_key:
        return
    if api_key.startswith("ms-"):
        raise ValueError(
            "检测到魔塔 Token，本项目 LLM 需 Moonshot/百炼 API Key，不是 MODELSCOPE_TOKEN。"
        )
    # Kimi 路径下不再拦截 sk-sp- + kimi 组合（平台已统一 Kimi）
    if _provider_name() == "kimi":
        return
    m = (model or "").lower()
    if api_key.startswith("sk-sp-") and "kimi" in m:
        raise ValueError(
            "Token Plan Key（sk-sp-）可能不支持 Kimi。"
            "请改用 Moonshot Key，或将 AI_*_MODEL 改为百炼可用模型。"
        )


def dashscope_trust_env() -> bool:
    """默认不走系统 HTTP_PROXY，避免经代理访问接口时 SSL/连接失败。"""
    return (os.getenv("DASHSCOPE_TRUST_ENV") or "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def build_dashscope_http_client(timeout: float) -> httpx.Client:
    connect = min(30.0, max(5.0, timeout))
    timeout_obj = httpx.Timeout(timeout, connect=connect)
    return httpx.Client(timeout=timeout_obj, trust_env=dashscope_trust_env())


def resolve_file_fill_model(*, clean_model: Optional[str] = None) -> str:
    """Word 结构化补全所用模型。"""
    explicit = (os.getenv("AI_FILE_FILL_MODEL") or "").strip()
    if explicit:
        return explicit
    return (clean_model or os.getenv("AI_CLEAN_MODEL") or get_default_clean_model()).strip()


def format_openai_api_error(exc: BaseException) -> str:
    msg = str(exc)
    low = msg.lower()
    provider = _provider_name()
    brand = (
        "DeepSeek"
        if provider == "deepseek"
        else ("Moonshot Kimi" if provider == "kimi" else "百炼")
    )
    if "connection error" in low or (
        "connect" in low and "timeout" not in low and "429" not in msg
    ):
        return (
            f"无法连接{brand}接口（Connection error）。请检查网络与 OPENAI_BASE_URL / API Key。"
        )
    if "401" in msg or "invalid_api_key" in low or "incorrect api key" in low:
        return f"{brand} API Key 无效或与 Base URL 不匹配，请检查 .env。"
    if "429" in msg:
        return f"模型调用额度已用尽或触发限流，请稍后重试或检查{brand}账户。"
    if "timeout" in low or "timed out" in low:
        return "模型请求超时，请重试；大文档任务可增大超时配置。"
    return msg


def missing_api_key_message(provider: Optional[str] = None) -> str:
    p = _provider_name(provider)
    if p == "kimi":
        return "未配置 KIMI_API_KEY / MOONSHOT_API_KEY（请在 agent/.env 中填写）"
    if p == "deepseek":
        return "未配置 DSZ_KEY / DEEPSEEK_API_KEY（请在 agent/.env 中填写）"
    return "未配置 DASHSCOPE_API_KEY（请在 agent/.env 中填写）"


def _normalize_v1_base_url(raw: str, *, default: str) -> str:
    t = (raw or "").strip().rstrip("/")
    if not t:
        t = default.rstrip("/")
    if t.endswith("/v1"):
        return t
    return t + "/v1"


def clamp_temperature(temperature: float | None = None) -> float:
    """Moonshot kimi-k2.6 仅允许 temperature=1（开启 thinking 时）。"""
    if _provider_name() == "kimi":
        return 1.0
    model = (
        os.getenv("AGENT_CHAT_MODEL")
        or os.getenv("KIMI_MODEL")
        or os.getenv("AI_ANALYSIS_CHAT_MODEL")
        or os.getenv("AI_CLEAN_MODEL")
        or ""
    ).lower()
    if "kimi" in model:
        return 1.0
    if temperature is None:
        return 1.0
    return float(temperature)


def message_text(message, *, allow_reasoning_fallback: bool = True) -> str:
    """从 chat completion message 取正文；默认可回退 reasoning_content。"""
    if message is None:
        return ""
    content = getattr(message, "content", None)
    if content is None and isinstance(message, dict):
        content = message.get("content")
    text = (content or "").strip() if isinstance(content, str) else str(content or "").strip()
    if text:
        return text
    if not allow_reasoning_fallback:
        return ""
    reasoning = getattr(message, "reasoning_content", None)
    if reasoning is None and isinstance(message, dict):
        reasoning = message.get("reasoning_content")
    if isinstance(reasoning, str) and reasoning.strip():
        return reasoning.strip()
    return ""


def extract_json_object_text(raw: str) -> str:
    """从可能夹杂说明/思考的文本中抽出最可能的 JSON 对象。"""
    import re

    text = (raw or "").strip()
    if not text:
        return ""
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    if text.startswith("{") and text.endswith("}"):
        return text
    # 优先匹配含 resume_text 的对象
    for pat in (
        r"\{[^{}]*\"resume_text\"[\s\S]*\}",
        r"\{[\s\S]*\"resume_text\"[\s\S]*\}",
    ):
        m = re.search(pat, text)
        if m:
            candidate = m.group(0)
            try:
                json.loads(candidate)
                return candidate
            except Exception:
                pass
    # 括号平衡截取最大 JSON 对象
    start = text.find("{")
    if start < 0:
        return ""
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : i + 1]
    return ""


def chat_completion_extra_body() -> dict:
    """
    DeepSeek-v4 默认开启 thinking，短 max_tokens 时 content 常为空。
    对话/工具默认关闭 thinking；设 DEEPSEEK_THINKING=1 可打开。
    """
    if _provider_name() != "deepseek":
        return {}
    on = (os.getenv("DEEPSEEK_THINKING") or "").strip().lower() in ("1", "true", "yes", "on")
    if on:
        return {"thinking": {"type": "enabled"}}
    return {"thinking": {"type": "disabled"}}


def record_chat_usage(response, *, model: str = "", source: str = "chat") -> None:
    """从 chat completion / stream chunk 的 usage 写入 usage.db（失败忽略）。"""
    try:
        from services.usage_meter import record_from_usage_obj

        usage = getattr(response, "usage", None)
        if usage is None and isinstance(response, dict):
            usage = response.get("usage")
        if usage is None:
            return
        if not model:
            model = str(getattr(response, "model", None) or "")
        record_from_usage_obj(usage, model=model, source=source)
    except Exception:
        pass


def instrument_openai_client(client, *, source: str = "openai"):
    """
    包装 client.chat.completions.create：流式自动 include_usage 并落盘，
    非流式在响应后落盘。同一 client 只包装一次。
    """
    try:
        completions = client.chat.completions
    except Exception:
        return client
    if getattr(completions, "_ts_usage_instrumented", False):
        return client

    original_create = completions.create

    class _UsageStream:
        __slots__ = ("_stream", "_model", "_source")

        def __init__(self, stream, model: str, src: str):
            self._stream = stream
            self._model = model
            self._source = src

        def __iter__(self):
            for chunk in self._stream:
                try:
                    if getattr(chunk, "usage", None):
                        record_chat_usage(
                            chunk,
                            model=self._model
                            or str(getattr(chunk, "model", None) or ""),
                            source=self._source,
                        )
                except Exception:
                    pass
                yield chunk

        def __enter__(self):
            enter = getattr(self._stream, "__enter__", None)
            if callable(enter):
                enter()
            return self

        def __exit__(self, *args):
            exit_fn = getattr(self._stream, "__exit__", None)
            if callable(exit_fn):
                return exit_fn(*args)
            return None

        def close(self):
            close = getattr(self._stream, "close", None)
            if callable(close):
                close()

        def __getattr__(self, name):
            return getattr(self._stream, name)

    def create(*args, **kwargs):
        model = str(kwargs.get("model") or "")
        stream = bool(kwargs.get("stream"))
        if stream:
            so = kwargs.get("stream_options")
            if not isinstance(so, dict):
                so = {}
            kwargs["stream_options"] = {**so, "include_usage": True}
        result = original_create(*args, **kwargs)
        if stream:
            return _UsageStream(result, model, source)
        try:
            record_chat_usage(
                result,
                model=model or str(getattr(result, "model", None) or ""),
                source=source,
            )
        except Exception:
            pass
        return result

    completions.create = create  # type: ignore[method-assign]
    completions._ts_usage_instrumented = True
    return client


def analysis_completion_kwargs(temperature: float | None = None) -> dict:
    """
    项目/简历/面试长报告用的 completion 参数。
    Kimi / DeepSeek 开启 thinking 时，长输出常把 token 耗在 reasoning 上导致 content 为空。
    """
    if _provider_name() == "kimi":
        return {
            "temperature": 1.0,
            "extra_body": {"enable_thinking": False},
        }
    if _provider_name() == "deepseek":
        return {
            "temperature": clamp_temperature(temperature),
            "extra_body": chat_completion_extra_body(),
        }
    return {"temperature": clamp_temperature(temperature)}


def get_openai_compat_config(
    *, override_provider: Optional[str] = None, for_analysis: bool = False
) -> OpenAICompatConfig:
    provider = _provider_name(override_provider)
    api_key = _dashscope_api_key(for_analysis=for_analysis)
    if provider == "kimi":
        base = (
            os.getenv("OPENAI_BASE_URL")
            or os.getenv("KIMI_BASE_URL")
            or os.getenv("MOONSHOT_BASE_URL")
            or DEFAULT_MOONSHOT_BASE
        )
        base_url = _normalize_v1_base_url(base, default=DEFAULT_MOONSHOT_BASE)
        return OpenAICompatConfig(provider="kimi", base_url=base_url, api_key=api_key)
    if provider == "deepseek":
        base = (
            os.getenv("OPENAI_BASE_URL")
            or os.getenv("DEEPSEEK_BASE_URL")
            or DEFAULT_DEEPSEEK_BASE
        )
        base_url = _normalize_v1_base_url(base, default=DEFAULT_DEEPSEEK_BASE)
        return OpenAICompatConfig(provider="deepseek", base_url=base_url, api_key=api_key)
    if provider == "qwen":
        base = os.getenv("QWEN_BASE_URL") or "https://maas.qianwenaiapi.com/compatible-mode/v1"
        return OpenAICompatConfig(
            provider="qwen",
            base_url=_normalize_v1_base_url(base, default="https://maas.qianwenaiapi.com/compatible-mode"),
            api_key=api_key,
        )
    base_url = _resolve_dashscope_base_url(api_key)
    return OpenAICompatConfig(provider="dashscope", base_url=base_url, api_key=api_key)
