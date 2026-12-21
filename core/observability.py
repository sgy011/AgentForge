# -*- coding: utf-8 -*-
"""可观测性基础设施（阶段 1 / 阶段 2）。

三件套，均为纯标准库 + 纯 ASGI，零额外依赖：

  1. RequestIDMiddleware  —— 为每个请求生成 / 透传 X-Request-ID，注入日志上下文，
                             并在响应头回传，便于把一次请求的日志串成一条链路。
  2. setup_logging()      —— 进程内日志轮转（RotatingFileHandler），
                             与系统 logrotate 互为兜底（进程内防日志把磁盘写满）。
  3. Metrics              —— 轻量进程内指标（请求数 / 状态码分布 / 耗时 / 5xx），
                             由 /api/metrics 以 Prometheus 文本格式暴露。

注意：Metrics / 限流计数为**进程内**状态，多 worker 下每个 worker 各持一份。
/api/metrics 会同时输出 `workers_hint`，聚合口径见 docs/ops-runbook.md。
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import shutil
import sys
import time
import uuid
from collections import defaultdict
from contextvars import ContextVar
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

Scope = dict
Message = dict
ASGIApp = Callable[[Scope, Callable, Callable], "object"]

# 请求 ID 上下文：日志 Formatter 会读取它
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

# 仅接受形如十六进制 / 短横线的客户端传入 ID，避免日志注入
_REQ_ID_OK = re.compile(r"^[A-Za-z0-9._-]{6,64}$")

_PROCESS_STARTED = time.time()


# ══════════════════════════════════════════════════════════════════════
# 1. 请求 ID
# ══════════════════════════════════════════════════════════════════════
class RequestIDMiddleware:
    """为每个 HTTP 请求生成 / 透传 X-Request-ID。

    - 客户端已带合法 X-Request-ID 则沿用（便于跨服务追踪），否则生成新 ID。
    - 注入 `scope["state"]["request_id"]` 与 contextvar，日志自动带上。
    - 响应头回传 X-Request-ID，方便用户报障时直接提供。
    """

    def __init__(self, app: ASGIApp, *, enabled: bool = True,
                 header: str = "X-Request-ID") -> None:
        self.app = app
        self.enabled = enabled
        self.header = header.lower().encode("latin-1")

    async def __call__(self, scope: Scope, receive: Callable, send: Callable) -> None:
        if not self.enabled or scope.get("type") != "http":
            return await self.app(scope, receive, send)

        rid = ""
        for k, v in (scope.get("headers") or []):
            if k.lower() == self.header:
                cand = v.decode("latin-1").strip()
                if _REQ_ID_OK.match(cand):
                    rid = cand
                break
        if not rid:
            rid = uuid.uuid4().hex[:16]

        scope.setdefault("state", {})["request_id"] = rid
        token = request_id_var.set(rid)
        start = time.perf_counter()
        status_holder = {"status": 0}

        async def _send(message: Message):
            if message.get("type") == "http.response.start":
                status_holder["status"] = int(message.get("status") or 0)
                headers = list(message.get("headers") or [])
                if not any(k.lower() == self.header for k, _ in headers):
                    headers.append((b"x-request-id", rid.encode("latin-1")))
                message = {**message, "headers": headers}
            return await send(message)

        try:
            return await self.app(scope, receive, _send)
        finally:
            request_id_var.reset(token)
            METRICS.record(
                method=str(scope.get("method") or "-"),
                path=str(scope.get("path") or "-"),
                status=status_holder["status"] or 0,
                duration=time.perf_counter() - start,
            )


# ══════════════════════════════════════════════════════════════════════
# 2. 日志
# ══════════════════════════════════════════════════════════════════════
class _RequestIDFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        record.request_id = request_id_var.get()
        return True


class _JsonLineFormatter(logging.Formatter):
    """结构化单行日志：便于 grep / 采集，不换行、不丢字段。"""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S%z"),
            "level": record.levelname,
            "logger": record.name,
            "rid": getattr(record, "request_id", "-"),
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        extra = getattr(record, "extra_fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        return json.dumps(payload, ensure_ascii=False)


_LOG_CONFIGURED = False


def setup_logging(
    log_file: Optional[str] = None,
    *,
    level: str = "INFO",
    max_bytes: int = 20 * 1024 * 1024,
    backup_count: int = 5,
    json_lines: bool = True,
) -> Optional[str]:
    """配置根日志：控制台 + 进程内轮转文件。

    返回实际写入的文件路径（未启用文件日志则返回 None）。
    进程内轮转是**兜底**：即便系统 logrotate 未配置，单文件也不会无限增长。
    """
    global _LOG_CONFIGURED
    root = logging.getLogger()
    root.setLevel(getattr(logging, (level or "INFO").upper(), logging.INFO))

    if _LOG_CONFIGURED:
        return log_file
    _LOG_CONFIGURED = True

    fmt: logging.Formatter
    fmt = _JsonLineFormatter() if json_lines else logging.Formatter(
        "%(asctime)s %(levelname)s [%(request_id)s] %(name)s: %(message)s"
    )
    rid_filter = _RequestIDFilter()

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(fmt)
    stream.addFilter(rid_filter)
    root.addHandler(stream)

    if log_file:
        try:
            path = Path(log_file)
            path.parent.mkdir(parents=True, exist_ok=True)
            fh = logging.handlers.RotatingFileHandler(
                str(path), maxBytes=int(max_bytes), backupCount=int(backup_count),
                encoding="utf-8", delay=True,
            )
            fh.setFormatter(fmt)
            fh.addFilter(rid_filter)
            root.addHandler(fh)
            return str(path)
        except Exception as e:  # 文件不可写不应导致进程起不来
            root.warning("日志文件初始化失败，仅输出到控制台: %s", e)
    return None


# ══════════════════════════════════════════════════════════════════════
# 3. 指标
# ══════════════════════════════════════════════════════════════════════
class Metrics:
    """进程内指标采集（请求量 / 状态码 / 耗时 / 资源水位）。"""

    def __init__(self) -> None:
        self.total = 0
        self.in_flight = 0
        self.status_counts: Dict[int, int] = defaultdict(int)
        self.path_counts: Dict[Tuple[str, str], int] = defaultdict(int)
        self.errors_5xx = 0
        self.errors_4xx = 0
        self.duration_sum = 0.0
        self.duration_max = 0.0
        self.slow_requests = 0  # > 2s
        self._recent: List[Tuple[float, int]] = []  # (ts, status) 用于算近 5 分钟错误率

    def record(self, *, method: str, path: str, status: int, duration: float) -> None:
        self.total += 1
        self.status_counts[status] += 1
        self.path_counts[(method, _normalize_path(path))] += 1
        self.duration_sum += duration
        self.duration_max = max(self.duration_max, duration)
        if duration > 2.0:
            self.slow_requests += 1
        if status >= 500:
            self.errors_5xx += 1
        elif status >= 400:
            self.errors_4xx += 1
        now = time.time()
        self._recent.append((now, status))
        if len(self._recent) > 5000:
            self._recent = [x for x in self._recent if now - x[0] <= 300]

    def window_error_rate(self, seconds: int = 300) -> Tuple[float, int]:
        """近 N 秒的 5xx 比例与样本量。"""
        cut = time.time() - seconds
        rows = [s for (t, s) in self._recent if t >= cut]
        if not rows:
            return 0.0, 0
        errs = sum(1 for s in rows if s >= 500)
        return errs / len(rows), len(rows)

    def snapshot(self) -> dict:
        rate, n = self.window_error_rate()
        try:
            import resource  # Unix only

            rss_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024.0
        except Exception:
            rss_mb = 0.0
        disk = shutil.disk_usage(str(Path(os.getcwd())))
        top = sorted(self.path_counts.items(), key=lambda kv: -kv[1])[:10]
        return {
            "uptime_seconds": round(time.time() - _PROCESS_STARTED, 1),
            "pid": os.getpid(),
            "requests_total": self.total,
            "in_flight": self.in_flight,
            "status_counts": {str(k): v for k, v in sorted(self.status_counts.items())},
            "errors_5xx_total": self.errors_5xx,
            "errors_4xx_total": self.errors_4xx,
            "error_rate_5m": round(rate, 4),
            "error_rate_5m_samples": n,
            "avg_duration_ms": round(1000 * self.duration_sum / self.total, 2) if self.total else 0.0,
            "max_duration_ms": round(1000 * self.duration_max, 2),
            "slow_requests_total": self.slow_requests,
            "rss_mb": round(rss_mb, 1),
            "disk_total_gb": round(disk.total / 1024 ** 3, 2),
            "disk_used_gb": round(disk.used / 1024 ** 3, 2),
            "disk_used_pct": round(100 * disk.used / disk.total, 1),
            "top_paths": [{"method": m, "path": p, "count": c} for (m, p), c in top],
        }

    def prometheus(self) -> str:
        snap = self.snapshot()
        lines = [
            "# HELP toolstack_info 进程信息",
            "# TYPE toolstack_info gauge",
            f'toolstack_info{{pid="{snap["pid"]}"}} 1',
            "# HELP toolstack_uptime_seconds 进程运行时长",
            "# TYPE toolstack_uptime_seconds gauge",
            f'toolstack_uptime_seconds {snap["uptime_seconds"]}',
            "# HELP toolstack_requests_total 累计请求数",
            "# TYPE toolstack_requests_total counter",
            f'toolstack_requests_total {snap["requests_total"]}',
            "# HELP toolstack_errors_total 累计错误数",
            "# TYPE toolstack_errors_total counter",
            f'toolstack_errors_total{{class="4xx"}} {snap["errors_4xx_total"]}',
            f'toolstack_errors_total{{class="5xx"}} {snap["errors_5xx_total"]}',
            "# HELP toolstack_error_rate_5m 近 5 分钟 5xx 比例",
            "# TYPE toolstack_error_rate_5m gauge",
            f'toolstack_error_rate_5m {snap["error_rate_5m"]}',
            "# HELP toolstack_request_duration_ms 请求耗时",
            "# TYPE toolstack_request_duration_ms gauge",
            f'toolstack_request_duration_ms{{quantile="avg"}} {snap["avg_duration_ms"]}',
            f'toolstack_request_duration_ms{{quantile="max"}} {snap["max_duration_ms"]}',
            "# HELP toolstack_rss_mb 进程常驻内存",
            "# TYPE toolstack_rss_mb gauge",
            f'toolstack_rss_mb {snap["rss_mb"]}',
            "# HELP toolstack_disk_used_percent 根分区使用率",
            "# TYPE toolstack_disk_used_percent gauge",
            f'toolstack_disk_used_percent {snap["disk_used_pct"]}',
        ]
        for code, cnt in snap["status_counts"].items():
            lines.append(f'toolstack_responses_total{{status="{code}"}} {cnt}')
        return "\n".join(lines) + "\n"


def _normalize_path(path: str) -> str:
    """把 /api/xxx/<id> 归一化为 /api/xxx/:id，避免指标键爆炸。"""
    parts = [p for p in (path or "/").split("/") if p]
    out = []
    for p in parts:
        if p.isdigit() or (len(p) >= 16 and re.fullmatch(r"[0-9a-fA-F\-]+", p)):
            out.append(":id")
        elif len(p) > 40:
            out.append(":long")
        else:
            out.append(p)
    return "/" + "/".join(out)


METRICS = Metrics()
