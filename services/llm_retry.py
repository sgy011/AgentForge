"""LLM 调用重试：处理 429 / engine_overloaded。"""
from __future__ import annotations

import time
from typing import Any, Callable, Optional, TypeVar

T = TypeVar("T")

_OVERLOAD_MARKERS = (
    "429",
    "overloaded",
    "engine_overloaded",
    "rate limit",
    "rate_limit",
    "too many requests",
    "暂时过载",
    "服务繁忙",
)


def is_overloaded_error(exc: BaseException) -> bool:
    text = f"{type(exc).__name__}: {exc}".lower()
    if any(m in text for m in _OVERLOAD_MARKERS):
        return True
    status = getattr(exc, "status_code", None)
    if status == 429:
        return True
    code = getattr(exc, "code", None)
    if code in (429, "429", "rate_limit_exceeded", "engine_overloaded_error"):
        return True
    return False


def friendly_llm_error(exc: BaseException) -> str:
    if is_overloaded_error(exc):
        return "模型服务当前繁忙（429），请稍等几秒后重试。"
    text = f"{type(exc).__name__}: {exc}".lower()
    if any(
        m in text
        for m in (
            "connection error",
            "network error",
            "connecterror",
            "timed out",
            "timeout",
            "temporarily unavailable",
            "连接",
            "超时",
        )
    ):
        return (
            "模型接口连接失败或超时。请检查网络后重试；"
            "简历/项目分析耗时较长，可稍等再试一次。"
        )
    return str(exc) or type(exc).__name__


def call_with_retry(
    fn: Callable[[], T],
    *,
    retries: int = 3,
    base_delay: float = 1.5,
    on_retry: Optional[Callable[[int, BaseException, float], None]] = None,
) -> T:
    """对瞬时过载错误做指数退避重试；其他错误立即抛出。"""
    last: Optional[BaseException] = None
    attempts = max(1, int(retries) + 1)
    for i in range(attempts):
        try:
            return fn()
        except Exception as e:
            last = e
            if not is_overloaded_error(e) or i >= attempts - 1:
                raise
            delay = base_delay * (2**i)
            if on_retry:
                on_retry(i + 1, e, delay)
            time.sleep(delay)
    assert last is not None
    raise last
