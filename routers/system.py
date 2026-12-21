# -*- coding: utf-8 -*-
"""系统域路由：健康检查 / 运维指标 / 合规页面 / 登录防护视图。

拆分自 `app.py`（阶段 3 · 工程化提升）。这是第一批被拆出的路由，
选择理由：内聚度高、依赖少、测试覆盖完整（tests/test_stage1_baseline.py）。
"""
from __future__ import annotations

import os
import time

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

router = APIRouter(tags=["system"])


# ── 健康检查 ────────────────────────────────────────────────────────
@router.get("/api/health")
async def health(request: Request):
    """公网健康检查：**只返回最少信息**，不泄露路径 / 依赖 / 工具数等内部细节。

    详版信息移到 `/api/health/detail`（需登录或令牌）。
    """
    from app import AGENT_VERSION, _j

    return _j({"ok": True, "version": AGENT_VERSION, "time": int(time.time())})


@router.get("/api/health/detail")
async def health_detail(request: Request):
    """详版健康信息，需登录（或提供 METRICS_TOKEN）。"""
    from app import AGENT_NAME, AGENT_VERSION, WORKSPACE, _auth_required_json, _j, _logged_in
    from config import HEALTH_DETAIL_PUBLIC, METRICS_TOKEN

    if not HEALTH_DETAIL_PUBLIC:
        tok = METRICS_TOKEN
        supplied = ""
        authz = request.headers.get("authorization") or ""
        if authz.lower().startswith("bearer "):
            supplied = authz[7:].strip()
        supplied = supplied or (request.query_params.get("token") or "")
        if not (_logged_in(request) or (tok and supplied == tok)):
            return _auth_required_json()

    auth_ok = False
    auth_err = None
    try:
        from services import auth_bridge

        auth_bridge.bootstrap_auth_db()
        auth_ok = True
    except Exception as e:
        auth_err = str(e)

    cp437_ok = False
    cp437_err = None
    try:
        import codecs

        import _boot_codecs

        _boot_codecs.install()
        codecs.lookup("cp437")
        b"x".decode("cp437")
        cp437_ok = True
    except Exception as e:
        cp437_err = str(e)

    from tools import registry

    return _j(
        {
            "ok": True,
            "agent": AGENT_NAME,
            "version": AGENT_VERSION,
            "tools": len(registry.list_specs()),
            "auth_db": auth_ok,
            "auth_error": auth_err,
            "cp437_ok": cp437_ok,
            "cp437_error": cp437_err,
            "workspace": str(WORKSPACE),
            "pid": os.getpid(),
        }
    )


# ── 运维指标 ────────────────────────────────────────────────────────
@router.get("/api/metrics")
async def metrics_endpoint(request: Request):
    """运维指标（Prometheus 文本格式）。

    安全：必须带 `Authorization: Bearer <AGENT_METRICS_TOKEN>` 或 `?token=<...>`；
    未配置令牌时返回 404（视为端点不存在）。
    """
    from app import _j
    from config import METRICS_ENABLED, METRICS_TOKEN

    if not METRICS_ENABLED or not METRICS_TOKEN:
        return _j({"ok": False, "error": "未开放"}, 404)
    supplied = ""
    authz = request.headers.get("authorization") or ""
    if authz.lower().startswith("bearer "):
        supplied = authz[7:].strip()
    supplied = supplied or (request.query_params.get("token") or "")
    if supplied != METRICS_TOKEN:
        return _j({"ok": False, "error": "未授权"}, 401)

    from core.observability import METRICS

    if (request.query_params.get("format") or "").lower() == "json":
        return _j(METRICS.snapshot())
    return PlainTextResponse(METRICS.prometheus(), media_type="text/plain; version=0.0.4")


@router.get("/api/admin/login-guard-legacy")
async def admin_login_guard_legacy(request: Request):
    """兼容旧路径：转发到管理员鉴权版（需 AGENT_ADMIN_EMAILS）。"""
    from services.admin_gate import require_admin
    from app import _j, _auth_required_json
    from config import LOGIN_LOCK_SECONDS, LOGIN_MAX_FAILS
    from services import login_guard

    err = require_admin(request)
    if err:
        if int(err.get("status") or 403) == 401:
            return _auth_required_json()
        return _j({"ok": False, "error": err.get("error")}, int(err.get("status") or 403))
    return _j(
        {
            "ok": True,
            "threshold": LOGIN_MAX_FAILS,
            "lock_seconds": LOGIN_LOCK_SECONDS,
            "accounts": login_guard.stats(),
        }
    )


# ── 合规页面 ────────────────────────────────────────────────────────
@router.get("/privacy")
async def privacy_page(request: Request):
    """隐私政策（合规材料，公开可访问）。"""
    from app import _html_page

    return _html_page("privacy.html")


@router.get("/terms")
async def terms_page(request: Request):
    """用户协议（合规材料，公开可访问）。"""
    from app import _html_page

    return _html_page("terms.html")
