"""AgentForge · 本地智能体服务（FastAPI / ASGI）"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import sys
import time
import traceback
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, List, Optional, Union
from urllib.parse import quote

# Windows 控制台常见 GBK：尽早切 UTF-8，避免日志/子进程 emoji 炸编码
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
os.environ.setdefault("PYTHONUTF8", "1")
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

try:
    import _boot_codecs  # noqa: E402, F401
except Exception as _boot_err:
    print(f"_boot_codecs skip: {_boot_err}")

try:
    from services.codec_fix import ensure_zip_codecs  # noqa: E402

    ensure_zip_codecs()
except Exception as _codec_err:
    print(f"codec_fix skip: {_codec_err}")

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.gzip import GZipMiddleware
from starlette.middleware.sessions import SessionMiddleware
from werkzeug.utils import secure_filename

import tools  # noqa: F401
from config import (
    AGENT_DESCRIPTION,
    AGENT_NAME,
    AGENT_VERSION,
    DEBUG,
    DOWNLOAD_DIR,
    HOST,
    PORT,
    SECRET_KEY,
    UPLOAD_DIR,
    WORKSPACE,
)
from core.agent import YunZhanAgent
from core.registry import registry
from services import auth_bridge, dataset_service, upload_policy

STATIC_DIR = _ROOT / "static"
_ASSET_VER = "20260921b"


class _UploadAdapter:
    """兼容上传适配器：.filename / .save(path) / .read()。"""

    def __init__(self, filename: str, data: bytes):
        self.filename = filename or ""
        self._data = data or b""

    def save(self, path: str) -> None:
        Path(path).write_bytes(self._data)

    def read(self, *args, **kwargs) -> bytes:
        return self._data

    def head(self, n: int = 512) -> bytes:
        """内容嗅探用：只取开头若干字节，不把整个文件再复制一遍。"""
        try:
            return self._data[:n]
        except Exception:
            return b""


async def _json_body(request: Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


# Starlette 对 multipart 单字段默认上限仅 1MB，超过会抛 MultiPartException 并把
# 文件静默丢弃（表现为「大文件上传失败」）。这里显式放开到可配置上限。
# 未显式配 AGENT_UPLOAD_MAX_MB 时跟随 upload_policy 的单次总量，
# 避免「策略放行 500MB、multipart 解析器却在 200MB 处截断」这种两头不一致。
UPLOAD_MAX_MB = int(
    (os.getenv("AGENT_UPLOAD_MAX_MB") or "").strip() or upload_policy.MAX_TOTAL_MB
)
_MULTIPART_MAX_PART = max(UPLOAD_MAX_MB, 1) * 1024 * 1024


def _upload_form(request: Request):
    """统一带大小上限的 form 解析（含新旧 Starlette 参数兼容）。"""
    try:
        return request.form(max_part_size=_MULTIPART_MAX_PART)
    except TypeError:
        # 老版本 Starlette 不支持 max_part_size
        return request.form()


def _upload_too_large(request: Request):
    """按 Content-Length 预判超限，避免白读一遍再拒绝。"""
    try:
        raw = request.headers.get("content-length") or ""
        size = int(raw)
    except (TypeError, ValueError):
        return None
    if size > _MULTIPART_MAX_PART:
        return _j(
            {
                "ok": False,
                "error": f"上传内容超过 {UPLOAD_MAX_MB}MB 上限，请压缩或分卷后再试",
            },
            413,
        )
    return None


async def _form_map(request: Request) -> dict:
    try:
        form = await _upload_form(request)
    except Exception:
        return {}
    out: dict = {}
    for k, v in form.multi_items():
        if hasattr(v, "filename") and hasattr(v, "read"):
            continue
        out[k] = v
    return out


async def _upload_one(request: Request, *keys: str) -> Optional[_UploadAdapter]:
    try:
        form = await _upload_form(request)
    except Exception:
        return None
    for key in keys or ("file",):
        v = form.get(key)
        if v is not None and hasattr(v, "filename") and getattr(v, "filename", None):
            data = await v.read()
            return _UploadAdapter(Path(v.filename).name, data)
    return None


async def _upload_many(request: Request, *keys: str) -> List[_UploadAdapter]:
    try:
        form = await _upload_form(request)
    except Exception:
        return []
    out: List[_UploadAdapter] = []
    for key in keys or ("files", "file"):
        for v in form.getlist(key):
            if v is not None and hasattr(v, "filename") and getattr(v, "filename", None):
                data = await v.read()
                out.append(_UploadAdapter(Path(v.filename).name, data))
    return out


_NONCE_TAG_RE = re.compile(r"<(script|style)\b((?:(?!\bsrc=|\bhref=)[^>])*)>", re.I)


def _inject_csp_nonce(data: bytes, nonce: str) -> bytes:
    """给页面内的**内联** script/style 标签补 nonce（外链资源不受影响）。

    CSP 已去掉 script-src/style-src 的 unsafe-inline，内联块必须带 nonce 才能执行。
    外链 <script src=...> 由 'self' / CDN 白名单放行，不需要 nonce。
    """
    if not nonce:
        return data
    try:
        text = data.decode("utf-8")
    except Exception:
        return data
    out = _NONCE_TAG_RE.sub(lambda m: f'<{m.group(1)}{m.group(2)} nonce="{nonce}">', text)
    return out.encode("utf-8") if out != text else data


def _html_page(filename: str) -> Response:
    path = STATIC_DIR / filename
    data = path.read_bytes()
    try:
        from core.security import CSP_NONCE

        data = _inject_csp_nonce(data, CSP_NONCE.get())
    except Exception:
        pass
    return Response(
        content=data,
        media_type="text/html; charset=utf-8",
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
            "X-Agent-Page": filename,
            "X-Agent-Ver": _ASSET_VER,
        },
    )


def _j(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(content=data, status_code=status)


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # 后台预热 Co-Sight，避免首个 /api/meta 同步导入卡住整个事件循环（表现为按钮点了没反应）
    async def _warm_cosight():
        try:
            from services.cosight_bridge import is_cosight_available

            await asyncio.to_thread(is_cosight_available)
        except Exception:
            pass

    async def _ai_kb_monitor_loop():
        """定时监测：周一 00:00 论文/博客/GitHub；每天 01:00 今日 AI 动态。"""
        try:
            from services.kb_schedule import (
                describe_schedule,
                needs_catch_up,
                run_daily_news_refresh,
                run_weekly_kb_update,
                schedule_enabled,
                seconds_until_daily_news,
                seconds_until_weekly,
            )
        except Exception as e:
            print(f"kb schedule import warning: {e}")
            return

        if not schedule_enabled():
            print("kb schedule: disabled (AI_KB_SCHEDULE=0)")
            return

        info = describe_schedule()
        print(
            f"kb schedule: tz={info.get('tz')} "
            f"weekly={info['weekly']['when']} "
            f"daily_news={info['daily_news']['when']} "
            f"catch_up={info.get('catch_up')}"
        )
        await asyncio.sleep(5)

        async def _catch_up(kind: str) -> None:
            """错过档期（刚部署 / 长停机）时立即补跑一次，避免空窗一整周。"""
            try:
                if not needs_catch_up(kind):
                    return
                # 让启动期其他任务先跑，避免抢网络
                await asyncio.sleep(15)
                if kind == "weekly":
                    rep = await asyncio.to_thread(run_weekly_kb_update)
                    print(
                        f"kb weekly(catch-up): ok={rep.get('ok')} "
                        f"ingested={rep.get('ingested')} "
                        f"errors={len(rep.get('errors') or [])}"
                    )
                else:
                    rep = await asyncio.to_thread(run_daily_news_refresh)
                    cache = rep.get("cache") or {}
                    print(
                        f"kb daily-news(catch-up): ok={rep.get('ok')} "
                        f"date={cache.get('date')} count={cache.get('count')}"
                    )
            except Exception as e:
                print(f"kb catch-up warning ({kind}): {e}")

        async def _weekly_loop():
            await _catch_up("weekly")
            while True:
                wait_s = seconds_until_weekly()
                print(f"kb schedule: next weekly in {int(wait_s // 60)} min")
                await asyncio.sleep(wait_s)
                try:
                    report = await asyncio.to_thread(run_weekly_kb_update)
                    print(
                        f"kb weekly: ok={report.get('ok')} "
                        f"ingested={report.get('ingested')} "
                        f"skipped={report.get('skipped')} "
                        f"errors={len(report.get('errors') or [])}"
                    )
                except Exception as e:
                    print(f"kb weekly warning: {e}")
                # 避免同一分钟内重复触发
                await asyncio.sleep(60)

        async def _daily_news_loop():
            await _catch_up("daily_news")
            while True:
                wait_s = seconds_until_daily_news()
                print(f"kb schedule: next daily-news in {int(wait_s // 60)} min")
                await asyncio.sleep(wait_s)
                try:
                    report = await asyncio.to_thread(run_daily_news_refresh)
                    cache = report.get("cache") or {}
                    print(
                        f"kb daily-news: ok={report.get('ok')} "
                        f"date={cache.get('date')} count={cache.get('count')} "
                        f"ingest={((report.get('ingest') or {}).get('ingested'))}"
                    )
                except Exception as e:
                    print(f"kb daily-news warning: {e}")
                await asyncio.sleep(60)

        weekly_t = asyncio.create_task(_weekly_loop())
        daily_t = asyncio.create_task(_daily_news_loop())
        try:
            await asyncio.gather(weekly_t, daily_t)
        except asyncio.CancelledError:
            # 服务重启/关闭时后台循环被取消属正常流程：
            # 这里不再 re-raise，避免 uvicorn 打印 "Application shutdown failed" 的
            # 伪 Traceback（历史上被误判为线上故障，污染日志）。
            weekly_t.cancel()
            daily_t.cancel()

    async def _community_hot_refresh_loop():
        """按 COMMUNITY_HOT_REFRESH_MINUTES 重算社区 hot_score。"""
        await asyncio.sleep(12)
        while True:
            try:
                from config import COMMUNITY_HOT_REFRESH_MINUTES
                from services import local_community

                mins = max(5, int(COMMUNITY_HOT_REFRESH_MINUTES or 60))
                local_community.init_db()
                result = await asyncio.to_thread(local_community.refresh_all_hot)
                print(
                    f"community hot refresh: updated={result.get('updated')} "
                    f"next={mins}m"
                )
            except Exception as e:
                print(f"community hot refresh warning: {e}")
                mins = 60
            await asyncio.sleep(mins * 60)

    async def _open_csai_wiki_bootstrap():
        """若本地尚无 open-csai-wiki 镜像，启动后后台同步一次。"""
        await asyncio.sleep(5)
        try:
            from services.open_csai_wiki_sync import status, sync_open_csai_wiki

            st = status()
            if not st.get("enabled"):
                return
            if int(st.get("mirror_pages") or 0) > 0:
                print(f"open-csai-wiki: mirror ready pages={st.get('mirror_pages')}")
                return
            print("open-csai-wiki: bootstrap sync start…")
            result = await asyncio.to_thread(sync_open_csai_wiki, pull=True)
            if result.get("ok"):
                m = result.get("mirror") or {}
                print(f"open-csai-wiki: synced written={m.get('written')}")
            else:
                print(f"open-csai-wiki bootstrap warning: {result.get('error')}")
        except Exception as e:
            print(f"open-csai-wiki bootstrap warning: {e}")

    try:
        from services import activity_log

        activity_log.init_activity_db()
        print(f"activity: ready ({activity_log._db_path()})")
    except Exception as e:
        print(f"activity bootstrap warning: {e}")

    warm_task = asyncio.create_task(_warm_cosight())
    monitor_task = asyncio.create_task(_ai_kb_monitor_loop())
    hot_task = asyncio.create_task(_community_hot_refresh_loop())
    ocw_task = asyncio.create_task(_open_csai_wiki_bootstrap())
    try:
        yield
    finally:
        for t in (warm_task, monitor_task, hot_task, ocw_task):
            t.cancel()
        for t in (warm_task, monitor_task, hot_task, ocw_task):
            try:
                await t
            except asyncio.CancelledError:
                # 正常关闭路径：后台任务被取消不是异常
                pass
            except Exception:
                pass


app = FastAPI(
    title=AGENT_NAME,
    version=AGENT_VERSION,
    docs_url=None,
    redoc_url=None,
    lifespan=_lifespan,
)
_max_mb = int((__import__("os").getenv("MAX_UPLOAD_MB") or "500").strip() or "500")
_cors_raw = (__import__("os").getenv("AGENT_CORS_ORIGINS") or "").strip()
_cors_origins = [o.strip() for o in _cors_raw.split(",") if o.strip()]
if not _cors_origins:
    # 同域部署不需要 *；开发默认仅本机
    _cors_origins = [
        "http://127.0.0.1:5100",
        "http://localhost:5100",
        "http://127.0.0.1:5000",
        "http://localhost:5000",
    ]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
class _BodyStaticFiles(StaticFiles):
    """用内存正文下发静态文件，避开 pathsend 在部分环境下「有头无体」。"""

    def file_response(self, full_path, stat_result, scope, status_code: int = 200):
        # 小文件直接读入；站点 logo/css/js 均远小于阈值
        data = Path(full_path).read_bytes()
        fr = FileResponse(full_path, status_code=status_code, stat_result=stat_result)
        headers = {
            k.decode("latin-1"): v.decode("latin-1")
            for k, v in fr.raw_headers
            if k.lower() not in {b"content-length"}
        }
        return Response(
            content=data,
            status_code=status_code,
            media_type=fr.media_type,
            headers=headers,
        )


if STATIC_DIR.is_dir():
    app.mount("/static", _BodyStaticFiles(directory=str(STATIC_DIR)), name="static")

_SESSIONS: dict = {}

_PUBLIC_EXACT = {
    "/login",
    "/logout",
    "/api/auth/login",
    "/api/auth/register",
    "/api/auth/send-code",
    "/api/auth/logout",
    "/api/auth/me",
    "/api/health",
    # 以下两个端点自带鉴权（/api/health/detail 需登录或令牌；/api/metrics 需令牌），
    # 放在 AuthGate 白名单里由路由自行判定，否则运维/监控无法用令牌访问。
    "/api/health/detail",
    "/api/metrics",
    "/favicon.ico",
    "/privacy",
    "/terms",
    "/admin",
    "/community",
    "/ai-wiki",
    "/api/community/categories",
    "/api/ai-wiki/overview",
    "/api/kb/schedule",
    "/api/learning/rubric",
}
_PUBLIC_PREFIX = ("/static/", "/api/auth/avatar/", "/api/learning/quiz/")


def _safe_file_response(
    path,
    *,
    filename: str | None = None,
    media_type: str | None = None,
    headers: dict | None = None,
    as_attachment: bool = False,
):
    """下发本地文件，避免 FileResponse pathsend 在部分环境「有头无体」。

    小文件读入内存；大文件用 StreamingResponse 分块（同样走 body，不走 pathsend）。
    """
    from mimetypes import guess_type
    from urllib.parse import quote

    p = Path(path)
    if not p.is_file():
        return Response(status_code=404)
    size = p.stat().st_size
    mt = media_type or (guess_type(str(p))[0] or "application/octet-stream")
    hdrs = {str(k): str(v) for k, v in (headers or {}).items()}
    if filename:
        q = quote(filename)
        disp = "attachment" if as_attachment else "inline"
        # ASCII fallback + RFC5987
        safe_ascii = "".join(ch if ord(ch) < 128 else "_" for ch in filename) or "file"
        hdrs["content-disposition"] = (
            f"{disp}; filename=\"{safe_ascii}\"; filename*=UTF-8''{q}"
        )
    # 本栈中间件下 StreamingResponse 易出现「200 但 IncompleteRead / ASGI 未完成」；
    # 下载接口已跳过 GZip，512MB 内整包下发（增强 zip 常见 100–200MB）。
    if size <= 512 * 1024 * 1024:
        data = p.read_bytes()
        hdrs["content-length"] = str(len(data))
        return Response(content=data, media_type=mt, headers=hdrs)

    def _iter():
        with p.open("rb") as f:
            while True:
                chunk = f.read(256 * 1024)
                if not chunk:
                    break
                yield chunk

    # 超大文件仍尝试分块，并显式 Content-Length，便于客户端进度与完整性校验
    hdrs["content-length"] = str(size)
    return StreamingResponse(_iter(), media_type=mt, headers=hdrs)


def _is_public_community_read(method: str, path: str) -> bool:
    """社区游客可读：推荐 Feed / 帖子列表与详情 / 附件下载。写操作仍须登录。"""
    m = (method or "GET").upper()
    if m not in ("GET", "HEAD"):
        return False
    if path == "/api/community/feed":
        return True
    if path == "/api/community/posts":
        return True
    if path.startswith("/api/community/posts/") and path.count("/") == 4:
        # /api/community/posts/{id}
        return True
    if path.startswith("/api/community/posts/") and path.endswith("/download"):
        return True
    # 回复配图 / 回复附件：与帖子附件一样可读
    if path.startswith("/api/community/replies/") and (
        "/images/" in path or path.endswith("/download")
    ):
        return True
    return False


def _is_public_ai_wiki_read(method: str, path: str) -> bool:
    """AI Wiki 学习页游客可读。"""
    m = (method or "GET").upper()
    if path == "/api/ai-wiki/translate" and m == "POST":
        return True
    if path == "/api/ai-wiki/translate-texts" and m == "POST":
        return True
    if path in (
        "/api/ai-wiki/engagement",
        "/api/ai-wiki/engagement/click",
        "/api/ai-wiki/engagement/favorite",
        "/api/ai-wiki/resolve",
    ) and m in ("GET", "POST"):
        return True
    if m not in ("GET", "HEAD"):
        return False
    if path in (
        "/api/ai-wiki/overview",
        "/api/ai-wiki/tree",
        "/api/ai-wiki/page",
        "/api/ai-wiki/search",
        "/api/ai-wiki/entry",
        "/api/ai-wiki/daily-news",
        "/api/ai-wiki/resolve",
        # 首页「我的订阅」引导：未登录也可读 home bundle；写操作仍须登录
        "/api/ai-wiki/subscriptions",
        "/api/ai-wiki/subscriptions/search",
    ):
        return True
    return False


def _agent() -> YunZhanAgent:
    return YunZhanAgent(registry)


def _logged_in(request: Request) -> bool:
    try:
        return bool(request.session.get("user_id"))
    except AssertionError:
        return False


def _auth_required_json():
    return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)


class _AuthGateMiddleware:
    """纯 ASGI 鉴权门（勿用 BaseHTTPMiddleware）。

    StaticFiles/FileResponse 使用 http.response.pathsend；BaseHTTPMiddleware
    会缓冲/改写响应，导致 /static/* 出现「有 Content-Length、正文为空」——
    logo/CSS/JS 裂图，csrf-shim.js 加载失败后又表现为 CSRF 校验失败。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)

        path = scope.get("path") or "/"
        method = str(scope.get("method") or "GET")

        # 静态资源必须零包裹直通，保留 pathsend
        if path.startswith("/static/"):
            return await self.app(scope, receive, send)

        session = scope.get("session") or {}
        try:
            from config import bind_request_user

            # 管理槽登录只有 admin_id；审计/限流仍绑定真实用户 id
            bind_request_user(session.get("user_id") or session.get("admin_id"))
        except Exception as e:
            traceback.print_exc()
            if path.startswith("/api/"):
                resp = _j(
                    {
                        "ok": False,
                        "success": False,
                        "error": f"请求预处理失败: {e}",
                    },
                    500,
                )
                return await resp(scope, receive, send)

        # 业务槽 user_id 或管理槽 admin_id 任一即可过 AuthGate；
        # /api/admin/* 仍由 require_admin 校验白名单，业务 API 仍看 user_id。
        logged = bool(session.get("user_id") or session.get("admin_id"))
        if path in _PUBLIC_EXACT or path.startswith(_PUBLIC_PREFIX):
            return await self.app(scope, receive, send)
        if _is_public_community_read(method, path):
            return await self.app(scope, receive, send)
        if _is_public_ai_wiki_read(method, path):
            return await self.app(scope, receive, send)
        if logged:
            return await self.app(scope, receive, send)
        if path.startswith("/api/"):
            return await _auth_required_json()(scope, receive, send)
        nxt = path if path != "/" else "/"
        resp = RedirectResponse(url=f"/login?next={quote(nxt)}", status_code=302)
        return await resp(scope, receive, send)


# —— 安全加固中间件（P0-1 / P0-4 / P0-5）——
# 注意：Starlette 后添加的中间件更靠外。
#   BodySize / RateLimit 必须尽量靠外，才能在「解析表单之前」就拦掉超大请求体，
#   否则内存已被 multipart 占满，限流也白做。
#   SecurityHeaders 的注册放在 app.py 末尾（最后注册 → 最外层），
#   以保证 413 / 429 / 302 这些提前返回的响应同样带安全响应头。
from core.security import (  # noqa: E402
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    SqliteRateLimitMiddleware,
)
from config import (  # noqa: E402
    COOKIE_SECURE,
    MAX_UPLOAD_BYTES,
    RATE_LIMIT_BACKEND,
    RATE_LIMIT_DB,
    RATE_LIMIT_ENABLED,
    RATE_LIMIT_RULES,
    RATE_LIMIT_TRUST_PROXY,
)

# 后添加的中间件更靠外：Session 必须包在 AuthGate 之外
# 注意：Starlette 后 add 的中间件先执行；Session 在外层才能给 AuthGate 读 cookie
app.add_middleware(_AuthGateMiddleware)
app.add_middleware(
    SessionMiddleware,
    secret_key=SECRET_KEY,
    session_cookie="session",
    same_site="lax",
    https_only=COOKIE_SECURE,
    max_age=12 * 3600, 
)

# 限流：默认用 SQLite 后端 —— 多 worker 下计数共享，阈值不再被 worker 数稀释
if RATE_LIMIT_BACKEND == "memory":
    app.add_middleware(
        RateLimitMiddleware,
        rules=RATE_LIMIT_RULES,
        enabled=RATE_LIMIT_ENABLED,
        trust_proxy=RATE_LIMIT_TRUST_PROXY,
    )
else:
    app.add_middleware(
        SqliteRateLimitMiddleware,
        rules=RATE_LIMIT_RULES,
        db_path=RATE_LIMIT_DB,
        enabled=RATE_LIMIT_ENABLED,
        trust_proxy=RATE_LIMIT_TRUST_PROXY,
    )
app.add_middleware(BodySizeLimitMiddleware, max_bytes=MAX_UPLOAD_BYTES)


class _NoCacheHtmlMiddleware:
    """HTML 禁缓存；/static/ 直通，避免破坏 FileResponse pathsend。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path") or ""
        if path.startswith("/static/"):
            return await self.app(scope, receive, send)

        async def _send(message):
            if message.get("type") == "http.response.start":
                headers = MutableHeaders(scope=message)
                ct = (headers.get("content-type") or "").lower()
                if path.endswith(".html") or "text/html" in ct:
                    headers["cache-control"] = (
                        "no-store, no-cache, must-revalidate, max-age=0"
                    )
                    headers["pragma"] = "no-cache"
            await send(message)

        return await self.app(scope, receive, _send)


app.add_middleware(_NoCacheHtmlMiddleware)


@app.get("/login")
async def login_page(request: Request):
    # 已登录时仍返回登录页，由前端展示「进入 / 退出」，避免误以为可免登进站
    return _html_page("login.html")


@app.get("/logout")
async def logout_page(request: Request):
    """浏览器可直接点击的退出入口（不依赖前端 JS）。

    ?scope=user|admin|all ：默认 all（兼容旧链接）；业务站可传 user，管理台传 admin。
    """
    from services.admin_gate import clear_admin_session, clear_user_session

    scope = (request.query_params.get("scope") or "all").strip().lower()
    try:
        if scope == "admin":
            clear_admin_session(request)
        elif scope == "user":
            clear_user_session(request)
        else:
            request.session.clear()
    except Exception:
        pass
    still = bool(request.session.get("user_id") or request.session.get("admin_id"))
    dest = "/admin" if scope == "admin" else "/login?logged_out=1"
    if scope == "admin" and still:
        dest = "/admin"
    elif scope == "user" and request.session.get("admin_id"):
        dest = "/login?logged_out=1"
    resp = RedirectResponse(url=dest, status_code=302)
    if not still:
        resp.delete_cookie("session", path="/", samesite="lax")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.post("/api/auth/login")
async def auth_login(request: Request):
    try:
        data = await _json_body(request)
        email = (data.get("email") or "").strip().lower()
        password = data.get("password") or ""
        # scope=admin：只写入管理槽，不顶掉业务用户登录
        scope = (data.get("scope") or "user").strip().lower() or "user"
        if scope not in ("user", "admin"):
            scope = "user"
        if not email or not password:
            return _j({"ok": False, "success": False, "error": "请输入邮箱和密码"}, 400)

        # —— 账号维度失败锁定（P1-6）：换 IP 也无法绕过的撞库防护 ——
        from config import LOGIN_GUARD_ENABLED, LOGIN_MAX_FAILS, RATE_LIMIT_TRUST_PROXY
        from services import login_guard

        if LOGIN_GUARD_ENABLED:
            locked, unlock_in, _ = login_guard.check(email)
            if locked:
                return _j(
                    {
                        "ok": False,
                        "success": False,
                        "code": "ACCOUNT_LOCKED",
                        "error": f"该账号连续登录失败次数过多，请 {unlock_in // 60 + 1} 分钟后再试",
                        "retry_after": unlock_in,
                    },
                    429,
                )

        def _client_ip() -> str:
            try:
                from core.security import client_ip as _cip

                return _cip(request.scope, RATE_LIMIT_TRUST_PROXY)
            except Exception:
                return ""

        try:
            auth_bridge.bootstrap_auth_db()
        except Exception as e:
            traceback.print_exc()
            return _j(
                    {
                        "ok": False,
                        "success": False,
                        "error": f"账号库初始化失败（请检查 workspace 写权限）: {e}",
                    }
                , 500)
        try:
            ok, uid, err = auth_bridge.verify_login(email, password)
        except Exception as e:
            traceback.print_exc()
            return _j({"ok": False, "success": False, "error": f"登录服务不可用：{e}"}, 500)
        if not ok or not uid:
            try:
                from services import activity_log

                activity_log.record_from_request(
                    request,
                    "auth.login.fail",
                    status="fail",
                    meta={"email": activity_log.mask_email(email)},
                )
            except Exception:
                pass
            if LOGIN_GUARD_ENABLED:
                locked, _, count = login_guard.record_failure(email, _client_ip())
                if locked:
                    return _j(
                        {
                            "ok": False,
                            "success": False,
                            "code": "ACCOUNT_LOCKED",
                            "error": "连续登录失败次数过多，账号已临时锁定 15 分钟",
                        },
                        429,
                    )
                if count >= 3:
                    return _j(
                        {
                            "ok": False,
                            "success": False,
                            "error": f"邮箱或密码错误（再失败 {max(1, LOGIN_MAX_FAILS - count)} 次将锁定账号）",
                        },
                        400,
                    )
            return _j({"ok": False, "success": False, "error": err or "登录失败"}, 400)
        if LOGIN_GUARD_ENABLED:
            login_guard.record_success(email)
        from services.admin_gate import email_is_admin, set_admin_session

        admin_flag = email_is_admin(email)
        user = auth_bridge.get_user_public(int(uid)) or {}
        uname = user.get("username") or ""
        if scope == "admin":
            if not admin_flag:
                return _j(
                    {"ok": False, "success": False, "error": "该账号不是独立管理员"},
                    403,
                )
            # 只写管理槽，保留业务用户 session
            set_admin_session(request, user_id=int(uid), email=email, username=uname)
        else:
            request.session["user_id"] = int(uid)
            request.session["user_email"] = email
            request.session["user_name"] = uname
            # 业务槽登录管理员时，同步点亮管理槽，便于进后台且不互相覆盖
            if admin_flag:
                set_admin_session(request, user_id=int(uid), email=email, username=uname)
        try:
            from services import activity_log

            activity_log.record_from_request(
                request,
                "auth.login.success",
                user_id=int(uid),
                meta={
                    "email": activity_log.mask_email(email),
                    "is_admin": bool(admin_flag),
                    "scope": scope,
                },
            )
        except Exception:
            pass
        return _j(
            {
                "ok": True,
                "success": True,
                "email": email,
                "username": uname,
                "is_admin": admin_flag,
                "scope": scope,
                "admin_logged_in": bool(
                    request.session.get("admin_id") and admin_flag
                ),
                # 独立管理员登录后直达后台；业务账号仍进对话首页
                "redirect": "/admin" if (admin_flag or scope == "admin") else "/",
            }
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": f"登录异常: {e}"}, 500)
@app.post("/api/auth/send-code")
async def auth_send_code(request: Request):
    """发送邮箱验证码。purpose=register（注册）| password（登录后改密）| reset（忘记密码）。"""
    try:
        from services import register_code

        data = await _json_body(request)
        purpose = (data.get("purpose") or "register").strip().lower() or "register"
        if purpose == "password":
            if not _logged_in(request):
                return _auth_required_json()
            email = (request.session.get("user_email") or "").strip().lower()
            if not email:
                try:
                    pub = auth_bridge.get_user_public(int(request.session.get("user_id")))
                    email = ((pub or {}).get("email") or "").strip().lower()
                except Exception:
                    email = ""
            if not email:
                return _j({"ok": False, "success": False, "error": "账号未绑定邮箱"}, 400)
        elif purpose == "reset":
            email = (data.get("email") or "").strip().lower()
            if not email:
                return _j({"ok": False, "success": False, "error": "请先填写 QQ 邮箱"}, 400)
            try:
                from services import local_auth

                if not local_auth.get_user_by_email(email):
                    return _j({"ok": False, "success": False, "error": "该邮箱未注册"}, 400)
            except Exception as e:
                return _j({"ok": False, "success": False, "error": f"校验账号失败: {e}"}, 500)
        else:
            email = (data.get("email") or "").strip().lower()
        if not email:
            return _j({"ok": False, "success": False, "error": "请先填写 QQ 邮箱"}, 400)
        try:
            from services import local_auth

            if local_auth.get_user_by_email(email):
                return _j({"ok": False, "success": False, "error": "该邮箱已注册，请直接登录"}, 400)
        except Exception:
            pass
        ok, msg, code = register_code.issue_code(email, purpose=purpose)
        if not ok:
            return _j({"ok": False, "success": False, "error": msg}, 400)
        out = {"ok": True, "success": True, "message": msg, "email": email}
        if code:
            out["dev_code"] = code
            out["code"] = code
        return _j(out)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": f"发送验证码失败: {e}"}, 500)


@app.post("/api/auth/reset-password")
async def auth_reset_password(request: Request):
    """忘记密码：邮箱验证码 + 新密码（无需登录）。"""
    try:
        from services import register_code

        data = await _json_body(request)
        email = (data.get("email") or "").strip().lower()
        code = (data.get("code") or data.get("verify_code") or data.get("email_code") or "").strip()
        password = data.get("password") or ""
        confirm = data.get("password_confirm") or data.get("confirm") or ""
        if not email:
            return _j({"ok": False, "success": False, "error": "请填写 QQ 邮箱"}, 400)
        if not code:
            return _j({"ok": False, "success": False, "error": "请填写邮箱验证码"}, 400)
        if not password:
            return _j({"ok": False, "success": False, "error": "请填写新密码"}, 400)
        if password != confirm:
            return _j({"ok": False, "success": False, "error": "两次输入的新密码不一致"}, 400)
        vok, verr = register_code.verify_code(email, code, purpose="reset")
        if not vok:
            return _j({"ok": False, "success": False, "error": verr or "验证码无效"}, 400)
        try:
            auth_bridge.bootstrap_auth_db()
        except Exception:
            pass
        ok, err = auth_bridge.reset_password(email, password)
        if not ok:
            return _j({"ok": False, "success": False, "error": err or "重置失败"}, 400)
        try:
            from services import activity_log

            activity_log.record_from_request(
                request,
                "auth.password.reset",
                meta={"email": activity_log.mask_email(email)},
            )
        except Exception:
            pass
        return _j(
            {
                "ok": True,
                "success": True,
                "message": "密码已重置，请使用新密码登录",
                "email": email,
            }
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": f"重置密码失败: {e}"}, 500)
@app.post("/api/auth/register")
async def auth_register(request: Request):
    """校验邮箱验证码后再注册。"""
    try:
        from services import register_code

        data = await _json_body(request)
        username = (data.get("username") or "").strip()
        email = (data.get("email") or "").strip().lower()
        password = data.get("password") or ""
        code = (data.get("code") or data.get("verify_code") or "").strip()
        try:
            auth_bridge.bootstrap_auth_db()
        except Exception as e:
            traceback.print_exc()
            return _j(
                {
                    "ok": False,
                    "success": False,
                    "error": f"账号库初始化失败（检查 workspace 写权限）: {e}",
                }
            ), 500
        vok, verr = register_code.verify_code(email, code)
        if not vok:
            return _j({"ok": False, "success": False, "error": verr or "验证码无效"}, 400)
        try:
            ok, uid, err = auth_bridge.register_user(username, email, password)
        except Exception as e:
            traceback.print_exc()
            return _j({"ok": False, "success": False, "error": f"注册服务不可用：{e}"}, 500)
        if not ok or not uid:
            return _j({"ok": False, "success": False, "error": err or "注册失败"}, 400)
        request.session["user_id"] = int(uid)
        request.session["user_email"] = email
        request.session["user_name"] = username
        try:
            from services import activity_log

            activity_log.record_from_request(
                request,
                "auth.register",
                user_id=int(uid),
                meta={"email": activity_log.mask_email(email)},
            )
        except Exception:
            pass
        return _j(
            {
                "ok": True,
                "success": True,
                "email": email,
                "username": username,
                "redirect": "/",
            }
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": f"注册异常: {e}"}, 500)
@app.post("/api/auth/logout")
async def auth_logout(request: Request):
    """退出。body/query scope=user|admin|all（默认 all，兼容旧客户端）。"""
    from services.admin_gate import clear_admin_session, clear_user_session

    try:
        data = await _json_body(request)
    except Exception:
        data = {}
    if not isinstance(data, dict):
        data = {}
    scope = (
        (data.get("scope") or request.query_params.get("scope") or "all")
        .strip()
        .lower()
    )
    try:
        from services import activity_log

        activity_log.record_from_request(
            request, "auth.logout", meta={"scope": scope}
        )
    except Exception:
        pass
    try:
        if scope == "admin":
            clear_admin_session(request)
        elif scope == "user":
            clear_user_session(request)
        else:
            request.session.clear()
    except Exception:
        pass
    still = bool(request.session.get("user_id") or request.session.get("admin_id"))
    resp = _j({"ok": True, "success": True, "scope": scope, "session_kept": still})
    if not still:
        resp.delete_cookie("session", path="/", samesite="lax")
    resp.headers["Cache-Control"] = "no-store"
    return resp


@app.get("/api/auth/me")
async def auth_me(request: Request):
    uid = request.session.get("user_id")
    email = request.session.get("user_email")
    username = request.session.get("user_name")
    avatar = "/static/logo/default-avatar.svg"
    bio = ""
    if uid:
        try:
            pub = auth_bridge.get_user_public(int(uid))
            if pub:
                email = pub.get("email") or email
                username = pub.get("username") or username
                avatar = pub.get("avatar") or avatar
                bio = pub.get("bio") or ""
                request.session["user_email"] = email
                request.session["user_name"] = username
                request.session["user_avatar"] = avatar
        except Exception:
            pass
    from services.admin_gate import admin_public_flags, admin_session_active, is_admin as _is_admin_user

    admin_flag = bool(_is_admin_user(request))
    admin_flags = admin_public_flags(request)
    quota = None
    if uid is not None and _logged_in(request):
        try:
            from services import token_quota
            from services.user_studio import llm_overrides, load_studio

            studio = load_studio(int(uid))
            quota = token_quota.status(
                int(uid),
                email=str(email or ""),
                username=str(username or ""),
                has_byok=bool(llm_overrides(studio)),
            )
        except Exception:
            quota = None
    return _j(
        {
            "ok": True,
            "success": True,
            "logged_in": _logged_in(request),
            "user_id": uid,
            "email": email,
            "username": username,
            "avatar": avatar,
            "bio": bio,
            "is_admin": admin_flag,
            "admin_logged_in": bool(admin_flags.get("admin_logged_in")),
            "admin_email": admin_flags.get("admin_email") or "",
            "token_quota": quota,
            "user": {
                "user_id": uid,
                "email": email,
                "username": username,
                "avatar": avatar,
                "bio": bio,
                "is_admin": admin_flag,
            },
            "admin": {
                "logged_in": admin_session_active(request),
                "email": admin_flags.get("admin_email") or "",
                "user_id": request.session.get("admin_id"),
            },
        }
    )


@app.get("/api/auth/avatar/{user_id}")
async def auth_avatar_file(user_id: int):
    """返回用户头像文件；无则回落默认头像。"""
    from fastapi.responses import FileResponse, RedirectResponse
    from services import local_auth
    from config import WORKSPACE

    default = "/static/logo/default-avatar.svg"
    try:
        uid = int(user_id)
    except Exception:
        return RedirectResponse(default)
    raw = local_auth.get_user_avatar_path(uid) or ""
    # DB 可能存相对路径或完整 API 路径
    root = WORKSPACE / "users" / str(uid)
    candidates = []
    if raw and not raw.startswith("http") and not raw.startswith("/static/"):
        p = Path(raw)
        if not p.is_absolute():
            candidates.append(root / p.name)
            candidates.append(WORKSPACE / raw.replace("\\", "/"))
        else:
            candidates.append(p)
    for ext in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        candidates.append(root / f"avatar{ext}")
    for p in candidates:
        try:
            if p.is_file():
                return _safe_file_response(
                    p, headers={"Cache-Control": "no-store"}
                )
        except Exception:
            continue
    return RedirectResponse(default)


@app.post("/api/auth/avatar")
async def auth_avatar_upload(request: Request):
    """上传当前用户头像（jpg/png/webp/gif，≤2MB）。"""
    if not _logged_in(request):
        return _auth_required_json()
    uid = request.session.get("user_id")
    from config import WORKSPACE
    from services import local_auth

    if (big := _upload_too_large(request)) is not None:
        return big
    # 必须用带上限的 form 解析：Starlette 默认单字段只放行 1MB，
    # 不这样就变成「接口允许 2MB、解析器却在 1MB 处静默丢弃」
    form = await _upload_form(request)
    up = form.get("file") or form.get("avatar")
    if up is None or not getattr(up, "filename", None):
        return _j({"ok": False, "error": "请选择头像图片"}, 400)
    filename = str(up.filename).lower()
    ext = ".jpg"
    for e in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        if filename.endswith(e):
            ext = ".jpg" if e == ".jpeg" else e
            break
    else:
        return _j({"ok": False, "error": "仅支持 jpg / png / webp / gif"}, 400)
    raw = await up.read()
    if not raw:
        return _j({"ok": False, "error": "文件为空"}, 400)
    if len(raw) > 2_000_000:
        return _j({"ok": False, "error": "头像不能超过 2MB"}, 400)
    root = WORKSPACE / "users" / str(int(uid))
    root.mkdir(parents=True, exist_ok=True)
    # 清掉旧扩展名
    for old in root.glob("avatar.*"):
        try:
            old.unlink()
        except Exception:
            pass
    dest = root / f"avatar{ext}"
    dest.write_bytes(raw)
    url = f"/api/auth/avatar/{int(uid)}?v={int(__import__('time').time())}"
    local_auth.set_user_avatar(int(uid), url.split("?")[0])
    request.session["user_avatar"] = url
    pub = auth_bridge.get_user_public(int(uid)) or {}
    pub["avatar"] = url
    return _j({"ok": True, "avatar": url, "user": pub})


@app.post("/api/auth/profile")
async def auth_update_profile(request: Request):
    if not _logged_in(request):
        return _auth_required_json()
    try:
        data = await request.json()
    except Exception:
        data = {}
    uid = request.session.get("user_id")
    new_pwd = data.get("password") or ""
    confirm = data.get("password_confirm") or ""
    if new_pwd and new_pwd != confirm:
        return _j({"ok": False, "error": "两次输入的新密码不一致"}, 400)
    if new_pwd:
        from services import register_code

        email = (request.session.get("user_email") or "").strip().lower()
        if not email:
            try:
                pub0 = auth_bridge.get_user_public(int(uid))
                email = ((pub0 or {}).get("email") or "").strip().lower()
            except Exception:
                email = ""
        code = (data.get("email_code") or data.get("code") or data.get("verify_code") or "").strip()
        if not email:
            return _j({"ok": False, "error": "账号未绑定邮箱，无法验证改密"}, 400)
        if not code:
            return _j({"ok": False, "error": "修改密码请先获取并填写邮箱验证码"}, 400)
        vok, verr = register_code.verify_code(email, code, purpose="password")
        if not vok:
            return _j({"ok": False, "error": verr or "邮箱验证码无效"}, 400)
    # 昵称 / 简介是公开可见内容，同样过审核
    from services import content_moderation

    blocked = content_moderation.guard(
        [data.get("username") or "", data.get("bio") or ""],
        scene="profile",
        uid=uid,
    )
    if blocked:
        return _j(blocked, 400)
    try:
        ok, err, pub = auth_bridge.update_profile(
            int(uid),
            username=(data.get("username") or "").strip(),
            email=(data.get("email") or "").strip().lower(),
            password=new_pwd,
            current_password=(data.get("current_password") or ""),
            bio=(data.get("bio") or "").strip(),
        )
    except Exception as e:
        return _j({"ok": False, "error": f"保存失败：{e}"}, 500)
    if not ok:
        return _j({"ok": False, "error": err or "保存失败"}, 400)
    request.session["user_email"] = (pub or {}).get("email") or ""
    request.session["user_name"] = (pub or {}).get("username") or ""
    request.session["user_avatar"] = (pub or {}).get("avatar") or "/static/logo/default-avatar.svg"
    return _j(
        {
            "ok": True,
            "success": True,
            "message": "资料已更新" if not new_pwd else "资料与密码已更新",
            "user": {
                "user_id": uid,
                "email": request.session["user_email"],
                "username": request.session["user_name"],
                "avatar": request.session["user_avatar"],
                "bio": (pub or {}).get("bio") or "",
            },
        }
    )


@app.get("/")
async def index(request: Request):
    return _html_page("index.html")


@app.get("/favicon.ico")
async def favicon():
    # 浏览器会自动请求；勿走登录拦截，避免 /login?next=/favicon.ico
    # 优先返回新版 PNG（页面内已用 SVG 图标，这里主要兼容老浏览器标签页）
    for cand in (
        "agentforge-favicon-32.png",
        "favicon-32.png",
        "toolstack-favicon-32.png",
    ):
        ico = STATIC_DIR / "logo" / cand
        if ico.is_file():
            return _safe_file_response(
                ico,
                media_type="image/png",
                headers={"Cache-Control": "no-cache, must-revalidate"},
            )
    return Response(status_code=204)


@app.get("/annotate")
async def annotate_page(request: Request):
    return _html_page("annotate.html")


@app.get("/profile")
async def profile_page(request: Request):
    return _html_page("profile.html")


@app.get("/community")
async def community_page(request: Request):
    return _html_page("community.html")


@app.get("/ai-wiki")
async def ai_wiki_page(request: Request):
    return _html_page("ai_wiki.html")


@app.get("/tools/ai-wiki")
async def tools_ai_wiki(request: Request):
    return RedirectResponse(url="/ai-wiki", status_code=302)


@app.get("/analyze")
async def analyze_page(request: Request):
    mode = (request.query_params.get("mode") or "").strip().lower()
    # 项目分析 / 简历优化已并入智能体对话，旧链接跳回首页任务入口
    if mode in ("project", "resume", "resume_review", "resume_rewrite"):
        task = "resume" if mode.startswith("resume") else "project"
        return RedirectResponse(url=f"/?task={task}", status_code=302)
    return _html_page("analyze.html")


@app.get("/project")
async def project_page(request: Request):
    return RedirectResponse(url="/?task=project", status_code=302)


@app.get("/resume")
async def resume_page(request: Request):
    return RedirectResponse(url="/?task=resume", status_code=302)


@app.get("/interview")
async def interview_page(request: Request):
    return RedirectResponse(url="/analyze?mode=interview", status_code=302)


# 与原站 Vue 路径兼容，避免习惯路径 404
@app.get("/tools/community")
async def tools_community(request: Request):
    return RedirectResponse(url="/community", status_code=302)


@app.get("/tools/ai-analysis")
@app.get("/tools/ai-analysis/")
async def tools_ai_analysis_index(request: Request):
    return RedirectResponse(url="/?task=project", status_code=302)


@app.get("/tools/ai-analysis/project")
async def tools_ai_project(request: Request):
    return RedirectResponse(url="/?task=project", status_code=302)


@app.get("/tools/ai-analysis/resume")
async def tools_ai_resume(request: Request):
    return RedirectResponse(url="/?task=resume", status_code=302)


@app.get("/tools/ai-analysis/interview")
async def tools_ai_interview(request: Request):
    return RedirectResponse(url="/analyze?mode=interview", status_code=302)


@app.get("/tools/ai-analysis/call")
async def tools_ai_call(request: Request):
    return _html_page("interview_call.html")


@app.get("/interview/call")
async def interview_call_page(request: Request):
    return _html_page("interview_call.html")


@app.get("/api/meta")
async def meta(request: Request):
    from config import (
        AGENT_DEFAULT_MODE,
        KB_CHAT_ENABLED,
        STUDIO_ALLOW_PKG_MANAGER,
        STUDIO_CODE_RUN_ENABLED,
    )
    from services.cosight_bridge import is_cosight_available, is_deep_search_enabled_env
    from services.ai_kb_monitor import list_ai_kb_sources

    # 勿在 async 路由里同步 import/探测，否则会堵死 logout 等请求
    cosight_ok, cosight_reason = await asyncio.to_thread(is_cosight_available)
    return _j(
        {
            "name": AGENT_NAME,
            "version": AGENT_VERSION,
            "description": AGENT_DESCRIPTION,
            "features_excluded": [],
            "platform": "standalone",
            "not": "nuwax",
            "agent_modes": ["single", "cosight"],
            "default_mode": AGENT_DEFAULT_MODE or "single",
            # 创作空间「运行代码」能力（未开放，默认 False，前端据此隐藏入口）
            "studio_code_run_enabled": bool(STUDIO_CODE_RUN_ENABLED),
            "studio_allow_pkg_manager": bool(STUDIO_ALLOW_PKG_MANAGER),
            "cosight_available": bool(cosight_ok),
            "cosight_reason": cosight_reason,
            "deep_search_default": bool(is_deep_search_enabled_env()),
            "kb_chat_enabled": bool(KB_CHAT_ENABLED),
            "ai_kb_sources": len(list_ai_kb_sources()),
            "kb_search_mode": "hybrid_local",
            "kb_vector_optional": True,
            "mcp_stdio_allowed": False,
            "tools": [
                {
                    "name": t.name,
                    "description": t.description,
                    "category": t.category,
                }
                for t in registry.list_specs()
            ],
        }
    )


@app.get("/api/kb/monitor/sources")
async def kb_monitor_sources(request: Request):
    """列出当前 AI 专业知识监测信源（数量可扩展）。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services.ai_kb_monitor import list_ai_kb_sources

    sources = list_ai_kb_sources()
    return _j(
        {
            "ok": True,
            "sources": sources,
            "count": len(sources),
            "mode": "local_no_model_api",
        }
    )


@app.post("/api/kb/monitor/run")
async def kb_monitor_run(request: Request):
    """立即跑一轮 AI 知识监测入库（信源可扩展，不调用部署模型 API）。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    limit = 6
    if isinstance(body, dict):
        try:
            limit = int(body.get("limit_per_source") or 6)
        except (TypeError, ValueError):
            limit = 6
    from services.ai_kb_monitor import run_ai_kb_monitor

    report = await asyncio.to_thread(
        run_ai_kb_monitor, limit_per_source=max(1, min(limit, 20))
    )
    return _j({"ok": True, **report})


@app.get("/api/kb/schedule")
async def kb_schedule_status(request: Request):
    """查看知识监测定时计划（周一零点周更 / 每天 01:00 今日动态）。"""
    from services.kb_schedule import describe_schedule

    return _j({"ok": True, **describe_schedule()})


@app.post("/api/kb/schedule/run")
async def kb_schedule_run(request: Request):
    """手动触发：job=weekly | daily_news。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    job = ""
    if isinstance(body, dict):
        job = str(body.get("job") or body.get("task") or "").strip().lower()
    from services.kb_schedule import run_daily_news_refresh, run_weekly_kb_update

    if job in ("weekly", "week", "mon", "frontier"):
        report = await asyncio.to_thread(run_weekly_kb_update)
        return _j({"ok": bool(report.get("ok")), "job": "weekly", **report})
    if job in ("daily_news", "daily", "news", "ai_news"):
        report = await asyncio.to_thread(run_daily_news_refresh)
        return _j({"ok": bool(report.get("ok")), "job": "daily_news", **report})
    return _j(
        {
            "ok": False,
            "error": "job 须为 weekly 或 daily_news",
            "jobs": ["weekly", "daily_news"],
        },
        400,
    )


@app.get("/api/kb/open-csai/status")
async def kb_open_csai_status(request: Request):
    """open-csai-wiki 镜像状态。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services.open_csai_wiki_sync import status

    return _j({"ok": True, **status()})


@app.post("/api/kb/open-csai/sync")
async def kb_open_csai_sync(request: Request):
    """从 GitHub 同步 open-csai-wiki 的 AI 笔记到本地知识库。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    pull = True
    sections = None
    if isinstance(body, dict):
        if body.get("pull") is False:
            pull = False
        raw_sec = body.get("sections")
        if isinstance(raw_sec, str) and raw_sec.strip():
            sections = [s.strip() for s in raw_sec.split(",") if s.strip()]
        elif isinstance(raw_sec, list):
            sections = [str(s).strip() for s in raw_sec if str(s).strip()]
    from services.open_csai_wiki_sync import sync_open_csai_wiki

    result = await asyncio.to_thread(
        sync_open_csai_wiki, pull=pull, sections=sections, refresh_index=True
    )
    code = 200 if result.get("ok") else 500
    return _j(result, code)


@app.get("/api/kb/ai-wiki/status")
async def kb_ai_wiki_status(request: Request):
    """ai_wiki 工程补充镜像状态。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services.ai_wiki_sync import status

    return _j({"ok": True, **status()})


@app.post("/api/kb/ai-wiki/sync")
async def kb_ai_wiki_sync(request: Request):
    """同步 charliedream1/ai_wiki 精选目录到 06_ai_wiki。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    pull = True
    if isinstance(body, dict) and body.get("pull") is False:
        pull = False
    from services.ai_wiki_sync import sync_ai_wiki

    result = await asyncio.to_thread(sync_ai_wiki, pull=pull, refresh_index=True)
    return _j(result, 200 if result.get("ok") else 500)


@app.get("/api/kb/repo-wiki/list")
async def kb_repo_wiki_list(request: Request):
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services.repo_wiki_ingest import deepwiki_hint, list_repo_wikis

    data = list_repo_wikis()
    data["deepwiki"] = deepwiki_hint()
    return _j(data)


@app.post("/api/kb/repo-wiki/ingest")
async def kb_repo_wiki_ingest(request: Request):
    """导入 DeepWiki（或其它工具）导出的仓库 Wiki markdown。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    source_dir = (body.get("source_dir") or body.get("path") or "").strip()
    repo = (body.get("repo") or "").strip()
    if not source_dir or not repo:
        return _j(
            {
                "ok": False,
                "error": "需要 source_dir 与 repo，例如 "
                '{"source_dir":"D:/exports/wiki","repo":"huggingface/transformers"}',
            },
            400,
        )
    from services.repo_wiki_ingest import ingest_repo_wiki

    result = await asyncio.to_thread(
        ingest_repo_wiki,
        source_dir,
        repo=repo,
        clean=bool(body.get("clean", True)),
        url=(body.get("url") or "").strip(),
        refresh_index=True,
    )
    return _j(result, 200 if result.get("ok") else 500)


@app.get("/api/kb/curriculum/status")
async def kb_curriculum_status(request: Request):
    """专业学习库分层总览。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services.ai_wiki_sync import status as ai_wiki_status
    from services.open_csai_wiki_sync import status as ocw_status
    from services.repo_wiki_ingest import deepwiki_hint, list_repo_wikis

    return _j(
        {
            "ok": True,
            "architecture": {
                "主干教材": "open-csai-wiki → wiki/05_open_csai",
                "工程补充": "ai_wiki → wiki/06_ai_wiki",
                "代码Wiki": "deepwiki 按需 → wiki/07_repo_wikis",
                "编辑工具": "open-knowledge（不入库）",
                "学习路径": "wiki/curriculum/00_learning_path.md",
            },
            "open_csai": ocw_status(),
            "ai_wiki": ai_wiki_status(),
            "repo_wikis": list_repo_wikis(),
            "deepwiki": deepwiki_hint(),
            "open_knowledge": {
                "role": "editor_only",
                "url": "https://github.com/inkeep/open-knowledge",
                "hint": "打开 workspace/zsk/wiki 目录编辑，勿把该仓当教材同步",
            },
        }
    )


@app.get("/api/ai-wiki/overview")
async def ai_wiki_overview(request: Request):
    from services import ai_wiki_browse

    return _j(ai_wiki_browse.overview())


@app.get("/api/ai-wiki/tree")
async def ai_wiki_tree(request: Request):
    from services import ai_wiki_browse

    section = (
        request.query_params.get("section")
        or request.query_params.get("layer")
        or "base"
    ).strip()
    
    alias = {
        "main": "base",
        "curriculum": "home",
        "engineering": "base",
        "体系化笔记": "base",
    }
    section = alias.get(section, section)
    uid = _uid(request)
    return _j(
        await asyncio.to_thread(
            ai_wiki_browse.tree,
            section,
            user_id=int(uid) if uid else None,
        )
    )


@app.get("/api/ai-wiki/resolve")
async def ai_wiki_resolve(request: Request):
    """解析正文 / mermaid 相对链接到 wiki 路径。"""
    from services import ai_wiki_browse

    return _j(
        await asyncio.to_thread(
            ai_wiki_browse.resolve_href,
            current_path=(request.query_params.get("from") or request.query_params.get("path") or "").strip(),
            href=(request.query_params.get("href") or "").strip(),
        )
    )


@app.get("/api/ai-wiki/page")
async def ai_wiki_page_api(request: Request):
    from services import ai_wiki_browse
    from services import ai_wiki_engagement

    path = (request.query_params.get("path") or "").strip()
    if not path:
        return _j({"ok": False, "error": "缺少 path"}, 400)
    # 目录式链接自动落到 index.md / xxx.md
    page = await asyncio.to_thread(ai_wiki_browse.read_page, path)
    if not page.get("ok") and not path.lower().endswith(".md"):
        for cand in (path.rstrip("/") + ".md", path.rstrip("/") + "/index.md"):
            page = await asyncio.to_thread(ai_wiki_browse.read_page, cand)
            if page.get("ok"):
                path = cand
                break
    if page.get("ok"):
        cid = (request.query_params.get("client_id") or "").strip()
        try:
            page["engagement"] = ai_wiki_engagement.get_stats(
                path=str(page.get("path") or path),
                url=str(page.get("url") or ""),
                client_id=cid,
            )
        except Exception:
            page["engagement"] = {
                "ok": True,
                "clicks": 0,
                "favorites": 0,
                "favorited": False,
                "score": 0,
            }
    return _j(page)


@app.get("/api/ai-wiki/engagement")
async def ai_wiki_engagement_get(request: Request):
    from services import ai_wiki_engagement

    return _j(
        ai_wiki_engagement.get_stats(
            path=(request.query_params.get("path") or "").strip(),
            url=(request.query_params.get("url") or "").strip(),
            client_id=(request.query_params.get("client_id") or "").strip(),
        )
    )


@app.post("/api/ai-wiki/engagement/click")
async def ai_wiki_engagement_click(request: Request):
    from services import ai_wiki_engagement

    data = await _json_body(request)
    return _j(
        ai_wiki_engagement.record_click(
            path=str(data.get("path") or ""),
            url=str(data.get("url") or ""),
            title=str(data.get("title") or ""),
            client_id=str(data.get("client_id") or ""),
        )
    )


@app.post("/api/ai-wiki/engagement/favorite")
async def ai_wiki_engagement_favorite(request: Request):
    from services import ai_wiki_engagement

    data = await _json_body(request)
    on = data.get("on")
    if on is not None:
        on = bool(on)
    return _j(
        ai_wiki_engagement.toggle_favorite(
            path=str(data.get("path") or ""),
            url=str(data.get("url") or ""),
            title=str(data.get("title") or ""),
            client_id=str(data.get("client_id") or ""),
            on=on,
        )
    )


@app.get("/api/ai-wiki/search")
async def ai_wiki_search(request: Request):
    from services import ai_wiki_browse

    q = (request.query_params.get("q") or "").strip()
    section = (
        request.query_params.get("section")
        or request.query_params.get("layer")
        or ""
    ).strip()
    try:
        limit = int(request.query_params.get("limit") or "20")
    except ValueError:
        limit = 20
    return _j(
        await asyncio.to_thread(
            ai_wiki_browse.search, q, section_id=section, limit=limit
        )
    )


@app.get("/api/ai-wiki/entry")
async def ai_wiki_entry(request: Request):
    from services import ai_wiki_browse

    section = (
        request.query_params.get("section")
        or request.query_params.get("layer")
        or "base"
    ).strip()
    alias = {"main": "base", "curriculum": "home"}
    section = alias.get(section, section)
    uid = _uid(request)
    return _j(
        await asyncio.to_thread(
            ai_wiki_browse.default_entry,
            section,
            user_id=int(uid) if uid else None,
        )
    )


@app.get("/api/ai-wiki/daily-news")
async def ai_wiki_daily_news(request: Request):
    """首页：当天整理的 AI 发展动态。默认读本地缓存；?refresh=1 才短超时拉网。

    登录用户按社区兴趣 + 相近用户偏好重排；游客仅按日期/内容分。
    """
    from services import ai_wiki_browse

    try:
        limit = int(request.query_params.get("limit") or "30")
    except ValueError:
        limit = 30
    refresh = (request.query_params.get("refresh") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    uid = _uid(request)
    return _j(
        await asyncio.to_thread(
            ai_wiki_browse.daily_news,
            limit,
            refresh=refresh,
            user_id=int(uid) if uid else None,
        )
    )


@app.get("/api/ai-wiki/subscriptions/search")
async def ai_wiki_subscriptions_search(request: Request):
    """搜索可订阅源（推荐 RSS + 已收录公众号）。"""
    from services import wiki_subscriptions

    uid = _uid(request)
    q = (request.query_params.get("q") or "").strip()
    limit = None
    raw_lim = (request.query_params.get("limit") or "").strip()
    if raw_lim:
        try:
            limit = int(raw_lim)
        except ValueError:
            limit = None
    return _j(
        await asyncio.to_thread(
            wiki_subscriptions.search_sources,
            q,
            user_id=int(uid) if uid else None,
            limit=limit,
        )
    )


@app.get("/api/ai-wiki/subscriptions")
async def ai_wiki_subscriptions_list(request: Request):
    """我的订阅列表 + 可选首页时间线。?home=1 返回首页聚合。"""
    from services import wiki_subscriptions

    uid = _uid(request)
    if (request.query_params.get("home") or "").strip() in ("1", "true", "yes"):
        try:
            limit = int(request.query_params.get("limit") or "20")
        except ValueError:
            limit = 20
        return _j(
            await asyncio.to_thread(wiki_subscriptions.home_bundle, uid, feed_limit=limit)
        )
    if not uid:
        return _auth_required_json()
    return _j(await asyncio.to_thread(wiki_subscriptions.list_subscriptions, int(uid)))


@app.get("/api/ai-wiki/subscriptions/feed")
async def ai_wiki_subscriptions_feed(request: Request):
    from services import wiki_subscriptions

    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    try:
        limit = int(request.query_params.get("limit") or "40")
    except ValueError:
        limit = 40
    sid_raw = (request.query_params.get("subscription_id") or "").strip()
    sid = int(sid_raw) if sid_raw.isdigit() else None
    return _j(
        await asyncio.to_thread(
            wiki_subscriptions.list_feed, int(uid), limit=limit, subscription_id=sid
        )
    )


@app.post("/api/ai-wiki/subscriptions")
async def ai_wiki_subscriptions_add(request: Request):
    """订阅公众号或 RSS。body: {source_type: wechat|rss, name, feed_url?}"""
    from services import wiki_subscriptions

    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    data = await _json_body(request)
    result = await asyncio.to_thread(
        wiki_subscriptions.add_subscription,
        int(uid),
        source_type=str(data.get("source_type") or "wechat"),
        name=str(data.get("name") or data.get("account") or ""),
        feed_url=str(data.get("feed_url") or data.get("url") or ""),
    )
    status = 200 if result.get("ok") else 400
    return _j(result, status)


@app.delete("/api/ai-wiki/subscriptions/{sub_id}")
async def ai_wiki_subscriptions_delete(request: Request, sub_id: int):
    from services import wiki_subscriptions

    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    return _j(
        await asyncio.to_thread(
            wiki_subscriptions.delete_subscription, int(uid), int(sub_id)
        )
    )


@app.post("/api/ai-wiki/subscriptions/refresh")
async def ai_wiki_subscriptions_refresh(request: Request):
    """刷新全部或单个订阅。body: {subscription_id?, force?}"""
    from services import wiki_subscriptions

    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    data = await _json_body(request)
    force = bool(data.get("force"))
    sid = data.get("subscription_id")
    if sid is not None and str(sid).strip() != "":
        try:
            sid_i = int(sid)
        except (TypeError, ValueError):
            return _j({"ok": False, "error": "subscription_id 无效"}, 400)
        return _j(
            await asyncio.to_thread(
                wiki_subscriptions.refresh_subscription,
                int(uid),
                sid_i,
                force=force,
            )
        )
    return _j(
        await asyncio.to_thread(wiki_subscriptions.refresh_all, int(uid), force=force)
    )


@app.post("/api/ai-wiki/translate")
async def ai_wiki_translate(request: Request):
    """阅读页中英互译：target=zh|en。不改原文，结果可缓存。"""
    from services import ai_wiki_browse
    from services.ai_wiki_translate import translate_wiki_content

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    path = str(body.get("path") or "").strip()
    target = str(body.get("target") or "zh").strip().lower()
    title = str(body.get("title") or "").strip()
    markdown = str(body.get("markdown") or body.get("body") or "")
    if path and (not title or not markdown):
        page = await asyncio.to_thread(ai_wiki_browse.read_page, path)
        if not page.get("ok"):
            return _j({"ok": False, "error": page.get("error") or "页面不存在"}, 404)
        title = title or (page.get("title") or "")
        markdown = markdown or (page.get("markdown") or page.get("body") or "")
    if not title and not markdown:
        return _j({"ok": False, "error": "缺少 path 或 title/markdown"}, 400)
    result = await asyncio.to_thread(
        translate_wiki_content,
        title=title,
        markdown=markdown,
        target=target,
        path=path,
    )
    status = 200 if result.get("ok") else 502
    return _j(result, status)


@app.post("/api/ai-wiki/translate-texts")
async def ai_wiki_translate_texts(request: Request):
    """浏览器式：批量翻译 DOM 文本节点（保序）。"""
    from services.ai_wiki_translate import translate_text_batch

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    texts = body.get("texts")
    if not isinstance(texts, list):
        return _j({"ok": False, "error": "texts 须为字符串数组"}, 400)
    target = str(body.get("target") or "zh").strip().lower()
    source = str(body.get("source") or "auto").strip().lower()
    # 单次上限，避免过大请求
    if len(texts) > 800:
        return _j({"ok": False, "error": "单次最多 800 条文本"}, 400)
    cleaned = [str(x) if x is not None else "" for x in texts]
    result = await asyncio.to_thread(
        translate_text_batch, cleaned, target=target, source=source
    )
    status = 200 if result.get("ok") else 502
    return _j(result, status)


@app.get("/api/kb/lint")
async def kb_lint(request: Request):
    """知识库质检报告。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services.kb_lint import lint_wiki

    return _j(await asyncio.to_thread(lint_wiki))


@app.post("/api/kb/eval")
async def kb_eval(request: Request):
    """金标问答命中率评测。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    from services.kb_iterate import eval_gold_qa

    return _j(await asyncio.to_thread(eval_gold_qa))


@app.post("/api/kb/condense")
async def kb_condense(request: Request):
    """浓缩过薄页面或指定 path。"""
    if not _uid(request):
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    path = ""
    limit = 5
    force = False
    if isinstance(body, dict):
        path = str(body.get("path") or "").strip()
        try:
            limit = int(body.get("limit") or 5)
        except (TypeError, ValueError):
            limit = 5
        force = bool(body.get("force"))
    from services.kb_iterate import condense_thin_pages, condense_wiki_page

    if path:
        return _j(await asyncio.to_thread(condense_wiki_page, path, force=force))
    return _j(await asyncio.to_thread(condense_thin_pages, limit=limit, force=force))


@app.post("/api/kb/feedback")
async def kb_feedback(request: Request):
    """记录问答是否有用（驱动迭代）。"""
    uid = _uid(request)
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    from services.kb_iterate import record_feedback

    return _j(
        await asyncio.to_thread(
            record_feedback,
            question=str(body.get("question") or ""),
            useful=bool(body.get("useful")),
            source_path=str(body.get("source_path") or ""),
            note=str(body.get("note") or ""),
            user_id=int(uid) if uid else None,
        )
    )


@app.post("/api/upload")
async def upload(request: Request):
    from config import bind_request_user, user_upload_dir

    if (big := _upload_too_large(request)) is not None:
        return big
    if (__up := await _upload_one(request, 'file')) is None:
        return _j({"ok": False, "error": "缺少 file"}, 400)
    f = __up
    if not f or not f.filename:
        return _j({"ok": False, "error": "空文件名"}, 400)
    # 显式按 session 绑定，避免 ContextVar/线程导致落到公共 uploads
    uid = request.session.get("user_id")
    if not uid:
        return _auth_required_json()
    bind_request_user(int(uid))
    try:
        upload_policy.check_files(
            [{"name": f.filename, "size": len(f._data), "head": f.head()}],
            user_id=int(uid),
        )
    except upload_policy.Reject as rj:
        return _j(rj.as_dict(), rj.status)
    upload_root = user_upload_dir(int(uid))
    upload_root.mkdir(parents=True, exist_ok=True)

    name = secure_filename(f.filename) or f"upload_{uuid.uuid4().hex[:8]}"
    # 保留中文名
    raw_name = Path(f.filename).name
    if any("\u4e00" <= c <= "\u9fff" for c in raw_name):
        name = raw_name
    dest = upload_root / name
    if dest.exists():
        # 同名文件：先落到临时文件，内容相同则复用，避免界面出现「原名 + 哈希名」两个
        tmp = upload_root / f".__up_{uuid.uuid4().hex[:8]}{Path(name).suffix}"
        try:
            f.save(str(tmp))
            if (
                dest.is_file()
                and tmp.is_file()
                and dest.stat().st_size == tmp.stat().st_size
                and dest.read_bytes() == tmp.read_bytes()
            ):
                tmp.unlink(missing_ok=True)
                upload_policy.invalidate_quota(int(uid))
                try:
                    from services import activity_log

                    activity_log.record_from_request(
                        request,
                        "upload.file",
                        user_id=int(uid),
                        resource_type="file",
                        resource_id=dest.name,
                        meta={"size": dest.stat().st_size, "reused": True},
                    )
                except Exception:
                    pass
                return _j(
                    {
                        "ok": True,
                        "filename": dest.name,
                        "path": str(dest.resolve()),
                        "size": dest.stat().st_size,
                        "reused": True,
                    }
                )
            dest = upload_root / f"{Path(name).stem}_{uuid.uuid4().hex[:6]}{Path(name).suffix}"
            tmp.replace(dest)
        except Exception as e:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
            return _j({"ok": False, "error": f"保存失败: {e}"}, 500)
    else:
        try:
            f.save(str(dest))
        except Exception as e:
            return _j({"ok": False, "error": f"保存失败: {e}"}, 500)
    if not dest.is_file() or dest.stat().st_size <= 0:
        return _j({"ok": False, "error": "保存后文件为空，请检查磁盘权限与空间"}, 500)
    upload_policy.invalidate_quota(int(uid))
    try:
        from services import activity_log

        activity_log.record_from_request(
            request,
            "upload.file",
            user_id=int(uid),
            resource_type="file",
            resource_id=dest.name,
            meta={"size": dest.stat().st_size},
        )
    except Exception:
        pass
    return _j(
        {
            "ok": True,
            "filename": dest.name,
            "path": str(dest.resolve()),
            "size": dest.stat().st_size,
        }
    )


@app.get("/api/upload/policy")
async def upload_policy_view(request: Request):
    """把上传限制策略下发给前端做预检，避免前后端两套阈值不一致。"""
    return _j({"ok": True, "policy": upload_policy.policy()})


@app.post("/api/upload/batch")
async def upload_batch(request: Request):
    """多选上传：默认直接保存原始文件；传 zip=1 才打包 ZIP（兼容旧客户端）。"""
    from config import bind_request_user
    from tools import batch_zip

    uid = request.session.get("user_id")
    if not uid:
        return _auth_required_json()
    bind_request_user(int(uid))

    if (big := _upload_too_large(request)) is not None:
        return big
    files = await _upload_many(request, 'files', 'file')
    try:
        upload_policy.check_files(
            [
                {"name": f.filename, "size": len(getattr(f, "_data", b"")), "head": f.head()}
                for f in files
            ],
            user_id=int(uid),
        )
    except upload_policy.Reject as rj:
        return _j(rj.as_dict(), rj.status)
    form_map = await _form_map(request)
    zip_name = (form_map.get("zip_name") or "").strip()
    # no_zip=1（或 zip=0）时直接保存原始文件，不再打包
    no_zip = (form_map.get("no_zip") or "").strip() in ("1", "true", "yes")
    try:
        if no_zip:
            result = batch_zip.save_uploads_only(files)
        else:
            result = batch_zip.save_uploads_and_zip(files, zip_name=zip_name)
        if result.get("batched") and result.get("filename"):
            result["download_url"] = f"/api/download/{quote(result['filename'])}"
        upload_policy.invalidate_quota(int(uid))
        return _j(result)
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 400)


def _uid(request: Request) -> int | None:
    try:
        v = request.session.get("user_id")
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _mem_session_key(request: Request, client_sid: str) -> str:
    """服务端对话记忆按用户隔离，避免串号。"""
    uid = _uid(request)
    sid = (client_sid or "").strip() or uuid.uuid4().hex
    return f"u{uid or 0}:{sid}", sid


@app.get("/api/download/{filename:path}")
async def download(request: Request, filename: str):
    """仅下载当前登录用户目录下的文件（互不可见）。"""
    from config import WORKSPACE, bind_request_user, user_download_dir, user_upload_dir

    name = Path(filename).name
    uid = _uid(request)
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    bind_request_user(int(uid))
    candidates = [
        user_download_dir(uid) / name,
        user_upload_dir(uid) / name,
        WORKSPACE / "downloads" / name,
        WORKSPACE / "uploads" / name,
    ]
    path = next((p for p in candidates if p.is_file()), None)
    if path is None:
        return _j({"ok": False, "error": f"文件不存在: {name}"}, 404)
    mime = None
    suf = path.suffix.lower()
    if suf in (".md", ".markdown", ".txt", ""):
        mime = "text/plain; charset=utf-8"
        if not suf:
            name = name + ".md"
    elif suf == ".docx":
        mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return _safe_file_response(
        path, filename=name, media_type=mime, as_attachment=True
    )


@app.get("/api/chat/history")
async def chat_history_get(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.chat_history import load_history

    data = load_history(int(uid))
    return _j({"ok": True, **data})


@app.put("/api/chat/history")
async def chat_history_put(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.chat_history import save_history

    data = await _json_body(request)
    windows = data.get("windows") if isinstance(data, dict) else []
    active_id = str((data or {}).get("active_id") or "")
    saved = save_history(int(uid), windows if isinstance(windows, list) else [], active_id)
    return _j({"ok": True, "count": len(saved.get("windows") or [])})


@app.get("/api/studio")
async def studio_get(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services import token_quota
    from services.user_studio import llm_overrides, load_studio, public_studio

    data = load_studio(int(uid))
    pub = public_studio(data)
    q = token_quota.status(
        int(uid),
        email=str(request.session.get("user_email") or ""),
        username=str(request.session.get("user_name") or ""),
        has_byok=bool(llm_overrides(data)),
    )
    return _j({"ok": True, "token_quota": q, **pub})


@app.put("/api/studio")
async def studio_put(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.user_studio import public_studio, save_studio

    data = await _json_body(request)
    try:
        saved = save_studio(int(uid), data if isinstance(data, dict) else {})
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    return _j({"ok": True, **public_studio(saved)})


@app.post("/api/studio/skills/upload")
async def studio_skills_upload(request: Request):
    """上传 SKILL.md / .md 到当前用户智能体（不改项目内置）。"""
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.user_studio import add_skills_from_uploads, public_studio

    if (big := _upload_too_large(request)) is not None:
        return big
    form = await _upload_form(request)
    uploads = form.getlist("files") if hasattr(form, "getlist") else []
    if not uploads:
        one = form.get("file")
        if one is not None:
            uploads = [one]
    raws: list = []
    for up in uploads[: upload_policy.MAX_FILES]:
        filename = str(getattr(up, "filename", None) or "SKILL.md")
        try:
            raw = await up.read()
        except Exception:
            continue
        raws.append((filename, raw))
    try:
        upload_policy.check_files(
            [{"name": n, "size": len(r), "head": r[:512]} for n, r in raws],
            user_id=int(uid),
        )
    except upload_policy.Reject as rj:
        return _j(rj.as_dict(), rj.status)

    parsed_files = []
    for filename, raw in raws:
        low = filename.lower()
        if not (low.endswith(".md") or low.endswith(".txt")):
            continue
        if len(raw) > 200_000:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("utf-8", errors="ignore")
        parsed_files.append({"filename": str(filename), "text": text})
    if not parsed_files:
        return _j({"ok": False, "error": "请上传 .md / SKILL.md / .txt 文件"}, 400)
    result = add_skills_from_uploads(int(uid), parsed_files)
    pub = public_studio(result["studio"])
    return _j({"ok": True, "added": result["added"], **pub})


@app.post("/api/studio/mcp/test")
async def studio_mcp_test(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.user_mcp import list_server_tools
    from services.user_studio import load_studio

    data = await _json_body(request)
    sid = str((data or {}).get("id") or "").strip()
    studio = load_studio(int(uid))
    server = next((m for m in studio.get("mcp") or [] if m.get("id") == sid), None)
    if not server:
        return _j({"ok": False, "error": "未找到该 MCP，请先保存"}, 404)
    try:
        tools = list_server_tools(server)
        names = []
        for t in tools:
            if isinstance(t, dict):
                names.append(t.get("name") or "")
        return _j({"ok": True, "tools": [n for n in names if n]})
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 400)


@app.get("/api/studio/files")
async def studio_files(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from config import user_download_dir, user_upload_dir

    files = []
    for area, folder in (("uploads", user_upload_dir(int(uid))), ("downloads", user_download_dir(int(uid)))):
        if not folder.is_dir():
            continue
        for p in sorted(folder.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
            if not p.is_file():
                continue
            st = p.stat()
            files.append(
                {
                    "area": area,
                    "name": p.name,
                    "size": st.st_size,
                    "mtime": int(st.st_mtime),
                    "path": f"workspace/{area}/{p.name}",
                    "url": f"/api/download/{p.name}",
                }
            )
    return _j({"ok": True, "files": files[:200]})


@app.delete("/api/studio/files")
async def studio_file_delete(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from config import user_download_dir, user_upload_dir
    from services import destructive_confirm as DC

    area = (request.query_params.get("area") or "").strip()
    name = Path(request.query_params.get("name") or "").name
    if area not in ("uploads", "downloads") or not name:
        return _j({"ok": False, "error": "参数无效"}, 400)
    folder = user_upload_dir(int(uid)) if area == "uploads" else user_download_dir(int(uid))
    target = (folder / name).resolve()
    if folder.resolve() not in target.parents or not target.is_file():
        return _j({"ok": False, "error": "文件不存在"}, 404)
    # 须带 confirmed=1（前端弹窗后），或走 /api/studio/confirm
    if DC.confirm_enabled() and not DC.truthy_confirmed(
        request.query_params.get("confirmed")
    ):
        cid = DC.create_pending(
            user_id=int(uid),
            op="delete_upload",
            path=name,
            area=area,
            summary=f"删除 {area}/{name}",
        )
        return _j(
            {
                "ok": False,
                "need_confirm": True,
                "confirm_id": cid,
                "op": "delete_upload",
                "path": name,
                "message": f"删除「{name}」需确认",
            },
            409,
        )
    target.unlink()
    return _j({"ok": True})


@app.post("/api/studio/project/upload")
async def studio_project_upload(request: Request):
    """打开文件夹：保留相对路径写入 projects/<id>/，并返回项目信息。
    若带 project_id，则追加到已有创作空间。
    """
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from config import bind_request_user
    from services.user_project import add_files_to_project, save_folder_upload

    bind_request_user(int(uid))

    if (big := _upload_too_large(request)) is not None:
        return big
    try:
        form = await _upload_form(request)
    except Exception:
        return _j({"ok": False, "error": "表单无效"}, 400)

    files = form.getlist("files") or form.getlist("file")
    rels = form.getlist("relpaths") or form.getlist("relpath")
    folder_name = str(form.get("folder_name") or "").strip()
    project_id = str(form.get("project_id") or "").strip()
    items = []
    for i, v in enumerate(files):
        if not (hasattr(v, "filename") and getattr(v, "filename", None)):
            continue
        data = await v.read()
        # 逐个按策略校验：单文件上限 / 文件名 / 危险扩展名 / 内容嗅探。
        # 刻意**不**套整体个数限制——「打开文件夹」是一次性导入整个项目，
        # 几十上百个源码文件很常见，按 MAX_FILES=10 卡会直接废掉这个功能。
        try:
            upload_policy.check_files(
                [{"name": v.filename, "size": len(data), "head": data[:512]}]
            )
        except upload_policy.Reject as rj:
            return _j(rj.as_dict(), rj.status)
        rel = ""
        if i < len(rels):
            rel = str(rels[i] or "")
        if not rel:
            rel = Path(v.filename).name
        items.append((rel, data))
    try:
        if project_id:
            meta = add_files_to_project(int(uid), project_id, items, folder_name=folder_name)
        else:
            meta = save_folder_upload(int(uid), items, folder_name=folder_name)
        return _j({"ok": True, "project": meta})
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 400)


@app.get("/api/studio/projects")
async def studio_projects_list(request: Request):
    """列出当前用户的历史创作空间文件夹。"""
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.user_project import list_projects

    items = list_projects(int(uid), limit=50)
    return _j({"ok": True, "projects": items})


@app.get("/api/studio/project/files")
async def studio_project_files(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.user_project import list_project_files, load_meta

    pid = (request.query_params.get("project_id") or "").strip()
    meta = load_meta(int(uid), pid)
    if not meta:
        return _j({"ok": False, "error": "项目不存在"}, 404)
    return _j({"ok": True, "project": meta, "files": list_project_files(int(uid), pid)})


@app.post("/api/studio/project/file")
async def studio_project_file_save(request: Request):
    """把编辑后的文本保存回当前工作文件夹。"""
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.user_project import write_project_file

    data = await _json_body(request)
    pid = str((data or {}).get("project_id") or "").strip()
    rel = str((data or {}).get("path") or "").strip()
    content = (data or {}).get("content")
    if content is None:
        content = ""
    try:
        ok = write_project_file(int(uid), pid, rel, str(content))
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 400)
    if not ok:
        return _j({"ok": False, "error": "保存失败或路径无效"}, 400)
    return _j({"ok": True})


@app.post("/api/studio/project/run")
async def studio_project_run(request: Request):
    """在当前工作文件夹目录下运行命令或脚本，返回 stdout/stderr。

    ⚠️ 该能力尚未对外发布（产品开发中），默认关闭。
    关闭时直接返回 403，不解析参数、不触碰子进程。
    开启方式：.env 中设置 STUDIO_CODE_RUN_ENABLED=1
    """
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from config import STUDIO_CODE_RUN_ENABLED

    if not STUDIO_CODE_RUN_ENABLED:
        return _j(
            {
                "ok": False,
                "code": "FEATURE_DISABLED",
                "error": "「创作空间运行代码」功能尚未开放，敬请期待",
            },
            403,
        )
    from config import bind_request_project, bind_request_user
    from tools.workspace_files import run_workspace_command

    data = await _json_body(request)
    pid = str((data or {}).get("project_id") or "").strip()
    command = str((data or {}).get("command") or "").strip()
    file_rel = str((data or {}).get("file") or (data or {}).get("path") or "").strip()
    args = (data or {}).get("args")
    timeout = (data or {}).get("timeout", 30)
    if not pid:
        return _j({"ok": False, "error": "缺少 project_id"}, 400)
    if not command and not file_rel:
        return _j({"ok": False, "error": "请提供 file 或 command"}, 400)
    bind_request_user(int(uid))
    bind_request_project(pid)
    try:
        result = run_workspace_command(
            command=command,
            file=file_rel,
            args=args,
            timeout=timeout,
        )
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 400)
    # HTTP 层永远 ok=True（工具已执行）；用 passed 表示进程退出码是否为 0
    payload = dict(result or {})
    passed = bool(payload.pop("ok", False))
    if payload.get("error") and "exit_code" not in payload and not payload.get("timed_out"):
        return _j({"ok": False, "error": payload.get("error"), **payload}, 400)
    payload["ok"] = True
    payload["passed"] = passed
    return _j(payload)


@app.get("/api/studio/project/file")
async def studio_project_file_get(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.user_project import load_meta, _safe_rel
    from pathlib import Path as _P

    pid = (request.query_params.get("project_id") or "").strip()
    rel = (request.query_params.get("path") or "").strip()
    meta = load_meta(int(uid), pid)
    if not meta:
        return _j({"ok": False, "error": "项目不存在"}, 404)
    rp = _safe_rel(rel)
    if rp is None:
        return _j({"ok": False, "error": "路径无效"}, 400)
    root = _P(meta["path"]).resolve()
    target = (root / rp).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return _j({"ok": False, "error": "越权路径"}, 403)
    if not target.is_file():
        return _j({"ok": False, "error": "文件不存在"}, 404)
    return FileResponse(target, filename=target.name)


@app.delete("/api/studio/project/file")
async def studio_project_file_delete(request: Request):
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services import destructive_confirm as DC
    from services.user_project import delete_project_file

    pid = (request.query_params.get("project_id") or "").strip()
    rel = (request.query_params.get("path") or "").strip()
    if DC.confirm_enabled() and not DC.truthy_confirmed(
        request.query_params.get("confirmed")
    ):
        cid = DC.create_pending(
            user_id=int(uid),
            op="delete",
            path=rel,
            project_id=pid,
            summary=f"删除 {rel}",
        )
        return _j(
            {
                "ok": False,
                "need_confirm": True,
                "confirm_id": cid,
                "op": "delete",
                "path": rel,
                "project_id": pid,
                "message": f"删除「{rel}」需确认",
            },
            409,
        )
    if not delete_project_file(int(uid), pid, rel):
        return _j({"ok": False, "error": "删除失败或文件不存在"}, 404)
    return _j({"ok": True})


@app.post("/api/studio/confirm")
async def studio_confirm_destructive(request: Request):
    """用户确认或拒绝 pending 的删除/覆盖写。"""
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services import destructive_confirm as DC
    from services import activity_log as AL

    data = await _json_body(request)
    cid = str((data or {}).get("confirm_id") or "").strip()
    accept = (data or {}).get("accept")
    if accept is None:
        accept = (data or {}).get("confirmed")
    if not cid:
        return _j({"ok": False, "error": "缺少 confirm_id"}, 400)
    if not DC.truthy_confirmed(accept) and accept is not True:
        # 显式拒绝
        rejected = DC.reject_pending(cid, int(uid))
        try:
            AL.record(
                user_id=int(uid),
                event_type="agent.destructive.reject",
                status="ok",
                resource_type="confirm",
                resource_id=cid[:64],
            )
        except Exception:
            pass
        return _j({"ok": True, "accepted": False, "rejected": bool(rejected)})
    result = DC.execute_pending(cid, int(uid))
    try:
        AL.record(
            user_id=int(uid),
            event_type="agent.destructive.confirm",
            status="ok" if result.get("ok") else "fail",
            resource_type="confirm",
            resource_id=cid[:64],
            meta={"op": result.get("op"), "path": result.get("path")},
        )
    except Exception:
        pass
    if not result.get("ok"):
        return _j(result, 400)
    return _j({**result, "accepted": True})


@app.post("/api/studio/project/trash/restore")
async def studio_project_trash_restore(request: Request):
    """从创作空间回收站恢复文件。"""
    uid = _uid(request)
    if not uid:
        return _auth_required_json()
    from services.user_project import restore_project_file

    data = await _json_body(request)
    pid = str((data or {}).get("project_id") or "").strip()
    name = str((data or {}).get("trash_name") or (data or {}).get("name") or "").strip()
    result = restore_project_file(int(uid), pid, name)
    if not result.get("ok"):
        return _j(result, 400)
    return _j(result)


@app.post("/api/chat")
async def chat(request: Request):
    from config import AGENT_DEFAULT_MODE
    from core.agent_router import normalize_agent_mode, route_chat

    data = await _json_body(request)
    message = (data.get("message") or data.get("content") or "").strip()
    if not message:
        return _j({"ok": False, "error": "message 不能为空"}, 400)
    mem_key, session_id = _mem_session_key(request, data.get("session_id") or "")
    mode = (data.get("mode") or AGENT_DEFAULT_MODE or "single").strip()
    history = data.get("history")
    if history is None:
        history = list(_SESSIONS.get(mem_key) or [])
    uid = request.session.get("user_id")
    deep_raw = data.get("deep_search", data.get("enable_deep_search", None))
    if deep_raw is None:
        enable_deep_search = None
    elif isinstance(deep_raw, bool):
        enable_deep_search = deep_raw
    else:
        enable_deep_search = str(deep_raw).strip().lower() in ("1", "true", "yes", "on")
    try:
        from services import activity_log

        try:
            from services.agent_task_taxonomy import classify_agent_task

            _task_id, _ = classify_agent_task(message, mode=str(mode or ""))
        except Exception:
            _task_id = ""
        activity_log.record_from_request(
            request,
            "chat.send",
            user_id=int(uid) if uid is not None else None,
            resource_type="session",
            resource_id=str(session_id or "")[:32],
            meta={
                "mode": mode,
                "chars": len(message),
                "task": _task_id,
                "preview": (message or "")[:160],
            },
        )
    except Exception:
        pass
    try:
        from services import token_quota
        from services.user_studio import llm_overrides, load_studio

        studio = load_studio(int(uid) if uid is not None else None)
        ov = llm_overrides(studio) or {}
        denied = token_quota.check_or_error(
            int(uid) if uid is not None else None,
            email=str(request.session.get("user_email") or ""),
            username=str(request.session.get("user_name") or ""),
            has_byok=bool(ov.get("api_key")),
        )
        if denied:
            return _j(denied, 402)
    except Exception:
        ov = {}
    try:
        result = route_chat(
            _agent(),
            message,
            history,
            mode=mode or None,
            user_id=int(uid) if uid is not None else None,
            enable_deep_search=enable_deep_search,
        )
        _SESSIONS[mem_key] = result.get("history") or []
        return _j(
            {
                "ok": True,
                "session_id": session_id,
                "reply": result.get("reply"),
                "tool_trace": result.get("tool_trace") or [],
                "agent": result.get("agent"),
                "history": result.get("history"),
                "mode": result.get("mode") or normalize_agent_mode(mode),
                "sources": result.get("sources") or [],
            }
        )
    except Exception as e:
        return _j(
                {
                    "ok": False,
                    "error": str(e),
                    "trace": traceback.format_exc() if DEBUG else None,
                }
            , 500)


@app.post("/api/chat/stream")
async def chat_stream(request: Request):
    """SSE 流式对话：event 行 + data: JSON"""
    from config import AGENT_DEFAULT_MODE
    from core.agent_router import normalize_agent_mode, route_chat_stream

    data = await _json_body(request)
    message = (data.get("message") or data.get("content") or "").strip()
    if not message:
        return _j({"ok": False, "error": "message 不能为空"}, 400)
    mem_key, session_id = _mem_session_key(request, data.get("session_id") or "")
    mode = (data.get("mode") or AGENT_DEFAULT_MODE or "single").strip()
    project_id = str(data.get("project_id") or "").strip()
    if project_id:
        mode = "cosight"
    resolved = normalize_agent_mode(mode)
    history = data.get("history")
    if history is None:
        history = list(_SESSIONS.get(mem_key) or [])
    history_digest = str(data.get("history_digest") or "").strip()
    history_total_raw = data.get("history_total")
    try:
        history_total = (
            int(history_total_raw) if history_total_raw is not None else None
        )
    except (TypeError, ValueError):
        history_total = None
    hist_trunc_raw = data.get("history_truncated")
    if hist_trunc_raw is None:
        history_truncated = None
    elif isinstance(hist_trunc_raw, bool):
        history_truncated = hist_trunc_raw
    else:
        history_truncated = str(hist_trunc_raw).strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
    uid = request.session.get("user_id")
    deep_raw = data.get("deep_search", data.get("enable_deep_search", None))
    if deep_raw is None:
        enable_deep_search = None
    elif isinstance(deep_raw, bool):
        enable_deep_search = deep_raw
    else:
        enable_deep_search = str(deep_raw).strip().lower() in ("1", "true", "yes", "on")

    from services.user_studio import extra_system_text, llm_overrides, load_studio
    from services.user_project import load_meta, project_system_hint
    from config import bind_request_project, bind_request_user
    from services import token_quota

    try:
        from services import activity_log

        try:
            from services.agent_task_taxonomy import classify_agent_task

            _task_id, _ = classify_agent_task(message, mode=str(mode or ""))
        except Exception:
            _task_id = ""
        activity_log.record_from_request(
            request,
            "chat.send",
            user_id=int(uid) if uid is not None else None,
            resource_type="session",
            resource_id=str(session_id or "")[:32],
            meta={
                "mode": mode,
                "chars": len(message),
                "stream": True,
                "task": _task_id,
                "preview": (message or "")[:160],
                "history_truncated": bool(history_truncated),
            },
        )
    except Exception:
        pass

    studio = load_studio(int(uid) if uid is not None else None)
    ov = llm_overrides(studio) or {}
    denied = token_quota.check_or_error(
        int(uid) if uid is not None else None,
        email=str(request.session.get("user_email") or ""),
        username=str(request.session.get("user_name") or ""),
        has_byok=bool(ov.get("api_key")),
    )
    if denied:
        return _j(denied, 402)
    extra = extra_system_text(studio)
    if uid is not None and project_id:
        bind_request_project(project_id)
        meta = load_meta(int(uid), project_id)
        if meta:
            hint = project_system_hint(meta)
            extra = (extra + "\n\n" + hint).strip() if extra else hint
    else:
        bind_request_project(None)

    def generate():
        from services import usage_meter as _usage_meter

        turn_usage_sent = False
        try:
            if uid is not None:
                bind_request_user(int(uid))
            if project_id:
                bind_request_project(project_id)
            # 必须在 bind_request_user 之后：本轮累计要挂到用户，供 Cosight 多线程回写
            _usage_meter.begin_turn_usage(
                user_id=int(uid) if uid is not None else None
            )
            yield f"data: {json.dumps({'type': 'meta', 'session_id': session_id, 'ok': True, 'mode': resolved}, ensure_ascii=False)}\n\n"
            agent = YunZhanAgent(
                registry,
                api_key=ov.get("api_key") or None,
                base_url=ov.get("base_url") or None,
                model=ov.get("model") or None,
                extra_system=extra,
            )
            for ev in route_chat_stream(
                agent,
                message,
                history,
                mode=mode or None,
                user_id=int(uid) if uid is not None else None,
                enable_deep_search=enable_deep_search,
                project_id=project_id or None,
                history_digest=history_digest,
                history_truncated=history_truncated,
                history_total=history_total,
            ):
                if ev.get("type") == "final":
                    _SESSIONS[mem_key] = ev.get("history") or []
                    # 先把 final 推给前端，用量在 finally 再发 usage 事件（等 Cosight 子线程落盘）
                yield f"data: {json.dumps(ev, ensure_ascii=False, default=str)}\n\n"
        except Exception as e:
            payload = {"type": "error", "error": str(e), "mode": resolved}
            if DEBUG:
                payload["trace"] = traceback.format_exc()
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        finally:
            if not turn_usage_sent:
                # 稍等子线程把最后一次 LLM usage 写入
                try:
                    import time as _time

                    _time.sleep(0.15)
                except Exception:
                    pass
                usage = _usage_meter.end_turn_usage()
                turn_usage_sent = True
                if usage and int(usage.get("total_tokens") or 0) > 0:
                    usage_payload = {"type": "usage", "usage": usage}
                    try:
                        usage_payload["token_quota"] = token_quota.status(
                            int(uid) if uid is not None else None,
                            email=str(request.session.get("user_email") or ""),
                            username=str(request.session.get("user_name") or ""),
                            has_byok=bool(ov.get("api_key")),
                        )
                    except Exception:
                        pass
                    yield f"data: {json.dumps(usage_payload, ensure_ascii=False)}\n\n"
        yield "data: {\"type\":\"done\"}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream", headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        })


@app.post("/api/tools/{tool_name}")
async def call_tool(request: Request, tool_name: str):
    """直接调用工具（调试/集成用）"""
    data = await _json_body(request)
    raw = registry.call(tool_name, data)
    try:
        payload = json.loads(raw)
    except Exception:
        payload = {"ok": False, "error": raw}
    status = 200 if payload.get("ok", True) and "error" not in payload else 400
    if isinstance(payload, dict) and payload.get("ok") is False:
        status = 400
    return _j(payload), status


@app.post("/api/session/reset")
async def reset_session(request: Request):
    data = await _json_body(request)
    sid = (data.get("session_id") or "").strip()
    if sid:
        mem_key, _ = _mem_session_key(request, sid)
        _SESSIONS.pop(mem_key, None)
        # 兼容旧版未按用户隔离的 key
        _SESSIONS.pop(sid, None)
    return _j({"ok": True, "success": True})


# ---------- 图片数据集制作 ----------
@app.get("/api/dataset/config")
async def dataset_config(request: Request):
    return _j(dataset_service.get_config())


@app.get("/api/dataset/active-task")
async def dataset_active(request: Request):
    return _j(dataset_service.get_active_task() or {"ok": True, "active": False})


@app.get("/api/dataset/task/{task_id}")
async def dataset_task(request: Request, task_id: str):
    snap = dataset_service.get_progress(task_id)
    if not snap:
        return _j({"ok": False, "error": "任务不存在或已过期"}, 404)
    return _j(snap)


@app.post("/api/dataset/scrape-clean")
async def dataset_scrape_clean(request: Request):
    try:
        query = ((await _form_map(request)).get("query") or (await _json_body(request)).get("query") or "").strip()
        if not query:
            return _j({"ok": False, "error": "请输入爬取关键词"}, 400)
        data = (await _form_map(request)) if (await _form_map(request)) else (await _json_body(request))
        count = int(float(data.get("count") or 50))
        min_w = int(float(data.get("min_width") or 256))
        min_h = int(float(data.get("min_height") or 256))
        mm_model = (data.get("mm_model") or "qwen3.6-flash").strip()
        name = (data.get("name") or "").strip()
        task_id = dataset_service.start_scrape_clean(
            query=query,
            count=count,
            min_width=min_w,
            min_height=min_h,
            mm_model=mm_model,
            name=name,
        )
        return _j({"ok": True, "success": True, "task_id": task_id}, 202)
    except RuntimeError as e:
        return _j({"ok": False, "error": str(e)}, 409)
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 500)
@app.get("/api/dataset/scrape-clean/result/{task_id}")
async def dataset_scrape_clean_result(request: Request, task_id: str):
    prog = dataset_service.get_progress(task_id)
    if prog and prog.get("status") == "running":
        return _j({"ok": False, "status": "running", "message": "任务处理中"}, 409)
    if prog and prog.get("status") == "error":
        return _j({"ok": False, "error": prog.get("error") or "任务失败"}, 400)
    meta = dataset_service.peek_result(task_id)
    if not meta:
        return _j({"ok": False, "error": "任务不存在或已过期"}, 404)
    if meta.get("delivery") == "link":
        token = meta.get("download_token") or ""
        file_url = (
            f"{str(request.base_url).rstrip('/')}/api/dataset/scrape-clean/file/{task_id}"
            f"?t={quote(token, safe='')}"
        )
        return _j(
            {
                "ok": True,
                "success": True,
                "mode": "link",
                "download_url": file_url,
                "filename": meta.get("download_name") or "dataset.zip",
                "size_bytes": int(meta.get("size_bytes") or 0),
                "expires_at": meta.get("expires_at"),
            }
        )

    popped = dataset_service.pop_inline_result(task_id)
    if not popped:
        return _j({"ok": False, "error": "结果已失效"}, 404)
    if popped.get("delivery") == "file" and popped.get("zip_path"):
        path = Path(popped["zip_path"])
        return FileResponse(
            path,
            filename=popped.get("download_name") or path.name,
            media_type="application/zip",
        )
    payload = popped.get("zip_bytes") or b""
    _dl_name = popped.get("download_name") or "dataset.zip"
    return StreamingResponse(
        io.BytesIO(payload),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{_dl_name}"'},
    )


@app.get("/api/dataset/scrape-clean/file/{task_id}")
async def dataset_scrape_clean_file(request: Request, task_id: str):
    token = request.query_params.get("t") or ""
    opened = dataset_service.open_link_file(task_id, token)
    if not opened:
        return _j({"ok": False, "error": "链接无效或已过期"}, 404)
    path, name = opened
    return FileResponse(path, filename=name, media_type="application/zip")


# ==================== 数据标注 / 个人能力分析（本地 workspace） ====================

_IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}


@app.post("/api/annotate/prepare")
async def annotate_prepare(request: Request):
    """上传 ZIP → 解压到 workspace/annotate/<stem>/images，不写业务库。"""
    import zipfile

    if (__up := await _upload_one(request, 'file')) is None:
        return _j({"ok": False, "error": "缺少 file"}, 400)
    f = __up
    if not f or not f.filename:
        return _j({"ok": False, "error": "空文件名"}, 400)
    raw_name = Path(f.filename).name
    if not raw_name.lower().endswith(".zip"):
        return _j({"ok": False, "error": "请上传 .zip"}, 400)
    zip_dest = UPLOAD_DIR / raw_name
    if zip_dest.exists():
        zip_dest = UPLOAD_DIR / f"{Path(raw_name).stem}_{uuid.uuid4().hex[:6]}.zip"
    f.save(str(zip_dest))

    stem = Path(raw_name).stem or "dataset"
    out_root = WORKSPACE / "annotate" / stem
    images_dir = out_root / "images"
    save_dir = out_root / "labels"
    if out_root.exists():
        out_root = WORKSPACE / "annotate" / f"{stem}_{uuid.uuid4().hex[:6]}"
        images_dir = out_root / "images"
        save_dir = out_root / "labels"
    images_dir.mkdir(parents=True, exist_ok=True)
    save_dir.mkdir(parents=True, exist_ok=True)

    try:
        from services.codec_fix import open_zip

        with open_zip(zip_dest, "r") as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                name = Path(info.filename.replace("\\", "/")).name
                if name.startswith(".") or "__MACOSX" in info.filename:
                    continue
                if Path(name).suffix.lower() not in _IMG_EXTS:
                    continue
                target = images_dir / name
                if target.exists():
                    target = images_dir / f"{target.stem}_{uuid.uuid4().hex[:4]}{target.suffix}"
                with zf.open(info) as src, open(target, "wb") as dst:
                    dst.write(src.read())
    except zipfile.BadZipFile:
        return _j({"ok": False, "error": "无效的 ZIP 文件"}, 400)
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 500)
    count = sum(1 for p in images_dir.iterdir() if p.is_file())
    if count == 0:
        return _j({"ok": False, "error": "ZIP 内未找到图片"}, 400)
    return _j(
        {
            "ok": True,
            "images_dir": str(images_dir.resolve()),
            "save_dir": str(save_dir.resolve()),
            "zip_path": str(zip_dest.resolve()),
            "image_count": count,
        }
    )


@app.post("/api/annotate/labelimg")
async def annotate_labelimg(request: Request):
    """启动本机 LabelImg（agent 侧预检依赖后拉起 GUI）。"""
    data = await _json_body(request)
    images_dir = (data.get("images_dir") or "").strip()
    save_dir = (data.get("save_dir") or "").strip() or None
    if not images_dir:
        return _j({"ok": False, "error": "请填写图片目录路径"}, 400)
    try:
        from services.labelimg_launch import launch_labelimg

        pid, cmd = launch_labelimg(images_dir=images_dir, save_dir=save_dir)
        return _j(
            {
                "ok": True,
                "pid": pid,
                "cmd": cmd,
                "message": "已启动 LabelImg 桌面窗口，请查看任务栏（浏览器不会跳转页面）。",
            }
        )
    except RuntimeError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
@app.post("/api/annotate/split")
async def annotate_split(request: Request):
    data = await _json_body(request)
    try:
        from tools.dataset_split import split_dataset

        result = split_dataset(
            file_path=(data.get("file_path") or "").strip(),
            requirement="",
            train=float(data.get("train") if data.get("train") is not None else 0.8),
            val=float(data.get("val") if data.get("val") is not None else 0.1),
            test=float(data.get("test") if data.get("test") is not None else 0.1),
            seed=int(data.get("seed") or 42),
            name=(data.get("name") or "").strip(),
        )
        fname = result.get("filename") or ""
        if fname:
            result["download_url"] = f"/api/download/{quote(fname)}"
        result["ok"] = True
        return _j(result)
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 400)
@app.get("/api/profile/radar")
async def profile_radar_get(request: Request):
    from services import profile_radar

    uid = request.session.get("user_id")
    return _j(
        {
            "ok": True,
            "radar": profile_radar.aggregate_radar(user_id=int(uid) if uid else None),
        }
    )


@app.post("/api/profile/analyze")
async def profile_analyze(request: Request):
    """项目/简历分析 + 六维雷达；落盘 workspace，并与原系统库历史合并计入雷达。"""
    from services import profile_radar
    from tools.research import analyze_project_or_resume

    analysis_type = ((await _form_map(request)).get("analysis_type") or "project").strip().lower()
    content = ((await _form_map(request)).get("content") or "").strip()
    file_path = ""

    __up = await _upload_one(request, "file")
    if __up and __up.filename:
        f = __up
        raw_name = Path(f.filename).name
        dest = UPLOAD_DIR / raw_name
        if dest.exists():
            dest = UPLOAD_DIR / f"{Path(raw_name).stem}_{uuid.uuid4().hex[:6]}{Path(raw_name).suffix}"
        f.save(str(dest))
        file_path = str(dest.resolve())

    if not content and not file_path:
        return _j({"ok": False, "error": "请上传文件或填写项目说明"}, 400)
    try:
        result = analyze_project_or_resume(
            content=content,
            file_path=file_path,
            analysis_type=analysis_type,
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    report = result.get("report") or ""
    fname = result.get("filename") or result.get("resume_docx") or ""
    scores = result.get("scores")
    entry = result.get("radar_entry")
    uid = request.session.get("user_id")
    radar = profile_radar.aggregate_radar(user_id=int(uid) if uid else None)
    return _j(
        {
            "ok": True,
            "message": result.get("message")
            or ("分析完成" + ("，已更新雷达" if scores else "")),
            "analysis_type": analysis_type,
            "report": report,
            "filename": fname,
            "download_url": f"/api/download/{quote(fname)}" if fname else "",
            "scores": scores,
            "entry": entry,
            "radar": radar,
        }
    )


@app.get("/api/community/posts")
async def community_list(request: Request):
    from services import local_community

    try:
        local_community.init_db()
        page = int(request.query_params.get("page") or 1)
        page_size = int(request.query_params.get("page_size") or request.query_params.get("limit") or 20)
        uid = request.session.get("user_id")
        author_raw = (request.query_params.get("author_id") or "").strip()
        author_id = None
        if author_raw:
            try:
                author_id = int(author_raw)
            except ValueError:
                return _j({"ok": False, "error": "author_id 无效"}, 400)
        posts, total = local_community.list_posts(
            category=(request.query_params.get("category") or "").strip() or None,
            post_type=(request.query_params.get("post_type") or "").strip() or None,
            keyword=(request.query_params.get("keyword") or "").strip() or None,
            author_id=author_id,
            page=page,
            page_size=page_size,
            viewer_id=int(uid) if uid else None,
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    return _j(
        {
            "ok": True,
            "success": True,
            "posts": posts,
            "items": posts,
            "total": total,
            "page": page,
            "page_size": page_size,
        }
    )


@app.get("/api/community/feed")
async def community_feed(request: Request):
    from services import local_community

    try:
        local_community.init_db()
        tab = (request.query_params.get("tab") or "recommend").strip()
        page = int(request.query_params.get("page") or 1)
        page_size = int(
            request.query_params.get("page_size")
            or request.query_params.get("limit")
            or 20
        )
        uid = request.session.get("user_id")
        data = local_community.feed(
            tab=tab,
            user_id=int(uid) if uid else None,
            category=(request.query_params.get("category") or "").strip() or None,
            post_type=(request.query_params.get("post_type") or "").strip() or None,
            page=page,
            page_size=page_size,
        )
        suggest = []
        if data.get("empty_reason") in ("no_follows", "login_required"):
            suggest = local_community.suggest_authors(limit=6)
        data["suggest_authors"] = suggest
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **data, "items": data.get("posts") or []})


@app.get("/api/community/categories")
async def community_categories(request: Request):
    from services import local_community

    return _j({"ok": True, "success": True, "categories": local_community.CATEGORIES})


@app.get("/api/community/posts/{post_id}")
async def community_detail(request: Request, post_id: int):
    from services import local_community

    try:
        local_community.init_db()
        uid = request.session.get("user_id")
        post = local_community.get_post(
            post_id,
            viewer_id=int(uid) if uid else None,
            record_view=False,
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    if not post:
        return _j({"ok": False, "error": "帖子不存在"}, 404)
    return _j({"ok": True, "success": True, "post": post})


@app.post("/api/community/posts/{post_id}/view")
async def community_view(request: Request, post_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": True, "success": True, "skipped": "anonymous"})
    try:
        local_community.init_db()
        result = local_community.record_post_view(post_id, int(uid))
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 404)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.post("/api/community/posts/{post_id}/like")
async def community_like(request: Request, post_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录后再点赞"}, 401)
    try:
        local_community.init_db()
        result = local_community.like_post(int(uid), post_id)
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.delete("/api/community/posts/{post_id}/like")
async def community_unlike(request: Request, post_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录"}, 401)
    try:
        local_community.init_db()
        result = local_community.unlike_post(int(uid), post_id)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.post("/api/community/follow/{user_id}")
async def community_follow(request: Request, user_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录后再关注"}, 401)
    try:
        local_community.init_db()
        result = local_community.follow_user(int(uid), int(user_id))
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.delete("/api/community/follow/{user_id}")
async def community_unfollow(request: Request, user_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录"}, 401)
    try:
        local_community.init_db()
        result = local_community.unfollow_user(int(uid), int(user_id))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.get("/api/community/follows/me")
async def community_follows_me(request: Request):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录"}, 401)
    try:
        local_community.init_db()
        items = local_community.list_my_follows(int(uid))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, "follows": items})


@app.get("/api/community/followers/me")
async def community_followers_me(request: Request):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录"}, 401)
    try:
        local_community.init_db()
        items = local_community.list_my_followers(int(uid))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, "followers": items})


@app.post("/api/community/extract-readme")
async def community_extract_readme(request: Request):
    from services import community_readme

    f = await _upload_one(request, 'attachment', 'file')
    if not f or not f.filename:
        return _j({"ok": False, "success": False, "error": "请上传压缩包或说明文档"}, 400)
    name = Path(f.filename).name.lower()
    try:
        data = f.read()
        if name.endswith(".zip"):
            text, path = community_readme.find_readme_in_zip_bytes(data)
        else:
            text = None
            path = name
            for enc in ("utf-8-sig", "utf-8", "gbk"):
                try:
                    text = data.decode(enc)
                    break
                except UnicodeDecodeError:
                    continue
            if text is None:
                text = data.decode("utf-8", errors="replace")
        if not (text or "").strip():
            return _j(
                {"ok": False, "success": False, "error": "未在压缩包中找到 README"}
            ), 400
        return _j(
            {
                "ok": True,
                "success": True,
                "content": text.strip(),
                "readme_path": path,
                "content_format": "markdown",
            }
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
@app.post("/api/community/moderation-check")
async def community_moderation_check(request: Request):
    """发帖前预检：前端边写边提示，命中敏感内容直接给用户看原因。"""
    from services import content_moderation

    data = await _json_body(request)
    texts = [data.get("title") or "", data.get("body") or data.get("content") or ""]
    result = content_moderation.check_texts(texts)
    if result.get("allowed"):
        return _j({"ok": True, "allowed": True})
    return _j(
        {
            "ok": True,
            "allowed": False,
            "category": result.get("category"),
            "label": result.get("label"),
            "matched": result.get("matched"),
            "message": result.get("reason"),
        }
    )


@app.post("/api/community/posts")
async def community_create(request: Request):
    from services import local_community

    local_community.init_db()
    author = (
        (request.session.get("user_name") or "").strip()
        or (request.session.get("user_email") or "").strip()
        or "用户"
    )
    # multipart 或 JSON
    if "multipart/form-data" in (request.headers.get("content-type") or ""):
        title = ((await _form_map(request)).get("title") or "").strip()
        body = ((await _form_map(request)).get("body") or (await _form_map(request)).get("content") or "").strip()
        category = ((await _form_map(request)).get("category") or "其他").strip()
        post_type = ((await _form_map(request)).get("post_type") or "question").strip()
        project_link = ((await _form_map(request)).get("project_link") or "").strip()
        upload = await _upload_one(request, 'attachment', 'file')
    else:
        data = await _json_body(request)
        title = (data.get("title") or "").strip()
        body = (data.get("body") or data.get("content") or "").strip()
        category = (data.get("category") or "其他").strip()
        post_type = (data.get("post_type") or "question").strip()
        project_link = (data.get("project_link") or "").strip()
        upload = None

    attach_name = ""
    attach_path = ""
    # 发布前内容审核（敏感话题/违规内容拦截）
    from services import content_moderation

    blocked = content_moderation.guard(
        [title, body, project_link, Path(upload.filename).name if (upload and upload.filename) else ""],
        scene="post",
        uid=request.session.get("user_id"),
    )
    if blocked:
        return _j(blocked, 400)
    try:
        if upload and upload.filename:
            raw_name = Path(upload.filename).name
            safe = secure_filename(raw_name) or f"attach_{uuid.uuid4().hex[:8]}"
            dest = local_community.ATTACH_DIR / f"{uuid.uuid4().hex[:10]}_{safe}"
            local_community.ATTACH_DIR.mkdir(parents=True, exist_ok=True)
            upload.save(str(dest))
            # 附件内容审核（ZIP / docx / 文本内部文本），命中则删文件并拒绝
            from services import attachment_moderation

            attach_hit = attachment_moderation.scan_file(
                dest, raw_name, scene="attachment", uid=request.session.get("user_id")
            )
            if attach_hit:
                try:
                    dest.unlink()
                except Exception:
                    pass
                return _j(attach_hit, 400)
            attach_name = raw_name
            attach_path = str(dest)
        pid = local_community.create_post(
            user_id=request.session.get("user_id"),
            author=author,
            title=title,
            body=body,
            category=category,
            post_type=post_type,
            project_link=project_link,
            attachment_name=attach_name,
            attachment_path=attach_path,
        )
    except ValueError as e:
        return _j({"ok": False, "success": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    try:
        from services import activity_log

        activity_log.record_from_request(
            request,
            "community.post.create",
            resource_type="post",
            resource_id=str(pid),
            meta={"post_type": post_type, "category": category},
        )
    except Exception:
        pass
    return _j({"ok": True, "success": True, "id": pid})


@app.get("/api/community/posts/{post_id}/download")
async def community_download(request: Request, post_id: int):
    from services import local_community

    local_community.init_db()
    post = local_community.get_post(post_id)
    if not post:
        return _j({"ok": False, "error": "帖子不存在"}, 404)
    path = local_community.attachment_abs_path(post)
    if not path:
        return _j({"ok": False, "error": "无附件"}, 404)
    name = post.get("attachment_name") or path.name
    return _safe_file_response(path, filename=name, as_attachment=True)


@app.delete("/api/community/posts/{post_id}")
async def community_delete(request: Request, post_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "success": False, "error": "请先登录后再删除"}, 401)
    try:
        local_community.init_db()
        ok = local_community.delete_post(post_id, int(uid))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    if not ok:
        return _j({"ok": False, "success": False, "error": "删除失败（仅作者可删）"}, 403)
    try:
        from services import activity_log

        activity_log.record_from_request(
            request,
            "community.post.delete",
            user_id=int(uid),
            resource_type="post",
            resource_id=str(post_id),
            meta={"by": "author"},
        )
    except Exception:
        pass
    return _j({"ok": True, "success": True})


@app.post("/api/community/posts/{post_id}/replies")
async def community_reply(request: Request, post_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录后再回复", "auth_required": True}, 401)

    uploads: List[_UploadAdapter] = []
    ct = (request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in ct:
        if (big := _upload_too_large(request)) is not None:
            return big
        try:
            form = await _upload_form(request)
        except Exception:
            form = None
        body = ""
        parent_raw = None
        if form is not None:
            body = str(form.get("body") or form.get("content") or "").strip()
            parent_raw = form.get("parent_id")
            for key in ("images", "image", "file", "attachment", "files"):
                for v in form.getlist(key):
                    if v is not None and hasattr(v, "filename") and getattr(v, "filename", None):
                        data_b = await v.read()
                        uploads.append(_UploadAdapter(Path(v.filename).name, data_b))
    else:
        data = await _json_body(request)
        body = (data.get("body") or data.get("content") or "").strip()
        parent_raw = data.get("parent_id")

    parent_id = None
    if parent_raw not in (None, "", 0, "0"):
        try:
            parent_id = int(parent_raw)
        except (TypeError, ValueError):
            return _j({"ok": False, "error": "parent_id 无效"}, 400)
    author = (
        (request.session.get("user_name") or "").strip()
        or (request.session.get("user_email") or "").strip()
        or "用户"
    )
    from services import content_moderation

    name_bits = [Path(u.filename).name for u in uploads if u and u.filename]
    blocked = content_moderation.guard(
        [body, *name_bits], scene="reply", uid=uid
    )
    if blocked:
        return _j(blocked, 400)

    saved_imgs: List[dict] = []
    saved_file: Optional[dict] = None
    cleanup_paths: List[str] = []
    try:
        local_community.init_db()
        local_community.ATTACH_DIR.mkdir(parents=True, exist_ok=True)
        max_img = local_community.REPLY_IMAGE_MAX
        max_img_bytes = local_community.REPLY_IMAGE_MAX_MB * 1024 * 1024
        max_file_bytes = local_community.REPLY_FILE_MAX_MB * 1024 * 1024
        for up in uploads:
            if not up or not up.filename:
                continue
            raw_name = Path(up.filename).name
            ext = Path(raw_name).suffix.lstrip(".").lower()
            if ext not in local_community.REPLY_FILE_EXT:
                return _j(
                    {
                        "ok": False,
                        "error": "附件仅支持："
                        + ", ".join(sorted(local_community.REPLY_FILE_EXT)),
                    },
                    400,
                )
            data_bytes = up.read()
            is_img = ext in local_community.REPLY_IMAGE_EXT
            limit = max_img_bytes if is_img else max_file_bytes
            if len(data_bytes) > limit:
                mb = local_community.REPLY_IMAGE_MAX_MB if is_img else local_community.REPLY_FILE_MAX_MB
                return _j({"ok": False, "error": f"附件不超过 {mb}MB"}, 400)
            safe = secure_filename(raw_name) or f"file_{uuid.uuid4().hex[:8]}.{ext}"
            dest = local_community.ATTACH_DIR / f"r_{uuid.uuid4().hex[:10]}_{safe}"
            dest.write_bytes(data_bytes)
            cleanup_paths.append(str(dest))
            from services import attachment_moderation

            hit = attachment_moderation.scan_file(
                dest, raw_name, scene="reply_image" if is_img else "attachment", uid=uid
            )
            if hit:
                for p in cleanup_paths:
                    try:
                        Path(p).unlink()
                    except Exception:
                        pass
                return _j(hit, 400)
            if is_img:
                if len(saved_imgs) >= max_img:
                    continue
                saved_imgs.append({"name": raw_name, "path": str(dest)})
            else:
                if saved_file is None:
                    saved_file = {"name": raw_name, "path": str(dest)}

        rid = local_community.add_reply(
            post_id=post_id,
            user_id=int(uid),
            author=author,
            body=body,
            parent_id=parent_id,
            images=saved_imgs,
            attachment=saved_file,
        )
    except ValueError as e:
        for p in cleanup_paths:
            try:
                Path(p).unlink()
            except Exception:
                pass
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        for p in cleanup_paths:
            try:
                Path(p).unlink()
            except Exception:
                pass
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, "id": rid})


@app.get("/api/community/replies/{reply_id}/download")
async def community_reply_download(request: Request, reply_id: int):
    from services import local_community

    try:
        local_community.init_db()
        got = local_community.reply_attachment_abs_path(int(reply_id))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    if not got:
        return _j({"ok": False, "error": "附件不存在"}, 404)
    path, name = got
    return _safe_file_response(path, filename=name, as_attachment=True)


@app.get("/api/community/replies/{reply_id}/images/{index}")
async def community_reply_image(request: Request, reply_id: int, index: int = 0):
    from services import local_community

    try:
        local_community.init_db()
        got = local_community.reply_image_abs_path(int(reply_id), int(index))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    if not got:
        return _j({"ok": False, "error": "图片不存在"}, 404)
    path, name = got
    return _safe_file_response(path, filename=name)


@app.post("/api/community/replies/{reply_id}/like")
async def community_reply_like(request: Request, reply_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "success": False, "error": "请先登录后再点赞"}, 401)
    try:
        local_community.init_db()
        result = local_community.like_reply(int(uid), int(reply_id))
    except ValueError as e:
        return _j({"ok": False, "success": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.delete("/api/community/replies/{reply_id}/like")
async def community_reply_unlike(request: Request, reply_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "success": False, "error": "请先登录"}, 401)
    try:
        local_community.init_db()
        result = local_community.unlike_reply(int(uid), int(reply_id))
    except ValueError as e:
        return _j({"ok": False, "success": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.delete("/api/community/replies/{reply_id}")
async def community_reply_delete(request: Request, reply_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "success": False, "error": "请先登录"}, 401)
    try:
        local_community.init_db()
        ok = local_community.delete_reply(int(reply_id), int(uid))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    if not ok:
        return _j({"ok": False, "success": False, "error": "删除失败（仅作者可删）"}, 403)
    return _j({"ok": True, "success": True})


@app.post("/api/community/posts/{post_id}/report")
async def community_report(request: Request, post_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "success": False, "error": "请先登录后再举报"}, 401)
    data = await _json_body(request)
    reason = (data.get("reason") or "").strip()
    try:
        local_community.init_db()
        result = local_community.report_post(int(uid), int(post_id), reason)
    except ValueError as e:
        return _j({"ok": False, "success": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.get("/api/community/notifications")
async def community_notifications(request: Request):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "success": False, "error": "请先登录", "auth_required": True}, 401)
    unread_only = (request.query_params.get("unread_only") or "").strip().lower() in (
        "1",
        "true",
        "yes",
    )
    try:
        limit = int(request.query_params.get("limit") or "30")
    except ValueError:
        limit = 30
    try:
        local_community.init_db()
        data = local_community.list_notifications(
            int(uid), unread_only=unread_only, limit=limit
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **data})


@app.post("/api/community/notifications/read")
async def community_notifications_read(request: Request):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "success": False, "error": "请先登录", "auth_required": True}, 401)
    data = await _json_body(request)
    ids = data.get("ids") or data.get("notification_ids") or []
    if not isinstance(ids, list):
        ids = []
    all_unread = bool(data.get("all") or data.get("all_unread"))
    try:
        local_community.init_db()
        result = local_community.mark_notifications_read(
            int(uid),
            notification_ids=[int(x) for x in ids if x is not None],
            all_unread=all_unread,
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.get("/api/community/me/badge")
async def community_me_badge(request: Request):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        local_community.init_db()
        data = local_community.me_badge(int(uid))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **data})


@app.get("/api/community/me/settings")
async def community_me_settings_get(request: Request):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        local_community.init_db()
        settings = local_community.get_user_settings(int(uid))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, "settings": settings})


@app.put("/api/community/me/settings")
@app.post("/api/community/me/settings")
async def community_me_settings_set(request: Request):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    data = await _json_body(request)
    patch = data.get("settings") if isinstance(data.get("settings"), dict) else data
    try:
        local_community.init_db()
        settings = local_community.update_user_settings(int(uid), patch or {})
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, "settings": settings})


@app.post("/api/community/me/emoji")
async def community_me_emoji(request: Request):
    """表情个性化：记录常用 / 切换收藏。"""
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    data = await _json_body(request)
    action = str((data or {}).get("action") or "").strip().lower()
    emoji = (data or {}).get("emoji")
    try:
        local_community.init_db()
        if action == "use":
            settings = local_community.record_emoji_use(int(uid), emoji)
        elif action == "fav":
            settings = local_community.toggle_emoji_fav(int(uid), emoji, force=True)
        elif action == "unfav":
            settings = local_community.toggle_emoji_fav(int(uid), emoji, force=False)
        elif action == "toggle_fav":
            settings = local_community.toggle_emoji_fav(int(uid), emoji)
        elif action == "skin":
            settings = local_community.set_emoji_skin(int(uid), (data or {}).get("skin", 0))
        else:
            return _j({"ok": False, "error": "action 无效"}, 400)
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({
        "ok": True,
        "success": True,
        "settings": settings,
        "emoji_recent": settings.get("emoji_recent") or [],
        "emoji_fav": settings.get("emoji_fav") or [],
        "emoji_skin": settings.get("emoji_skin", 0),
    })


@app.get("/api/community/dm/threads")
async def community_dm_threads(request: Request):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        limit = int(request.query_params.get("limit") or "50")
    except ValueError:
        limit = 50
    try:
        local_community.init_db()
        items = local_community.list_dm_threads(int(uid), limit=limit)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, "threads": items})


@app.post("/api/community/dm/with/{user_id}")
async def community_dm_with(request: Request, user_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        local_community.init_db()
        thread = local_community.get_or_create_dm_thread(int(uid), int(user_id))
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, "thread": thread})


@app.get("/api/community/dm/threads/{thread_id}/messages")
async def community_dm_messages(request: Request, thread_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        limit = int(request.query_params.get("limit") or "100")
    except ValueError:
        limit = 100
    try:
        local_community.init_db()
        data = local_community.list_dm_messages(int(thread_id), int(uid), limit=limit)
        local_community.mark_dm_thread_read(int(thread_id), int(uid))
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **data})


@app.post("/api/community/dm/threads/{thread_id}/messages")
async def community_dm_send(request: Request, thread_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    data = await _json_body(request)
    body = (data.get("body") or data.get("content") or "").strip()
    from services import content_moderation

    blocked = content_moderation.guard([body], scene="dm", uid=uid)
    if blocked:
        return _j(blocked, 400)
    try:
        local_community.init_db()
        msg = local_community.send_dm_message(int(thread_id), int(uid), body)
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, "message": msg})


@app.post("/api/community/dm/threads/{thread_id}/read")
async def community_dm_read(request: Request, thread_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "error": "请先登录", "auth_required": True}, 401)
    try:
        local_community.init_db()
        result = local_community.mark_dm_thread_read(int(thread_id), int(uid))
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.post("/api/community/posts/{post_id}/not-interested")
async def community_not_interested(request: Request, post_id: int):
    from services import local_community

    uid = request.session.get("user_id")
    if not uid:
        return _j({"ok": False, "success": False, "error": "请先登录"}, 401)
    try:
        local_community.init_db()
        result = local_community.mark_not_interested(int(uid), int(post_id))
    except ValueError as e:
        return _j({"ok": False, "success": False, "error": str(e)}, 400)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True, **result})


@app.post("/api/community/events")
async def community_events(request: Request):
    """通用埋点（如点击卡片 click）。"""
    from services import local_community

    uid = request.session.get("user_id")
    data = await _json_body(request)
    et = (data.get("event_type") or data.get("type") or "").strip()
    if et not in ("click", "view", "dwell"):
        return _j({"ok": False, "error": "不支持的事件类型"}, 400)
    try:
        pid = data.get("post_id")
        local_community.init_db()
        local_community.record_event(
            user_id=int(uid) if uid else None,
            post_id=int(pid) if pid is not None else None,
            event_type=et,
            tab=(data.get("tab") or "")[:32],
            extra=(data.get("extra") or "")[:200],
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "error": str(e)}, 500)
    return _j({"ok": True, "success": True})


async def _save_upload_from_request(request: Request):
    """从 multipart 保存文件到当前用户 uploads，返回本地路径字符串或空。"""
    from config import bind_request_user, user_upload_dir

    if (__up := await _upload_one(request, 'file')) is None:
        return ""
    f = __up
    if not f or not f.filename:
        return ""
    uid = request.session.get("user_id")
    if uid:
        bind_request_user(int(uid))
        upload_root = user_upload_dir(int(uid))
    else:
        upload_root = Path(str(UPLOAD_DIR))
    upload_root.mkdir(parents=True, exist_ok=True)
    raw_name = Path(f.filename).name
    dest = upload_root / raw_name
    if dest.exists():
        dest = upload_root / f"{Path(raw_name).stem}_{uuid.uuid4().hex[:6]}{Path(raw_name).suffix}"
    f.save(str(dest))
    return str(dest.resolve())


def _parse_interview_questions(report: str, want: int = 8) -> list:
    """从 Markdown / JSON 报告中抽出题目列表。"""
    import json
    import re

    text = (report or "").strip()
    if not text:
        return []

    def _is_bad_stem(s: str) -> bool:
        s = (s or "").strip()
        if len(s) < 8:
            return True
        if "不要输出思考" in s or "Markdown 有序" in s or "只输出题目正文" in s:
            return True
        if ("生成" in s and ("面试题" in s or "答辩题" in s)) and len(s) < 180:
            return True
        if s.startswith("用户要求我作为") or (
            "基于提供的" in s and "生成" in s and "题" in s
        ):
            return True
        return False

    # JSON 优先
    try:
        from vendor.openai_compat import extract_json_object_text

        blob = extract_json_object_text(text) or text
        obj = json.loads(blob)
        if isinstance(obj, dict) and isinstance(obj.get("questions"), list):
            out = []
            for i, q in enumerate(obj["questions"]):
                if isinstance(q, str):
                    stem = q.strip()
                    detail = stem
                elif isinstance(q, dict):
                    stem = (q.get("question") or q.get("text") or "").strip()
                    detail = stem
                else:
                    continue
                if _is_bad_stem(stem):
                    continue
                out.append({"id": len(out) + 1, "text": stem, "detail": detail})
                if len(out) >= max(1, want):
                    break
            if out:
                return out
    except Exception:
        pass

    items = []
    parts = re.split(r"\n(?=\s*(?:\d+[\.、\)]|#{1,3}\s*\d+))", text)
    for p in parts:
        p = p.strip()
        if not p:
            continue
        title = re.sub(r"^\s*(?:\d+[\.、\)]|#{1,3}\s*\d+[.\s]*)\s*", "", p.split("\n", 1)[0]).strip()
        if _is_bad_stem(title):
            continue
        items.append({"id": len(items) + 1, "text": title, "detail": p})
        if len(items) >= max(1, want):
            break
    return items


def _run_profile_analyze(
    request: Request,

    analysis_type: str,
    content: str,
    file_path: str,
    *,
    title_hint: str = "",
    meta: Optional[dict] = None,
    question_count: int = 8,
    interview_mode: str = "",
):
    from services import analysis_history, profile_radar
    from tools.research import analyze_project_or_resume
    import inspect as _insp

    # 面试/答辩模式已写在 content 前缀（【模拟面试】/【模拟答辩】），
    # 此处不再传 interview_mode，避免旧版 research.py 缺参导致 TypeError。
    _ = interview_mode  # 保留形参兼容调用方
    _kwargs = {
        "content": content,
        "file_path": file_path,
        "analysis_type": analysis_type,
        "title_hint": title_hint,
        "output_stem": (Path(file_path).stem if file_path else (title_hint or "")),
    }
    if "question_count" in _insp.signature(analyze_project_or_resume).parameters:
        _kwargs["question_count"] = question_count
    result = analyze_project_or_resume(**_kwargs)
    report = result.get("report") or ""
    if not str(report).strip():
        raise RuntimeError("分析完成但报告为空，请重试。")
    fname = result.get("filename") or result.get("resume_docx") or ""
    scores = result.get("scores")
    uid = request.session.get("user_id")
    radar = profile_radar.aggregate_radar(user_id=int(uid) if uid else None)

    kind_map = {
        "project": "project",
        "resume_review": "resume",
        "resume": "resume",
        "interview": "interview",
    }
    kind = kind_map.get(analysis_type, analysis_type)
    title = (
        title_hint
        or result.get("title")
        or (Path(fname).stem if fname else analysis_type)
    )
    meta_out = dict(meta or {})
    if analysis_type == "resume":
        meta_out.setdefault("subtype", "rewrite")
        if fname:
            meta_out["output_filename"] = fname
            meta_out["download_url"] = f"/api/download/{quote(fname)}"
    if analysis_type == "resume_review":
        meta_out.setdefault("subtype", "review")
    questions = result.get("questions")
    if analysis_type == "interview":
        if not questions:
            questions = _parse_interview_questions(report, want=question_count)
        # 统一字段，去掉指令噪音题
        cleaned = []
        for i, q in enumerate(questions or []):
            if isinstance(q, str):
                stem = q.strip()
                detail = stem
            elif isinstance(q, dict):
                stem = (q.get("text") or q.get("question") or "").strip()
                detail = (q.get("detail") or stem).strip()
            else:
                continue
            if len(stem) < 8:
                continue
            if ("不要输出思考" in stem) or ("Markdown" in stem and "题" in stem):
                continue
            if "用户要求我作为" in stem or (
                "生成" in stem and "面试题" in stem and "考察点" in stem
            ):
                continue
            cleaned.append(
                {
                    "id": i + 1,
                    "text": stem,
                    "detail": detail,
                    "focus": (q.get("focus") if isinstance(q, dict) else "") or "",
                    "type": (q.get("type") if isinstance(q, dict) else "") or "",
                }
            )
        questions = cleaned
        if not questions:
            raise RuntimeError("未解析到有效面试题（疑似模型复述了出题说明），请重新生成题目。")

    rid = analysis_history.insert_report(
        user_id=uid,
        kind=kind,
        title=str(title)[:120],
        input_excerpt=(content or "")[:500],
        report_md=report,
        scores=scores if isinstance(scores, dict) else None,
        meta=meta_out,
    )

    out = {
        "ok": True,
        "success": True,
        "message": result.get("message") or "分析完成",
        "analysis_type": analysis_type,
        "report": report,
        "report_md": report,
        "report_id": rid,
        "title": title,
        "filename": fname,
        "download_url": f"/api/download/{quote(fname)}" if fname else "",
        "scores": scores,
        "radar": radar,
        "questions": questions,
        "question_count": len(questions) if questions else 0,
        "session_title": title_hint or ("模拟答辩" if (meta_out.get("mode") == "defense") else "模拟面试"),
    }
    return out


@app.post("/api/ai-analysis/project")
async def api_ai_project(request: Request):
    """原站兼容：项目分析。"""
    content = ((await _form_map(request)).get("description") or (await _form_map(request)).get("content") or "").strip()
    title = ((await _form_map(request)).get("title") or "").strip()
    file_path = await _save_upload_from_request(request)
    if not title and file_path:
        title = Path(file_path).stem
    if title:
        content = f"# {title}\n\n{content}" if content else title
    if not content and not file_path:
        return _j({"ok": False, "success": False, "error": "请上传文件或填写项目说明"}, 400)
    try:
        return _j(_run_profile_analyze(request, "project", content, file_path, title_hint=title))
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
@app.post("/api/ai-analysis/resume")
async def api_ai_resume(request: Request):
    content = ((await _form_map(request)).get("text") or (await _form_map(request)).get("content") or "").strip()
    title = ((await _form_map(request)).get("title") or "").strip()
    file_path = await _save_upload_from_request(request)
    if not title and file_path:
        title = Path(file_path).stem
    if not content and not file_path:
        return _j({"ok": False, "success": False, "error": "请上传简历或粘贴正文"}, 400)
    try:
        from urllib.parse import quote

        from tools.research import analyze_project_or_resume

        data = _run_profile_analyze(request, "resume_review", content, file_path, title_hint=title or "简历分析"
        )
        # 分析之外再生成「可投递的优化简历」Word，一并返回下载
        try:
            rewritten = analyze_project_or_resume(
                content=content,
                file_path=file_path or "",
                analysis_type="resume",
                title_hint=title,
                output_stem=title or (Path(file_path).stem if file_path else ""),
            )
            fname = (
                rewritten.get("filename")
                or rewritten.get("resume_docx")
                or rewritten.get("docx_filename")
                or ""
            )
            if fname:
                data["resume_docx"] = fname
                data["filename"] = fname
                data["download_url"] = f"/api/download/{quote(fname)}"
                data["format_preserved"] = bool(rewritten.get("format_preserved"))
                data["change_summary"] = rewritten.get("change_summary") or ""
                data["message"] = (
                    (data.get("message") or "分析完成")
                    + f"；已生成优化简历，可下载：{fname}"
                )
                # 把改写摘要附到报告末尾，便于同页查看
                summary = (rewritten.get("change_summary") or "").strip()
                if summary:
                    data["report"] = (
                        (data.get("report") or "")
                        + "\n\n---\n\n## 已生成优化简历（请下载 Word）\n\n"
                        + summary
                    )
                    data["report_md"] = data["report"]
                # 历史条目补上下载信息
                from services import analysis_history

                rid = data.get("report_id")
                if rid:
                    rep = analysis_history.get_report(rid)
                    if rep is not None:
                        meta = dict(rep.get("meta") or {})
                        meta["download_url"] = data["download_url"]
                        meta["output_filename"] = fname
                        meta["has_optimized_resume"] = True
                        rep["meta"] = meta
                        # 轻量回写
                        items = analysis_history.list_reports(limit=80)
                        for i, it in enumerate(items):
                            if str(it.get("id")) == str(rid):
                                items[i] = rep
                                break
                        # list_reports 不写盘；直接用内部 _load/_save
                        from services.analysis_history import _load, _save

                        all_items = _load()
                        for i, it in enumerate(all_items):
                            if str(it.get("id")) == str(rid):
                                all_items[i] = rep
                                break
                        _save(all_items)
        except Exception as e:
            traceback.print_exc()
            data["rewrite_error"] = str(e)
            data["message"] = (data.get("message") or "分析完成") + f"（优化简历生成失败：{e}）"
        return _j(data)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
@app.post("/api/ai-analysis/resume/rewrite")
async def api_ai_resume_rewrite(request: Request):
    try:
        try:
            from services.codec_fix import ensure_zip_codecs

            ensure_zip_codecs()
        except Exception:
            pass
        from config import bind_request_user

        uid = request.session.get("user_id")
        if uid:
            bind_request_user(int(uid))

        content = ((await _form_map(request)).get("text") or (await _form_map(request)).get("content") or "").strip()
        instructions = ((await _form_map(request)).get("instructions") or "").strip()
        title = ((await _form_map(request)).get("title") or "").strip()
        file_path = await _save_upload_from_request(request)
        if not title and file_path:
            title = Path(file_path).stem
        if not content and not file_path:
            return _j(
                {"ok": False, "success": False, "error": "请上传简历（docx/pdf/txt/md）或粘贴正文"}
            ), 400
        parts = []
        if content:
            parts.append(content)
        if instructions:
            parts.append("用户额外要求：\n" + instructions)
        payload = "\n\n".join(parts)
        data = _run_profile_analyze(request, "resume",
            payload,
            file_path,
            title_hint=title or "简历改写",
            meta={"subtype": "rewrite"},
        )
        # 统一补下载字段，避免前端拿不到文件
        fname = (
            data.get("filename")
            or data.get("resume_docx")
            or data.get("docx_filename")
            or ""
        )
        if fname and not data.get("download_url"):
            data["download_url"] = f"/api/download/{quote(fname)}"
            data["filename"] = fname
        if not fname:
            return _j(
                {
                    "ok": False,
                    "success": False,
                    "error": data.get("error")
                    or data.get("message")
                    or "改写完成但未生成 Word 文件，请重试或改用粘贴正文",
                }
            ), 500
        data["ok"] = True
        data["success"] = True
        return _j(data)
    except Exception as e:
        traceback.print_exc()
        err = str(e)
        if "cp437" in err.lower() or "unknown encoding" in err.lower():
            err = (
                "服务器缺少 cp437 编码（处理 Word 失败）。"
                "请确认已上传 _boot_codecs.py 并重启项目后再试。"
            )
        return _j({"ok": False, "success": False, "error": err}, 500)
@app.post("/api/ai-analysis/interview/questions")
async def api_ai_interview_questions(request: Request):
    mode = ((await _form_map(request)).get("mode") or "interview").strip().lower()
    if mode not in ("interview", "defense"):
        mode = "interview"
    material = ((await _form_map(request)).get("material") or (await _form_map(request)).get("content") or "").strip()
    role = ((await _form_map(request)).get("role") or "").strip()
    try:
        q_count = int((await _form_map(request)).get("question_count") or 8)
    except (TypeError, ValueError):
        q_count = 8
    q_count = 5 if q_count < 6 else (10 if q_count > 8 else 8)
    tag = "【模拟答辩】" if mode == "defense" else "【模拟面试】"
    parts = [tag, f"请生成恰好 {q_count} 道题，编号 1～{q_count}。"]
    if role:
        parts.append(f"方向/岗位：{role}")
    if material:
        parts.append(material)
    content = "\n".join(parts)
    file_path = await _save_upload_from_request(request)
    if not material and not file_path:
        return _j({"ok": False, "success": False, "error": "请上传材料或填写摘要"}, 400)
    try:
        data = _run_profile_analyze(
            request,
            "interview",
            content,
            file_path,
            title_hint="模拟答辩" if mode == "defense" else "模拟面试",
            meta={"mode": mode},
            question_count=q_count,
            interview_mode=mode,
        )
        return _j(data)
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)
@app.get("/api/ai-analysis/profile/radar")
async def api_ai_radar(request: Request):
    from services import profile_radar

    uid = request.session.get("user_id")
    return _j(
        {
            "ok": True,
            "success": True,
            "radar": profile_radar.aggregate_radar(user_id=int(uid) if uid else None),
        }
    )


@app.get("/api/ai-analysis/project/history")
async def api_ai_project_history(request: Request):
    from services import analysis_history

    uid = request.session.get("user_id")
    items = analysis_history.list_reports(user_id=uid, kind="project", limit=10)
    return _j({"ok": True, "success": True, "items": items, "limit": 10})


@app.get("/api/ai-analysis/resume/history")
async def api_ai_resume_history(request: Request):
    from services import analysis_history

    uid = request.session.get("user_id")
    items = analysis_history.list_reports(user_id=uid, kind="resume", limit=30)
    return _j({"ok": True, "success": True, "items": items})


@app.get("/api/ai-analysis/interview/history")
async def api_ai_interview_history(request: Request):
    from services import analysis_history

    uid = request.session.get("user_id")
    items = analysis_history.list_reports(user_id=uid, kind="interview", limit=30)
    return _j({"ok": True, "success": True, "items": items})


@app.delete("/api/ai-analysis/interview/history/{report_id}")
async def api_ai_interview_history_delete(request: Request, report_id: str):
    from services import analysis_history

    uid = request.session.get("user_id")
    if not uid:
        return _auth_required_json()
    ok = analysis_history.delete_report(report_id, user_id=int(uid))
    if not ok:
        return _j({"ok": False, "success": False, "error": "报告不存在或无权删除"}, 404)
    return _j({"ok": True, "success": True})


@app.get("/api/ai-analysis/interview/session")
async def api_ai_interview_session_get(request: Request):
    from services import interview_session as IVS

    uid = request.session.get("user_id")
    if not uid:
        return _auth_required_json()
    resume = IVS.resume_session(int(uid))
    return _j(
        {
            "ok": True,
            "success": True,
            "session": resume.get("session"),
            "resumable": bool(resume.get("resumable")),
            "session_id": resume.get("session_id"),
            "quiz_id": resume.get("quiz_id"),
            "question_index": resume.get("question_index"),
            "question_count": resume.get("question_count"),
            "dialogue_turns": resume.get("dialogue_turns"),
        }
    )


@app.put("/api/ai-analysis/interview/session")
async def api_ai_interview_session_put(request: Request):
    from services import interview_session as IVS

    uid = request.session.get("user_id")
    if not uid:
        return _auth_required_json()
    body = await _json_body(request)
    data = IVS.save_session(int(uid), body or {})
    return _j({"ok": True, "success": True, "session": data})


@app.delete("/api/ai-analysis/interview/session")
async def api_ai_interview_session_delete(request: Request):
    from services import interview_session as IVS

    uid = request.session.get("user_id")
    if not uid:
        return _auth_required_json()
    IVS.clear_session(int(uid))
    return _j({"ok": True, "success": True})


@app.get("/api/ai-analysis/reports/{report_id}")
async def api_ai_report_detail(request: Request, report_id: str):
    from services import analysis_history

    rep = analysis_history.get_report(report_id, user_id=request.session.get("user_id"))
    if not rep:
        return _j({"ok": False, "success": False, "error": "报告不存在"}, 404)
    return _j({"ok": True, "success": True, "report": rep})


@app.post("/api/ai-analysis/interview/turn")
async def api_ai_interview_turn(request: Request):
    """电话面试回合：开场 / 追问 / 下一题（确定性推进，避免空回复卡住）。"""
    import json
    import re

    from openai import OpenAI

    from config import DASHSCOPE_API_KEY, LLM_BASE_URL, LLM_MODEL, LLM_TEMPERATURE
    from vendor.openai_compat import (
        analysis_completion_kwargs,
        extract_json_object_text,
        message_text,
    )

    data = await _json_body(request)
    mode = (data.get("mode") or "interview").strip().lower()
    questions = data.get("questions") or []
    dialogue = data.get("dialogue") or []
    user_message = (data.get("user_message") or "").strip()
    q_index = int(data.get("question_index") or 0)
    follow_ups = data.get("follow_up_counts") or {}
    if not questions:
        return _j({"success": False, "error": "无题目"}, 400)
    q_index = max(0, min(q_index, len(questions) - 1))
    speaker = "评委" if mode == "defense" else "面试官"
    n_total = len(questions)

    def _stem(q) -> str:
        if isinstance(q, dict):
            t = (q.get("text") or q.get("question") or "").strip()
            if t:
                return t
            detail = (q.get("detail") or "").strip()
            return detail.split("\n", 1)[0].strip()[:280] if detail else ""
        return str(q or "").strip()[:280]

    def _is_meta_reply(s: str) -> bool:
        t = (s or "").strip()
        if not t:
            return True
        # 模型常把提示里的「字段示例」原样吐出
        placeholders = (
            "一句口语过渡或追问",
            "一句口语过渡",
            "对考生说的一句口语",
            "简短过渡",
            "口语过渡或追问",
            "follow_up|next_question|end",
            "action\":",
        )
        if any(p in t for p in placeholders) and len(t) < 80:
            return True
        if t in placeholders or t.strip("\"'") in (
            "一句口语过渡或追问",
            "好的我们继续",
        ):
            return True
        bad_marks = (
            "输出一个JSON",
            "输出 JSON",
            "只输出一个 JSON",
            "当前状态分析",
            "规则判断",
            "action=",
            "action：",
            "fu==",
            "fu>=",
            "用户要求我作为",
            "follow_up",
            "next_question",
            '"reply"',
            "本题已追问",
            "最多 1 次",
            "最多1次",
            "格式：",
            "JSON 格式",
        )
        hit = sum(1 for m in bad_marks if m in t)
        if hit >= 1 and len(t) > 80:
            return True
        if hit >= 2:
            return True
        if t.lstrip().startswith("{") and "action" in t:
            return True
        return False

    def _clean_reply(s: str, *, fallback: str) -> str:
        t = (s or "").strip().strip("\"'")
        if not t or _is_meta_reply(t):
            return fallback
        # 去掉可能夹带的 JSON / 规则残片
        t = re.sub(r"\{[\s\S]*\}", "", t).strip()
        t = re.sub(r"(?:^|\n)\s*下一题[:：].*$", "", t, flags=re.M).strip()
        t = re.sub(r"\s+", " ", t).strip()
        if not t or _is_meta_reply(t) or len(t) > 160:
            return fallback
        return t

    if user_message == "__START__":
        text = _stem(questions[0])
        return _j(
            {
                "success": True,
                "action": "ask",
                "assistant_message": f"你好，我是本次{speaker}。第一题：{text}",
                "question_index": 0,
                "is_follow_up": False,
                "follow_up_counts": follow_ups,
            }
        )

    if not user_message:
        return _j({"success": False, "error": "作答内容为空"}, 400)
    cur_key = str(q_index)
    fu = int(follow_ups.get(cur_key) or 0)
    q = questions[q_index] if isinstance(questions[q_index], dict) else {}
    qtext = _stem(questions[q_index])
    is_last = q_index >= n_total - 1
    from services.interview_quality import min_turn_rubric

    answer_rubric = min_turn_rubric(question=qtext, answer=user_message)
    # 极短/纯套话：拒收本回合，避免空转追问
    if not answer_rubric.get("ok") and float(answer_rubric.get("score") or 0) < 0.3:
        return _j(
            {
                "success": False,
                "error": "作答过短或过于空泛，请结合题目补充具体技术/数据后再答",
                "answer_rubric": answer_rubric,
            },
            400,
        )

    def _pick_anchor(answer: str, question: str) -> str:
        """从考生回答/题干中抽一个可追问的技术锚点。"""
        text = f"{answer}\n{question}"
        # 常见技术词优先
        tech = re.findall(
            r"(?:RAG|DAG|Actor|Planner|Finalize|LabelImg|YOLO|VOC|FastAPI|Redis|"
            r"Docker|K8s|Kafka|MySQL|PostgreSQL|向量|召回|延迟|压测|鉴权|回溯|"
            r"编排|多智能体|标注|融合|定级|交叉验证|asyncio|networkx|"
            r"[\u4e00-\u9fffA-Za-z][\u4e00-\u9fffA-Za-z0-9_\-]{1,16})",
            text,
        )
        stop = {
            "我们", "然后", "以及", "通过", "进行", "实现", "项目", "系统", "主要",
            "具体", "可以", "这个", "那个", "一个", "如果", "因为", "所以", "考生",
            "面试官", "评委", "首先", "其次", "最后", "关键", "步骤", "说明",
        }
        for w in tech:
            w = w.strip()
            if len(w) < 2 or w in stop:
                continue
            if w.isdigit():
                continue
            return w[:24]
        # 退化为题干里冒号/顿号前片段
        m = re.search(r"[「“\"]([^」”\"]{2,20})[」”\"]", question)
        if m:
            return m.group(1)
        return ""

    def _contextual_follow_up() -> str:
        """按题目/回答生成不重复的追问，避免固定套话。"""
        # 出题时若带了 follow_ups，优先用
        preset = []
        if isinstance(q, dict):
            fus = q.get("follow_ups") or q.get("followup") or []
            if isinstance(fus, str) and fus.strip():
                preset = [fus.strip()]
            elif isinstance(fus, list):
                preset = [str(x).strip() for x in fus if str(x).strip()]
        if preset:
            return preset[fu % len(preset)][:80]

        anchor = _pick_anchor(user_message, qtext)
        templates = [
            "你刚提到{a}，当时遇到的最大坑是什么？怎么解决的？",
            "关于{a}，线上出过故障吗？你们怎么排查和兜底？",
            "若把{a}的数据量放大 10 倍，现有方案哪里会先撑不住？",
            "这块{a}有没有量化指标？如何验证有效？",
            "如果不用现在的{a}方案，备选是什么，为何没选？",
            "请用一个真实例子说明{a}从输入到输出怎么走。",
            "{a}和相邻模块怎么协作？接口或状态如何约定？",
            "评审时有人质疑{a}的必要性，你会怎么回应？",
        ]
        if not anchor:
            # 仍避免同一句：按题号轮换通用但不同的追问
            generics = [
                "你回答里最核心的一步，线上怎么监控它是否正常？",
                "如果需求变更，你刚才这套流程哪里改动成本最高？",
                "有没有一组具体数据能证明你说的效果？",
                "请补充一个你亲自排查过的失败案例。",
                "团队里别人接手时，文档或代码哪块最容易踩坑？",
                "这个设计上线后你最担心的风险点是什么？",
            ]
            return generics[q_index % len(generics)]
        return templates[(q_index + len(user_message)) % len(templates)].format(a=anchor)

    def _contextual_bridge() -> str:
        bridges = [
            "明白了，我们换个角度继续。",
            "这块清楚了，下一题。",
            "好，节奏不错，继续。",
            "收到，我们往下看。",
            "可以，进入下一题。",
        ]
        return bridges[q_index % len(bridges)]

    # 把固定套话也当成无效，强制走情境追问
    def _is_canned_follow_up(s: str) -> bool:
        t = (s or "").strip()
        cans = (
            "请再具体一点",
            "结合项目实现说明关键步骤",
            "结合项目里的具体实现或关键步骤",
            "请再展开一点：结合项目",
            "请再补充一点落地细节：关键步骤",
        )
        return any(c in t for c in cans)

    def _pack(action: str, reply: str):
        fu_out = dict(follow_ups)
        if action == "follow_up":
            fu_out[cur_key] = fu + 1
            msg = _clean_reply(reply, fallback=_contextual_follow_up())
            if _is_canned_follow_up(msg):
                msg = _contextual_follow_up()
            return {
                "success": True,
                "action": "follow_up",
                "assistant_message": msg,
                "question_index": q_index,
                "is_follow_up": True,
                "follow_up_counts": fu_out,
                "answer_rubric": answer_rubric,
            }
        if action == "next_question":
            ni = q_index + 1
            ntext = _stem(questions[ni])
            bridge = _clean_reply(reply, fallback=_contextual_bridge())
            if _is_canned_follow_up(bridge) or _is_meta_reply(bridge):
                bridge = _contextual_bridge()
            msg = f"{bridge}\n\n下一题：{ntext}"
            return {
                "success": True,
                "action": "next_question",
                "assistant_message": msg,
                "question_index": ni,
                "is_follow_up": False,
                "follow_up_counts": fu_out,
                "answer_rubric": answer_rubric,
            }
        msg = _clean_reply(reply, fallback=f"感谢作答。本轮{speaker}面试到此结束。")
        return {
            "success": True,
            "action": "end",
            "assistant_message": msg,
            "question_index": q_index,
            "is_follow_up": False,
            "follow_up_counts": fu_out,
            "answer_rubric": answer_rubric,
        }

    def _fallback_action() -> str:
        if fu < 1:
            return "follow_up"
        if not is_last:
            return "next_question"
        return "end"

    key = (DASHSCOPE_API_KEY or "").strip()
    if not key:
        return _j({"success": False, "error": "未配置大模型 Key"}, 500)
    hist_lines = []
    for d in (dialogue or [])[-10:]:
        role = "考生" if d.get("role") == "user" else speaker
        content = str(d.get("content") or "")
        if _is_meta_reply(content) or _is_canned_follow_up(content):
            m = re.search(r"下一题[:：]\s*(.+)$", content, flags=re.S)
            content = (m.group(1).strip() if m else "")[:200]
            if not content:
                continue
        hist_lines.append(f"{role}: {content}")
    if not hist_lines or not hist_lines[-1].startswith("考生:"):
        hist_lines.append(f"考生: {user_message}")
    hist = "\n".join(hist_lines)

    # 截一段考生原话，逼模型点名追问，而不是套话
    ans_snip = re.sub(r"\s+", " ", user_message).strip()[:120]
    try:
        from vendor.ai_analysis_prompts import INTERVIEW_TURN_SYSTEM
        from vendor.interview_skill_guidance import build_turn_system_addon

        preset_fu = ""
        if isinstance(q, dict):
            fus = q.get("follow_ups") or []
            if isinstance(fus, list) and fus:
                preset_fu = str(fus[0])[:120]
        mode_addon = build_turn_system_addon(
            mode="defense" if mode == "defense" else "interview"
        )
        sys = (
            INTERVIEW_TURN_SYSTEM
            + f"\n\n【本回合】你是{speaker}。只输出 JSON，不要分析过程。\n"
            f"进度：第{q_index + 1}/{n_total}题，本题已追问{fu}次（最多1次）。\n"
            f"当前题目：{qtext}\n"
            + (f"预设升级追问（仅当与考生回答相关时可用）：{preset_fu}\n" if preset_fu else "")
            + f"考生刚说（摘录）：{ans_snip or '（较短）'}\n"
            f"{mode_addon}\n"
            "本回合字段以 reply + action=follow_up|next_question|end 为准"
            "（可省略 subtitle 等扩展字段）。\n"
            "若 action=follow_up：reply 必须点名考生回答里的某个具体技术/模块/数据追问一句，"
            "禁止「请再具体一点」「关键步骤」「结合项目实现」等套话。\n"
            "若 action=next_question：reply 只写简短过渡，不要出题干。\n"
            "示例："
            '{"reply":"你说的 DAG 并行采集，失败重试怎么做的？","action":"follow_up"}'
        )
    except Exception:
        sys = (
        f"你是{speaker}。只输出 JSON，不要分析过程。\n"
        f"进度：第{q_index + 1}/{n_total}题，本题已追问{fu}次（最多1次）。\n"
        f"当前题目：{qtext}\n"
        f"考生刚说（摘录）：{ans_snip or '（较短）'}\n"
        "字段：reply；action=follow_up|next_question|end。\n"
        "若 action=follow_up：reply 必须点名考生回答里的某个具体技术/模块/数据追问一句，"
        "禁止使用「请再具体一点」「关键步骤」「结合项目实现」等套话。\n"
        "若 action=next_question：reply 只写简短过渡（如「好，下一题」），不要出题干。\n"
        "示例："
        '{"reply":"你说的 DAG 并行采集，失败重试怎么做的？","action":"follow_up"}'
    )
    prompt = f"{hist}\n\n只输出 JSON："

    action = ""
    reply = ""
    try:
        client = OpenAI(api_key=key, base_url=LLM_BASE_URL, timeout=120)
        try:
            from vendor.openai_compat import instrument_openai_client

            instrument_openai_client(client, source="interview_judge")
        except Exception:
            pass
        kw = analysis_completion_kwargs(LLM_TEMPERATURE)
        resp = client.chat.completions.create(
            model=LLM_MODEL,
            messages=[
                {"role": "system", "content": sys},
                {"role": "user", "content": prompt},
            ],
            max_tokens=220,
            **kw,
        )
        msg_obj = resp.choices[0].message
        raw = message_text(msg_obj, allow_reasoning_fallback=False)
        if not extract_json_object_text(raw or ""):
            reasoning = getattr(msg_obj, "reasoning_content", None) or ""
            raw = extract_json_object_text(str(reasoning)) or raw or message_text(
                msg_obj, allow_reasoning_fallback=True
            )
        blob = extract_json_object_text(raw or "") or ""
        obj = {}
        if blob:
            try:
                parsed = json.loads(blob)
                if isinstance(parsed, dict):
                    obj = parsed
            except Exception:
                obj = {}
        if obj:
            reply = str(obj.get("reply") or "").strip()
            action = str(obj.get("action") or "").strip().lower()
        if _is_meta_reply(reply) or _is_canned_follow_up(reply):
            reply = ""
    except Exception as e:
        action = _fallback_action()
        if action == "follow_up":
            reply = _contextual_follow_up()
        elif action == "next_question":
            reply = _contextual_bridge()
        else:
            reply = f"感谢作答。本轮{speaker}到此结束。"
        out = _pack(action, reply)
        out["warning"] = f"模型调用异常已自动推进：{type(e).__name__}"
        out["answer_rubric"] = answer_rubric
        return _j(out)

    if action not in ("follow_up", "next_question", "end"):
        action = _fallback_action()

    if action == "end" and not is_last:
        action = "next_question" if fu >= 1 else "follow_up"
    if action == "follow_up" and fu >= 1:
        action = "end" if is_last else "next_question"
    if action == "next_question" and is_last:
        action = "end"
    if not reply or (action == "follow_up" and _is_canned_follow_up(reply)):
        if action == "follow_up":
            reply = _contextual_follow_up()
        elif action == "next_question":
            reply = _contextual_bridge()
        else:
            reply = f"感谢作答。本轮{speaker}到此结束。"

    packed = _pack(action, reply)
    packed["answer_rubric"] = answer_rubric
    return _j(packed)


@app.post("/api/ai-analysis/interview/observation")
async def api_ai_interview_observation(request: Request):
    """摄像头画面观察：优先视觉模型；失败则返回显式 placeholder，禁止伪装成已分析。"""
    import time as _time

    data = await _json_body(request)
    b64 = (data.get("image_base64") or "").strip()
    mime = (data.get("mime") or "image/jpeg").strip() or "image/jpeg"
    if not b64:
        return _j({"success": False, "error": "缺少 image_base64"}, 400)
    if "," in b64:
        header, b64 = b64.split(",", 1)
        if "image/" in header and ";" in header:
            try:
                mime = header.split(":")[1].split(";")[0].strip() or mime
            except Exception:
                pass
    try:
        raw = base64.b64decode(b64)
    except Exception:
        return _j({"success": False, "error": "image_base64 无效"}, 400)
    if len(raw) > 2_500_000:
        return _j({"success": False, "error": "图片过大"}, 400)

    ts = int(_time.time())
    clock = _time.strftime("%H:%M:%S")
    use_vision = (data.get("use_vision") is not False) and (
        (os.environ.get("INTERVIEW_OBS_VISION") or "1").strip().lower()
        not in ("0", "false", "no", "off")
    )
    note = ""
    placeholder = True
    if use_vision:
        try:
            from services.vision_client import vision_chat

            prompt = (
                "你是模拟面试/答辩的过程观察员。根据画面用一两句中文描述考生仪态："
                "是否面向镜头、坐姿、是否明显低头/遮挡脸、是否分心。"
                "不要评分、不要编造听不清的细节；看不清就说「画面不清」。"
                "只输出观察正文，不要前缀标题。"
            )
            text = vision_chat(
                [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:{mime};base64,{b64}"
                                },
                            },
                        ],
                    }
                ],
                kind="chat",
                max_tokens=120,
                temperature=0.2,
                timeout=25.0,
            )
            note = (text or "").strip()[:280]
            if note:
                placeholder = False
        except Exception as e:  # noqa: BLE001
            print(f"interview observation vision failed: {e}")

    if not note:
        note = (
            f"【占位·未做视觉分析】已截帧 {len(raw)} 字节（{clock}）。"
            "当前未调用视觉模型或调用失败；仪态分请按中性处理，勿当作已分析画面。"
    )
        placeholder = True

    return _j(
        {
            "success": True,
            "observation": {
                "text": note,
                "ts": ts,
                "bytes": len(raw),
                "placeholder": placeholder,
            },
            "placeholder": placeholder,
        }
    )


@app.post("/api/ai-analysis/interview/finish")
async def api_ai_interview_finish(request: Request):
    """生成评分报告（不要走出题逻辑）。"""
    import json

    from openai import OpenAI

    from config import DASHSCOPE_API_KEY, LLM_BASE_URL, LLM_MODEL, LLM_TEMPERATURE
    from services import analysis_history
    from vendor.ai_analysis_prompts import (
        INTERVIEW_REPORT_STYLE_DEFENSE,
        INTERVIEW_REPORT_STYLE_INTERVIEW,
        INTERVIEW_REPORT_SYSTEM,
    )
    from vendor.interview_skill_guidance import build_report_user_addon
    from vendor.openai_compat import (
        analysis_completion_kwargs,
        extract_json_object_text,
        message_text,
    )

    data = await _json_body(request)
    mode = (data.get("mode") or "interview").strip().lower()
    transcript = (data.get("transcript") or "").strip()
    questions = data.get("questions") or []
    dialogue = data.get("dialogue") or []
    observations = data.get("observations") or []
    if not isinstance(observations, list):
        observations = []
    obs_lines = []
    for o in observations[:40]:
        if isinstance(o, dict):
            t = (o.get("text") or o.get("observation") or "").strip()
            if t:
                obs_lines.append(f"- {t}")
        elif isinstance(o, str) and o.strip():
            obs_lines.append(f"- {o.strip()}")

    def _q_line(q) -> str:
        if isinstance(q, dict):
            return (q.get("text") or q.get("question") or "").strip()
        return str(q or "").strip()

    q_lines = []
    for i, q in enumerate(questions):
        t = _q_line(q)
        if not t:
            continue
        if "用户要求我作为" in t or ("生成" in t and "面试题" in t and len(t) < 120):
            continue
        q_lines.append(f"{len(q_lines)+1}. {t}")
    if not transcript and dialogue:
        transcript = "\n".join(
            f"{'考生' if d.get('role')=='user' else '面试官'}: {d.get('content','')}"
            for d in dialogue
        )

    label = "答辩" if mode == "defense" else "面试"
    style = (
        INTERVIEW_REPORT_STYLE_DEFENSE
        if mode == "defense"
        else INTERVIEW_REPORT_STYLE_INTERVIEW
    )
    rubric = build_report_user_addon(
        mode="defense" if mode == "defense" else "interview"
    )
    user_payload = (
        f"场次类型：模拟{label}\n"
        f"{style}\n\n"
        f"{rubric}\n"
        f"## 题目\n"
        + ("\n".join(q_lines) if q_lines else "（未提供题目列表）")
        + f"\n\n## 对话记录\n{transcript or '（无）'}"
    )
    if obs_lines:
        user_payload += "\n\n## 过程观察（摄像头）\n" + "\n".join(obs_lines)
    user_payload += (
        "\n\n请输出评分 JSON（含 report_md）。report_md 必须是完整中文复盘文章，"
        "禁止再次出题，禁止复述出题规则。"
    )

    key = (DASHSCOPE_API_KEY or "").strip()
    if not key:
        return _j({"ok": False, "success": False, "error": "未配置大模型 Key"}, 500)
    try:
        client = OpenAI(api_key=key, base_url=LLM_BASE_URL, timeout=max(180, 300))
        try:
            from vendor.openai_compat import instrument_openai_client

            instrument_openai_client(client, source="interview_report")
        except Exception:
            pass
        kw = analysis_completion_kwargs(LLM_TEMPERATURE)
        resp = client.chat.completions.create(
            model=LLM_MODEL,
            messages=[
                {"role": "system", "content": INTERVIEW_REPORT_SYSTEM},
                {"role": "user", "content": user_payload[:28000]},
            ],
            max_tokens=4500,
            **kw,
        )
        raw = message_text(resp.choices[0].message, allow_reasoning_fallback=False)
        if not extract_json_object_text(raw or ""):
            reasoning = getattr(resp.choices[0].message, "reasoning_content", None) or ""
            raw = (
                extract_json_object_text(str(reasoning))
                or message_text(resp.choices[0].message, allow_reasoning_fallback=True)
            )
        blob = extract_json_object_text(raw or "") or raw
        obj = {}
        try:
            parsed = json.loads(blob) if blob else {}
            if isinstance(parsed, dict):
                obj = parsed
        except Exception:
            obj = {}

        report = ""
        scores = None
        if obj:
            report = str(obj.get("report_md") or "").strip()
            title = str(obj.get("title") or "").strip()
            if title and report and not report.lstrip().startswith("#"):
                report = f"# {title}\n\n{report}"
            overall = obj.get("overall_score")
            dims = obj.get("dimension_scores")
            if isinstance(dims, dict) or overall is not None:
                scores = {"overall": overall, "dimensions": dims if isinstance(dims, dict) else {}}
        if not report:
            # 兜底：若模型直接给了 markdown
            report = (raw or "").strip()
        # 拒收「又出了一堆面试题」当报告（双通道启发式，见 interview_quality）
        from services.interview_quality import is_dirty_report

        dirty, dirty_why = is_dirty_report(report)
        if dirty:
            raise RuntimeError(
                f"模型未返回有效评分报告（{dirty_why or 'dirty'}），请重试结束并评分"
            )

        rid = analysis_history.insert_report(
            user_id=request.session.get("user_id"),
            kind="interview",
            title=f"{label}评分报告",
            input_excerpt=(transcript or "")[:500],
            report_md=report,
            meta={"mode": mode, "subtype": "finish", "obs_count": len(obs_lines)},
            scores=scores,
        )
        return _j(
            {
                "ok": True,
                "success": True,
                "report_md": report,
                "report_id": rid,
                "scores": scores,
            }
        )
    except Exception as e:
        traceback.print_exc()
        return _j({"ok": False, "success": False, "error": str(e)}, 500)


@app.post("/api/ai-analysis/interview/export")
async def api_ai_interview_export(request: Request):
    """把面试/答辩评分报告导出为 Word（写入用户 downloads）。"""
    uid = request.session.get("user_id")
    if not uid:
        return _auth_required_json()
    from config import user_download_dir
    from services import analysis_history
    from tools.md_docx import markdown_to_docx_bytes

    data = await _json_body(request)
    report_md = str((data or {}).get("report_md") or "").strip()
    rid = str((data or {}).get("report_id") or "").strip()
    mode = str((data or {}).get("mode") or "interview").strip().lower()
    if not report_md and rid:
        rep = analysis_history.get_report(rid, user_id=uid)
        if not rep:
            return _j({"ok": False, "success": False, "error": "报告不存在"}, 404)
        report_md = str(rep.get("report_md") or "").strip()
        mode = str((rep.get("meta") or {}).get("mode") or mode)
    if not report_md:
        return _j({"ok": False, "success": False, "error": "缺少报告内容"}, 400)
    # 拒收出题腔 / 脏报告
    from services.interview_quality import is_dirty_report

    dirty, dirty_why = is_dirty_report(report_md)
    if dirty:
        return _j(
            {
                "ok": False,
                "success": False,
                "error": "内容不是评分报告",
                "reason": dirty_why or "dirty",
            },
            400,
        )

    label = "答辩评分" if mode == "defense" else "面试评分"
    stem = f"{label}_{time.strftime('%Y%m%d_%H%M%S')}"
    try:
        raw = markdown_to_docx_bytes(report_md, title=label)
    except Exception as e:
        return _j({"ok": False, "success": False, "error": f"导出失败：{e}"}, 500)
    out_dir = user_download_dir(int(uid))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"{stem}.docx"
    path.write_bytes(raw)
    rel = f"workspace/downloads/{path.name}"
    return _j(
        {
            "ok": True,
            "success": True,
            "path": rel,
            "name": path.name,
            "url": f"/api/download/{quote(path.name)}",
            "message": f"已导出 {path.name}",
        }
    )


@app.exception_handler(StarletteHTTPException)
async def _on_http_exception(request: Request, exc: StarletteHTTPException):
    path = request.url.path or ""
    if exc.status_code == 404 and path.startswith("/api/"):
        return _j({"ok": False, "success": False, "error": f"接口不存在: {path}"}, 404)
    if exc.status_code == 405 and path.startswith("/api/"):
        return _j(
            {
                "ok": False,
                "success": False,
                "error": f"请求方法不允许: {request.method} {path}",
            },
            405,
        )
    if exc.status_code == 404 and not path.startswith("/static/"):
        if not _logged_in(request):
            nxt = path if path != "/" else "/"
            return RedirectResponse(url=f"/login?next={quote(nxt)}", status_code=302)
        return RedirectResponse(url="/", status_code=302)
    if exc.status_code == 500 and path.startswith("/api/"):
        traceback.print_exc()
        detail = str(exc.detail or "")
        return _j(
            {
                "ok": False,
                "success": False,
                "error": "服务器内部错误，请稍后重试或查看服务日志",
                "detail": (detail[:300] if detail else None),
            },
            500,
        )
    raise exc


@app.exception_handler(Exception)
async def _on_any_exception(request: Request, exc: Exception):
    path = request.url.path or ""
    if isinstance(exc, StarletteHTTPException):
        raise exc
    traceback.print_exc()
    if path.startswith("/api/"):
        return _j(
            {
                "ok": False,
                "success": False,
                "error": str(exc) or "服务器异常",
            },
            500,
        )
    return Response(
        content="<!doctype html><meta charset=utf-8><title>错误</title>"
        "<p>服务器内部错误，请稍后重试。</p>",
        status_code=500,
        media_type="text/html; charset=utf-8",
    )


def main():
    try:
        auth_bridge.bootstrap_auth_db()
        print("auth: users table ready")
    except Exception as e:
        print(f"auth bootstrap warning: {e}")
    try:
        from services import local_community

        local_community.init_db()
        print("community: posts table ready")
    except Exception as e:
        print(f"community bootstrap warning: {e}")
    try:
        from services.migrate_isolation import run_isolation_migration

        mig = run_isolation_migration()
        if mig.get("skipped"):
            print("isolation migrate: already done")
        else:
            print(
                "isolation migrate:",
                f"radar_fixed={mig.get('radar_fixed')}",
                f"owners={mig.get('owners')}",
            )
    except Exception as e:
        print(f"isolation migrate warning: {e}")
    print(f"{AGENT_NAME} v{AGENT_VERSION}")
    print(f"http://{HOST}:{PORT}  tools={len(registry.list_specs())}")
    import uvicorn
    # server_header=False：不返回 `server: uvicorn`，避免对外暴露服务端技术栈
    uvicorn.run("asgi:app", host=HOST, port=PORT, reload=False, server_header=False)


if __name__ == "__main__":
    main()


# ══════════════════════════════════════════════════════════════════════════
# 安全响应头（P0-4）—— 故意放在文件最后注册：Starlette 后注册的中间件位于最外层，
# 这样 413 / 429 / 302 等「提前返回」的响应也会带上 CSP / X-Frame-Options 等头，
# 否则这些错误响应会绕过本中间件。
# ══════════════════════════════════════════════════════════════════════════
from config import (  # noqa: E402
    COOKIE_SECURE,
    CSP_NONCE,
    CSP_POLICY,
    CSRF_ENABLED,
    HSTS_ENABLED,
    HSTS_MAX_AGE,
    REQUEST_ID_ENABLED,
    SECURITY_HEADERS,
    SERVER_HEADER,
)
from core.observability import RequestIDMiddleware  # noqa: E402
from core.security import (  # noqa: E402
    DEFAULT_CSP,
    CsrfMiddleware,
    SecurityHeadersMiddleware,
)

# 请求 ID：注册在 SecurityHeaders 之内、其余中间件之外 ——
# 这样 413/429/302 等提前返回的响应同样带上 X-Request-ID，可全链路串联。
app.add_middleware(RequestIDMiddleware, enabled=REQUEST_ID_ENABLED)

# CSRF：下发令牌 Cookie + 校验会话写操作（注册在安全头之内）
app.add_middleware(CsrfMiddleware, enabled=CSRF_ENABLED, cookie_secure=COOKIE_SECURE)

app.add_middleware(
    SecurityHeadersMiddleware,
    csp=CSP_POLICY or DEFAULT_CSP,
    hsts=HSTS_ENABLED,
    hsts_max_age=HSTS_MAX_AGE,
    server_name=SERVER_HEADER,
    enabled=SECURITY_HEADERS,
    use_nonce=CSP_NONCE,
)

# GZip：默认**不开**压缩时，index.html 有 236KB，弱网实测要 1.7~3.2s 才下完；
# 压完约 57KB（24%），是首屏最划算的一笔。加在最外层，覆盖静态页与全部 API。
# 注意：Starlette 的 GZipMiddleware 已把 text/event-stream 列入不压缩名单，
# 聊天流式接口 /api/chat/stream 不受影响；**不要**自己手写压缩中间件而漏掉这条。
#
# /static/ 必须跳过 GZip：StaticFiles/FileResponse 走 http.response.pathsend，
# 与 GZipMiddleware 叠用会出现「有 Content-Length、正文 0 字节」——logo/CSS/JS
# 全部裂图，csrf-shim.js 加载失败后又表现为「CSRF 校验失败」。
class _StaticSafeGZipMiddleware:
    """跳过静态资源与二进制下载：GZip + StreamingResponse/pathsend 会截断正文。"""

    _SKIP_PREFIXES = (
        "/static/",
        "/api/download/",
        "/api/dataset/scrape-clean/file/",
        "/api/community/posts/",
        "/api/community/replies/",
    )

    def __init__(self, app, minimum_size: int = 1024):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=minimum_size)

    def _skip(self, path: str) -> bool:
        if path.startswith("/static/") or path.startswith("/api/download/"):
            return True
        if path.startswith("/api/dataset/scrape-clean/file/"):
            return True
        # 社区附件下载：.../download
        if path.startswith("/api/community/") and path.endswith("/download"):
            return True
        return False

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and self._skip(scope.get("path") or ""):
            return await self.app(scope, receive, send)
        return await self.gzip(scope, receive, send)


app.add_middleware(_StaticSafeGZipMiddleware, minimum_size=1024)


class _ForceStaticBodyMiddleware:
    """关掉 /static/ 的 pathsend，强制走响应体。

    部分中间件（历史 BaseHTTPMiddleware / Session 栈）会丢掉 pathsend，
    表现为静态资源 Content-Length 正确但正文 0 字节。
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and (scope.get("path") or "").startswith(
            "/static/"
        ):
            ext = dict(scope.get("extensions") or {})
            if "http.response.pathsend" in ext:
                ext = {k: v for k, v in ext.items() if k != "http.response.pathsend"}
                scope = dict(scope)
                scope["extensions"] = ext
        return await self.app(scope, receive, send)


app.add_middleware(_ForceStaticBodyMiddleware)


# ══════════════════════════════════════════════════════════════════════════
# 路由模块装配（阶段 3 · 拆分主文件）
# 已拆出：system —— 健康检查 / 运维指标 / 合规页面 / 登录防护视图
# 拆分路线与下一步见 docs/refactor-plan.md
# ══════════════════════════════════════════════════════════════════════════
from routers import admin_router, learning_router, system_router  # noqa: E402

app.include_router(system_router)
app.include_router(admin_router)
app.include_router(learning_router)
