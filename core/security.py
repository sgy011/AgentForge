# -*- coding: utf-8 -*-
"""安全中间件（纯 ASGI 实现，无额外第三方依赖）。

包含三个中间件：
  1. BodySizeLimitMiddleware  —— 请求体大小限制（修复 MAX_UPLOAD_MB 未生效）
  2. SecurityHeadersMiddleware —— 安全响应头（CSP / HSTS / X-Frame-Options 等）
  3. RateLimitMiddleware      —— 认证类接口限流（登录爆破 / 邮件轰炸防护）

均为纯 ASGI 实现（不用 BaseHTTPMiddleware），避免大上传时缓冲与流式响应的副作用。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from collections import defaultdict, deque
from contextvars import ContextVar
from http.cookies import SimpleCookie
from typing import Callable, Deque, Dict, Iterable, List, Optional, Tuple

from config import parse_size  # noqa: F401  (统一从 config 取，避免两处实现分歧)

Scope = dict
Message = dict
ASGIApp = Callable[[Scope, Callable, Callable], "object"]

# 每次请求的 CSP nonce（供 _html_page 给内联 script/style 打 nonce）
CSP_NONCE: ContextVar[str] = ContextVar("csp_nonce", default="")

CSRF_COOKIE = "csrf_token"
CSRF_HEADER = "x-csrf-token"
CSRF_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}


def _cookies_from_scope(scope: Scope) -> Dict[str, str]:
    jar: Dict[str, str] = {}
    for raw in scope.get("headers") or []:
        if raw[0].lower() == b"cookie":
            try:
                c = SimpleCookie()
                c.load(raw[1].decode("latin-1"))
                jar = {k: v.value for k, v in c.items()}
            except Exception:
                jar = {}
            break
    return jar


def _header_to_lower(scope: Scope) -> Dict[bytes, bytes]:
    return {k.lower(): v for k, v in (scope.get("headers") or [])}


# ══════════════════════════════════════════════════════════════════════
# 工具
# ══════════════════════════════════════════════════════════════════════
def client_ip(scope: Scope, trust_proxy: bool = False) -> str:
    """取客户端 IP。trust_proxy=True 时优先 X-Forwarded-For 最左侧地址。"""
    if trust_proxy:
        for k, v in scope.get("headers") or []:
            if k == b"x-forwarded-for":
                first = v.decode("latin-1").split(",")[0].strip()
                if first:
                    return first
        for k, v in scope.get("headers") or []:
            if k == b"x-real-ip":
                val = v.decode("latin-1").strip()
                if val:
                    return val
    cli = scope.get("client")
    return (cli[0] if cli else "") or "-"


def _header_bytes(mapping: Iterable[Tuple[str, str]]) -> List[Tuple[bytes, bytes]]:
    return [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in mapping]


# ══════════════════════════════════════════════════════════════════════
# 1. 请求体大小限制
# ══════════════════════════════════════════════════════════════════════
class BodySizeLimitMiddleware:
    """限制请求体大小。

    - Content-Length 存在时：超限直接 413，不进入应用（快路径，零额外开销）
    - 分块传输（无 Content-Length）时：最多缓冲 limit+1 字节自行判定，超限 413，
      未超限再把缓冲体回放给应用
    """

    def __init__(self, app: ASGIApp, max_bytes: int, message: str = "",
                 drain_seconds: float = 5.0, drain_max_bytes: int = 8 * 1024 * 1024):
        self.app = app
        self.max_bytes = int(max_bytes)
        self.message = message or f"请求体过大，超过限制 {self.max_bytes // 1024 // 1024}MB"
        # 拒绝前最多花多少秒把剩余请求体读掉（只丢弃不缓存）。
        # 目的：客户端还在 send() 时若服务端直接 close，会产生 RST，客户端读不到 413，
        # 浏览器只会显示莫名其妙的网络错误。所以先排空、再响应、最后优雅关闭。
        self.drain_seconds = float(drain_seconds)
        # 只对「超出量不大」的请求做排空（如 600MB 传 500MB 上限）。
        # 超限很多时立即拒绝（与 nginx client_max_body_size 行为一致），避免白耗带宽。
        self.drain_max_bytes = int(drain_max_bytes)

    async def _drain(self, receive: Callable,
                     remaining_bytes: Optional[int] = None) -> bool:
        """限时排空剩余请求体。返回 True 表示已读到请求结束（可安全关闭连接）。"""
        deadline = time.time() + self.drain_seconds
        got = 0
        try:
            while True:
                left = deadline - time.time()
                if left <= 0:
                    return False
                msg = await asyncio.wait_for(receive(), timeout=left)
                if msg.get("type") != "http.request":
                    return False
                got += len(msg.get("body", b"") or b"")
                if remaining_bytes is not None and got >= remaining_bytes:
                    return True
                if not msg.get("more_body"):
                    return True
        except Exception:
            return False

    async def _reject(self, scope: Scope, receive: Callable, send: Callable,
                      received: int = 0, remaining: Optional[int] = None,
                      drain_first: bool = True) -> None:
        # 关键顺序：先排空请求体 → 再发响应 → 由 uvicorn 优雅关闭（无 RST）
        if drain_first:
            await self._drain(receive, remaining_bytes=remaining)
        body = json.dumps(
            {
                "ok": False,
                "code": "PAYLOAD_TOO_LARGE",
                "error": self.message,
                "limit_bytes": self.max_bytes,
                "received_bytes": received,
            },
            ensure_ascii=False,
        ).encode("utf-8")
        is_api = str(scope.get("path") or "").startswith("/api/")
        if not is_api:
            body = (
                f"<html><head><meta charset='utf-8'><title>413</title></head>"
                f"<body style='font-family:system-ui;padding:48px;text-align:center'>"
                f"<h2>上传内容过大</h2><p>{self.message}</p></body></html>"
            ).encode("utf-8")
            ctype = b"text/html; charset=utf-8"
        else:
            ctype = b"application/json; charset=utf-8"
        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", ctype),
                (b"content-length", str(len(body)).encode()),
                (b"connection", b"close"),
            ],
        })
        await send({"type": "http.response.body", "body": body, "more_body": False})

    async def __call__(self, scope: Scope, receive: Callable, send: Callable) -> None:
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        headers = scope.get("headers") or []
        content_length: Optional[int] = None
        for k, v in headers:
            if k == b"content-length":
                try:
                    content_length = int(v)
                except (TypeError, ValueError):
                    content_length = None
                break

        # 快路径：有 Content-Length 直接判定
        if content_length is not None:
            if content_length > self.max_bytes:
                overshoot = content_length - self.max_bytes
                return await self._reject(
                    scope, receive, send,
                    received=content_length,
                    remaining=content_length,
                    drain_first=overshoot <= self.drain_max_bytes,
                )
            return await self.app(scope, receive, send)

        # 分块传输：自行缓冲至多 limit+1
        buffered: List[bytes] = []
        total = 0
        more = True
        while more:
            msg = await receive()
            if msg.get("type") != "http.request":
                # http.disconnect 之类：直接交给应用处理
                async def _replay_first(m=msg):
                    return m
                return await self.app(scope, _replay_first, send)
            chunk = msg.get("body", b"") or b""
            total += len(chunk)
            if total > self.max_bytes:
                # 分块传输无法预知总量，只能限时排空
                return await self._reject(scope, receive, send, received=total,
                                          remaining=None, drain_first=True)
            buffered.append(chunk)
            more = bool(msg.get("more_body"))

        body = b"".join(buffered)
        sent = False

        async def _replay(_=None):
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return {"type": "http.disconnect"}

        return await self.app(scope, _replay, send)


# ══════════════════════════════════════════════════════════════════════
# 2. 安全响应头
# ══════════════════════════════════════════════════════════════════════
DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com https://cdn.jsdelivr.net; "
    "font-src 'self' data: https://fonts.gstatic.com; "
    "img-src 'self' data: blob: https:; "
    "media-src 'self' blob: data:; "
    "connect-src 'self' https:; "
    "worker-src 'self' blob:; "
    "frame-ancestors 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'"
)

# 面试通话页使用 getUserMedia → camera/microphone 必须允许 self
DEFAULT_PERMISSIONS_POLICY = (
    "geolocation=(), payment=(), usb=(), "
    "camera=(self), microphone=(self), display-capture=(self)"
)


class SecurityHeadersMiddleware:
    """给所有响应注入安全响应头，并隐藏 Server 头。"""

    def __init__(
        self,
        app: ASGIApp,
        *,
        csp: str = DEFAULT_CSP,
        hsts: bool = False,
        hsts_max_age: int = 31536000,
        frame_options: str = "SAMEORIGIN",
        referrer_policy: str = "strict-origin-when-cross-origin",
        permissions_policy: str = DEFAULT_PERMISSIONS_POLICY,
        server_name: str = "",
        enabled: bool = True,
        use_nonce: bool = True,
    ):
        self.app = app
        self.enabled = enabled
        self.csp = csp
        self.use_nonce = use_nonce
        self.extra = _header_bytes([
            ("X-Content-Type-Options", "nosniff"),
            ("X-Frame-Options", frame_options),
            ("Referrer-Policy", referrer_policy),
            ("Permissions-Policy", permissions_policy),
            ("Cross-Origin-Opener-Policy", "same-origin"),
        ])
        # 注意：CSP 不再放进静态头，改为每请求动态生成（含 nonce），见 __call__
        if hsts:
            self.extra.append(
                (b"strict-transport-security", f"max-age={int(hsts_max_age)}; includeSubDomains".encode())
            )
        self.server_name = server_name.encode("latin-1") if server_name else b""

    async def __call__(self, scope: Scope, receive: Callable, send: Callable) -> None:
        if not self.enabled or scope.get("type") != "http":
            return await self.app(scope, receive, send)

        name = self.server_name

        # 每请求生成 CSP nonce，供内联 script/style 使用（去 unsafe-inline 的关键）
        nz = secrets.token_urlsafe(18)
        CSP_NONCE.set(nz)
        csp_bytes = self._build_csp(nz)

        async def _send(message: Message):
            if message.get("type") == "http.response.start":
                headers = [
                    (k, v) for (k, v) in (message.get("headers") or []) if k != b"server"
                ]
                existing = {k for k, _ in headers}
                for k, v in self.extra:
                    if k not in existing:
                        headers.append((k, v))
                if csp_bytes and b"content-security-policy" not in existing:
                    headers.append((b"content-security-policy", csp_bytes))
                if name:
                    headers.append((b"server", name))
                message = {**message, "headers": headers}
            return await send(message)

        return await self.app(scope, receive, _send)

    def _build_csp(self, nonce: str) -> bytes:
        """按指令逐个生成 CSP：**只对 script-src 做 nonce 替换**。

        为什么 style-src 保留 'unsafe-inline'：Vue / Element Plus 等第三方库在运行时
        通过 setAttribute('style') / cssText 注入样式，收紧会导致界面样式大面积失效；
        真正导致 XSS 的向量在 script 侧，这里已用 nonce 堵住。
        'unsafe-eval' 同理：Vue 运行时模板编译依赖 new Function，移除会直接白屏。
        """
        if not self.csp:
            return b""
        out = []
        for part in self.csp.split(";"):
            d = part.strip()
            if not d:
                continue
            if d.startswith("script-src") and self.use_nonce:
                d = d.replace("'unsafe-inline'", f"'nonce-{nonce}'")
            out.append(d)
        return ("; ".join(out) + ";").encode("latin-1")


# ══════════════════════════════════════════════════════════════════════
# 2.5 CSRF 防护（双 Cookie 提交）
# ══════════════════════════════════════════════════════════════════════
class CsrfMiddleware:
    """双 Cookie 提交校验：中间件下发可读令牌，前端 fetch shim 自动带回 X-CSRF-Token。

    保护范围：带登录会话的 /api/* 非安全方法（POST/PUT/PATCH/DELETE）。
    理由：SameSite=Lax 只能挡跨站 Cookie，仍需显式令牌防御子域/协议降级等场景。
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        enabled: bool = True,
        cookie_secure: bool = False,
        check_prefixes: Iterable[str] = ("/api",),
        session_cookie: str = "session",
    ) -> None:
        self.app = app
        self.enabled = enabled
        self.cookie_secure = cookie_secure
        self.check_prefixes = tuple(check_prefixes)
        self.session_cookie = session_cookie

    def _deny(self, send: Callable) -> Callable:
        body = json.dumps(
            {"ok": False, "success": False, "error": "CSRF 校验失败，请刷新页面重试"},
            ensure_ascii=False,
        ).encode("utf-8")

        async def _send403():
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body, "more_body": False})

        return _send403

    async def __call__(self, scope: Scope, receive: Callable, send: Callable) -> None:
        if not self.enabled or scope.get("type") != "http":
            return await self.app(scope, receive, send)

        jar = _cookies_from_scope(scope)
        token = jar.get(CSRF_COOKIE) or ""
        method = str(scope.get("method") or "GET").upper()
        path = scope.get("path") or ""

        need_cookie = not token
        new_token = secrets.token_urlsafe(24) if need_cookie else ""

        # 只在「已有登录会话」+「API 写操作」时强制校验，避免误伤公开/预发接口
        if (
            method not in CSRF_SAFE_METHODS
            and path.startswith(self.check_prefixes)
            and jar.get(self.session_cookie)
        ):
            supplied = _header_to_lower(scope).get(CSRF_HEADER.encode(), b"").decode("latin-1")
            if not token or not supplied or not hmac.compare_digest(token, supplied):
                return await self._deny(send)()

        async def _send(message: Message):
            if need_cookie and message.get("type") == "http.response.start":
                attrs = f"{CSRF_COOKIE}={new_token}; Path=/; Max-Age=43200; SameSite=Lax"
                if self.cookie_secure:
                    attrs += "; Secure"
                headers = list(message.get("headers") or [])
                headers.append((b"set-cookie", attrs.encode("latin-1")))
                message = {**message, "headers": headers}
            return await send(message)

        return await self.app(scope, receive, _send)


# ══════════════════════════════════════════════════════════════════════
# 3. 限流（进程内滑动窗口）
# ══════════════════════════════════════════════════════════════════════
class RateLimitMiddleware:
    """按 IP 对指定路径限流（滑动窗口）。

    说明：限流状态保存在进程内，gunicorn 多 worker 下每个 worker 独立计数，
    因此实际放行量约为「配置值 × worker 数」。对爆破/轰炸类攻击已足够有效
    （把攻击成本提高 N 倍），若需精确全局限流请接 Redis。
    """

    def __init__(
        self,
        app: ASGIApp,
        rules: Dict[str, Tuple[int, int]],
        *,
        enabled: bool = True,
        trust_proxy: bool = False,
        max_keys: int = 20000,
    ):
        """rules: {路径: (次数, 窗口秒数)}"""
        self.app = app
        self.enabled = enabled
        self.trust_proxy = trust_proxy
        self.rules = {k: (int(n), int(w)) for k, (n, w) in (rules or {}).items()}
        self.max_keys = max_keys
        self._hits: Dict[str, Deque[float]] = defaultdict(deque)
        self._last_gc = time.time()

    def _gc(self, now: float) -> None:
        if now - self._last_gc < 120:
            return
        self._last_gc = now
        for key in list(self._hits.keys()):
            dq = self._hits[key]
            while dq and now - dq[0] > 3600:
                dq.popleft()
            if not dq:
                self._hits.pop(key, None)
        if len(self._hits) > self.max_keys:
            # 极端情况：清掉一半最旧的键，防止内存无界增长
            for key in list(self._hits.keys())[: self.max_keys // 2]:
                self._hits.pop(key, None)

    async def __call__(self, scope: Scope, receive: Callable, send: Callable) -> None:
        if not self.enabled or scope.get("type") != "http":
            return await self.app(scope, receive, send)

        path = str(scope.get("path") or "")
        rule = self.rules.get(path)
        if not rule:
            return await self.app(scope, receive, send)
        if str(scope.get("method") or "GET").upper() not in ("POST", "PUT", "PATCH", "DELETE"):
            return await self.app(scope, receive, send)

        limit, window = rule
        now = time.time()
        key = f"{client_ip(scope, self.trust_proxy)}|{path}"
        dq = self._hits[key]
        while dq and now - dq[0] > window:
            dq.popleft()
        self._gc(now)

        if len(dq) >= limit:
            retry = max(1, int(window - (now - dq[0])) + 1)
            body = json.dumps(
                {
                    "ok": False,
                    "code": "RATE_LIMITED",
                    "error": f"操作过于频繁，请 {retry} 秒后再试",
                    "retry_after": retry,
                },
                ensure_ascii=False,
            ).encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", str(retry).encode()),
                ],
            })
            await send({"type": "http.response.body", "body": body, "more_body": False})
            return

        dq.append(now)
        return await self.app(scope, receive, send)


# ══════════════════════════════════════════════════════════════════════
# 4. 限流（SQLite 共享滑动窗口，多 worker 精确计数）
# ══════════════════════════════════════════════════════════════════════
class SqliteRateLimitMiddleware:
    """按 IP 对指定路径限流，计数落在 SQLite —— **多 worker / 多进程精确生效**。

    为什么需要它：进程内计数在 `uvicorn --workers 2` 下每个 worker 各数一份，
    实测「10 次/分钟」会变成实际放行约 20 次，防护被 worker 数稀释。

    实现：单表 `rate_hits(key, ts)`，滑动窗口 = 先删过期行再计数。
    仅对注册进来的少数认证路径生效（低写入量），不会成为热点。
    """

    def __init__(
        self,
        app: ASGIApp,
        rules: Dict[str, Tuple[int, int]],
        *,
        db_path: str,
        enabled: bool = True,
        trust_proxy: bool = False,
        max_rows: int = 200000,
    ):
        self.app = app
        self.enabled = enabled
        self.trust_proxy = trust_proxy
        self.rules = {k: (int(n), int(w)) for k, (n, w) in (rules or {}).items()}
        self.db_path = str(db_path)
        self.max_rows = int(max_rows)
        self._last_gc = 0.0
        self._init_db()

    # —— SQLite 辅助 ——
    def _connect(self):
        import sqlite3

        con = sqlite3.connect(self.db_path, timeout=5.0)
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=4000")
        return con

    def _init_db(self) -> None:
        try:
            from pathlib import Path

            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as con:
                con.execute(
                    "CREATE TABLE IF NOT EXISTS rate_hits ("
                    "  key TEXT NOT NULL, ts REAL NOT NULL)"
                )
                con.execute("CREATE INDEX IF NOT EXISTS idx_rate_key_ts ON rate_hits(key, ts)")
        except Exception:
            # 数据库不可用时不阻塞启动；请求路径会退化为「放行」
            pass

    def _hit(self, key: str, limit: int, window: int) -> Tuple[bool, int, float]:
        """返回 (是否超额, 当前窗口内计数, 最早一次时间戳)。"""
        now = time.time()
        cut = now - window
        try:
            with self._connect() as con:
                con.execute("DELETE FROM rate_hits WHERE key = ? AND ts <= ?", (key, cut))
                n = con.execute(
                    "SELECT COUNT(*), MIN(ts) FROM rate_hits WHERE key = ?", (key,)
                ).fetchone()
                count = int(n[0] or 0)
                oldest = float(n[1] or now)
                if count >= limit:
                    return True, count, oldest
                con.execute("INSERT INTO rate_hits(key, ts) VALUES (?, ?)", (key, now))
                return False, count + 1, oldest
        except Exception:
            return False, 0, now

    def _gc(self, now: float) -> None:
        if now - self._last_gc < 300:
            return
        self._last_gc = now
        try:
            with self._connect() as con:
                con.execute("DELETE FROM rate_hits WHERE ts <= ?", (now - 3600,))
                total = con.execute("SELECT COUNT(*) FROM rate_hits").fetchone()[0]
                if total > self.max_rows:
                    con.execute(
                        "DELETE FROM rate_hits WHERE rowid IN ("
                        "  SELECT rowid FROM rate_hits ORDER BY ts ASC LIMIT ?)",
                        (int(total) - self.max_rows,),
                    )
        except Exception:
            pass

    async def __call__(self, scope: Scope, receive: Callable, send: Callable) -> None:
        if not self.enabled or scope.get("type") != "http":
            return await self.app(scope, receive, send)

        path = str(scope.get("path") or "")
        rule = self.rules.get(path)
        if not rule:
            return await self.app(scope, receive, send)
        if str(scope.get("method") or "GET").upper() not in ("POST", "PUT", "PATCH", "DELETE"):
            return await self.app(scope, receive, send)

        limit, window = rule
        key = f"{client_ip(scope, self.trust_proxy)}|{path}"
        # 同步 SQLite 调用放进线程池，避免阻塞事件循环
        over, _, oldest = await asyncio.to_thread(self._hit, key, limit, window)
        await asyncio.to_thread(self._gc, time.time())

        if over:
            retry = max(1, int(window - (time.time() - oldest)) + 1)
            body = json.dumps(
                {
                    "ok": False,
                    "code": "RATE_LIMITED",
                    "error": f"操作过于频繁，请 {retry} 秒后再试",
                    "retry_after": retry,
                },
                ensure_ascii=False,
            ).encode("utf-8")
            await send({
                "type": "http.response.start",
                "status": 429,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                    (b"retry-after", str(retry).encode()),
                ],
            })
            await send({"type": "http.response.body", "body": body, "more_body": False})
            return

        return await self.app(scope, receive, send)
