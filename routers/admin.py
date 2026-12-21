# -*- coding: utf-8 -*-
"""管理后台 API：/api/admin/*（需 AGENT_ADMIN_EMAILS）。"""
from __future__ import annotations

import time
from typing import Any, Optional

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse

router = APIRouter(tags=["admin"])


def _j(data: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status)


def _deny(err: dict) -> JSONResponse:
    return _j({"ok": False, "error": err.get("error") or "拒绝"}, int(err.get("status") or 403))


def _guard(request: Request) -> Optional[JSONResponse]:
    from services.admin_gate import require_admin

    err = require_admin(request)
    if err:
        return _deny(err)
    return None


def _audit(request: Request, event_type: str, **kwargs: Any) -> None:
    try:
        from services import activity_log

        activity_log.record_from_request(request, event_type, **kwargs)
    except Exception:
        pass


@router.get("/admin")
async def admin_page(request: Request):
    """管理后台页：公开可打开；页内用独立管理员账号登录，业务账号勿共用。"""
    from app import _html_page

    return _html_page("admin.html")


@router.get("/api/admin/overview")
async def admin_overview(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import local_auth, local_community, usage_meter
    from services.kb_iterate import list_feedback

    try:
        local_community.init_db()
    except Exception:
        pass
    now = int(time.time())
    week_ago = now - 7 * 86400
    today = usage_meter._day_str(now)
    users_total = local_auth.count_users()
    users_week = local_auth.count_users_since(week_ago)
    tok_today = usage_meter.sum_tokens(day=today)
    tok_week = usage_meter.sum_tokens(days=7)
    posts = local_community.count_posts(include_hidden=True)
    posts_visible = local_community.count_posts(include_hidden=False)
    posts_hidden = local_community.count_hidden_posts()
    reports = local_community.count_reports()
    reported_posts = local_community.count_reported_posts()
    fb = list_feedback(limit=500)
    items = fb.get("items") or []
    useful = sum(1 for x in items if x.get("useful"))
    useless = sum(1 for x in items if not x.get("useful"))

    usage_daily = list(reversed(usage_meter.daily_totals(limit=14)))
    usage_top = usage_meter.by_user(day=today, limit=8)
    for r in usage_top:
        uid = r.get("user_id")
        if uid is None:
            r["username"] = "(系统/未知)"
            r["email"] = ""
            continue
        try:
            u = local_auth.get_user_by_id(int(uid))
            if u:
                pub = local_auth.row_to_public(u)
                r["username"] = pub.get("username") or ""
                r["email"] = pub.get("email") or ""
            else:
                r["username"] = ""
                r["email"] = ""
        except Exception:
            r["username"] = ""
            r["email"] = ""
    try:
        active_7d = usage_meter.active_users(days=7)
    except Exception:
        active_7d = 0
    try:
        by_source = usage_meter.by_source(days=7, limit=8)
    except Exception:
        by_source = []
    try:
        from services import activity_log

        agent_tasks = activity_log.agent_task_type_stats(days=7, limit=20)
    except Exception:
        agent_tasks = {"ok": False, "days": 7, "total": 0, "items": []}

    return _j(
        {
            "ok": True,
            "users_total": users_total,
            "users_7d": users_week,
            "active_users_7d": active_7d,
            "tokens_today": tok_today.get("total_tokens") or 0,
            "calls_today": tok_today.get("calls") or 0,
            "tokens_7d": tok_week.get("total_tokens") or 0,
            "calls_7d": tok_week.get("calls") or 0,
            "community_posts": posts,
            "community_posts_visible": posts_visible,
            "community_posts_hidden": posts_hidden,
            "community_reports": reports,
            "community_reported_posts": reported_posts,
            "feedback_useful": useful,
            "feedback_useless": useless,
            "feedback_sampled": len(items),
            "usage_daily": usage_daily,
            "usage_top_users": usage_top,
            "usage_by_source": by_source,
            "agent_task_types": agent_tasks,
            "alerts": {
                "reports_pending": reported_posts,
                "hidden_posts": posts_hidden,
            },
        }
    )


@router.get("/api/admin/users")
async def admin_users(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import local_auth

    q = (request.query_params.get("q") or "").strip()
    try:
        page = max(1, int(request.query_params.get("page") or 1))
    except ValueError:
        page = 1
    try:
        limit = max(1, min(int(request.query_params.get("limit") or 50), 200))
    except ValueError:
        limit = 50
    items, total = local_auth.list_users(q=q, offset=(page - 1) * limit, limit=limit)
    return _j({"ok": True, "items": items, "total": total, "page": page, "limit": limit})


@router.get("/api/admin/usage/daily")
async def admin_usage_daily(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import usage_meter

    day_from = (request.query_params.get("from") or "").strip()
    day_to = (request.query_params.get("to") or "").strip()
    try:
        limit = int(request.query_params.get("limit") or 90)
    except ValueError:
        limit = 90
    return _j(
        {
            "ok": True,
            "today": usage_meter._day_str(),
            "items": usage_meter.daily_totals(
                day_from=day_from, day_to=day_to, limit=limit
            ),
        }
    )


@router.get("/api/admin/usage/by-user")
async def admin_usage_by_user(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import local_auth, usage_meter

    day = (request.query_params.get("day") or "").strip()
    try:
        limit = int(request.query_params.get("limit") or 50)
    except ValueError:
        limit = 50
    rows = usage_meter.by_user(day=day, limit=limit)
    for r in rows:
        uid = r.get("user_id")
        if uid is None:
            r["username"] = "(系统/未知)"
            r["email"] = ""
            continue
        u = local_auth.get_user_by_id(int(uid))
        if u:
            pub = local_auth.row_to_public(u)
            r["username"] = pub.get("username") or ""
            r["email"] = pub.get("email") or ""
        else:
            r["username"] = f"user_{uid}"
            r["email"] = ""
    return _j({"ok": True, "items": rows, "day": day or usage_meter._day_str()})


@router.get("/api/admin/activity/events")
async def admin_activity_events(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import activity_log, local_auth

    day_from = (request.query_params.get("from") or "").strip()
    day_to = (request.query_params.get("to") or "").strip()
    event_type = (request.query_params.get("type") or "").strip()
    uid_raw = (request.query_params.get("user_id") or "").strip()
    uid = None
    if uid_raw:
        try:
            uid = int(uid_raw)
        except ValueError:
            return _j({"ok": False, "error": "user_id 无效"}, 400)
    try:
        page = max(1, int(request.query_params.get("page") or 1))
    except ValueError:
        page = 1
    try:
        limit = max(1, min(int(request.query_params.get("limit") or 50), 200))
    except ValueError:
        limit = 50
    items, total = activity_log.list_events(
        day_from=day_from,
        day_to=day_to,
        event_type=event_type,
        user_id=uid,
        limit=limit,
        offset=(page - 1) * limit,
    )
    for it in items:
        u = None
        if it.get("user_id") is not None:
            try:
                u = local_auth.get_user_by_id(int(it["user_id"]))
            except Exception:
                u = None
        if u:
            pub = local_auth.row_to_public(u)
            it["username"] = pub.get("username") or ""
            it["email"] = pub.get("email") or ""
        else:
            it["username"] = ""
            it["email"] = ""
    return _j(
        {
            "ok": True,
            "items": items,
            "total": total,
            "page": page,
            "limit": limit,
            "event_types": activity_log.event_type_options(),
        }
    )


@router.get("/api/admin/wiki/overview")
async def admin_wiki_overview(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import admin_wiki_entries

    try:
        return _j(admin_wiki_entries.overview())
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 500)


@router.post("/api/admin/wiki/cap-prune")
async def admin_wiki_cap_prune(request: Request):
    """项目跟踪 / 动态前沿超量淘汰（按点击+时间保留分）。"""
    import asyncio

    denied = _guard(request)
    if denied:
        return denied
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    dry = bool(body.get("dry_run"))
    max_keep = body.get("max_keep")
    try:
        cap = int(max_keep) if max_keep is not None else None
    except (TypeError, ValueError):
        cap = None
    from services.ai_wiki_cap import prune_tracked_sections

    out = await asyncio.to_thread(prune_tracked_sections, max_keep=cap, dry_run=dry)
    _audit(
        request,
        "admin.wiki.cap_prune",
        meta={
            "dry_run": dry,
            "cap": out.get("cap"),
            "removed_total": out.get("removed_total"),
        },
    )
    return _j(out)


@router.get("/api/admin/wiki/entry")
async def admin_wiki_get(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import admin_wiki_entries

    path = (request.query_params.get("path") or "").strip()
    try:
        return _j(admin_wiki_entries.get_entry(path=path))
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)


@router.get("/api/admin/wiki/entries")
async def admin_wiki_list(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import admin_wiki_entries

    section = (request.query_params.get("section") or "code").strip().lower()
    try:
        return _j(admin_wiki_entries.list_entries(section=section))
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)


@router.post("/api/admin/wiki/entries")
async def admin_wiki_create(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import admin_wiki_entries

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    try:
        out = admin_wiki_entries.create_entry(
            section=str(body.get("section") or "code"),
            title=str(body.get("title") or ""),
            body=str(body.get("body") or ""),
            category=str(body.get("category") or ""),
        )
        _audit(
            request,
            "admin.wiki.mutate",
            resource_type="wiki",
            resource_id=str(out.get("path") or ""),
            meta={"action": "create", "section": out.get("section")},
        )
        return _j(out)
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 500)


@router.put("/api/admin/wiki/entries")
async def admin_wiki_update(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import admin_wiki_entries

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    try:
        out = admin_wiki_entries.update_entry(
            path=str(body.get("path") or ""),
            title=str(body.get("title") or ""),
            body=str(body.get("body") or ""),
            category=str(body.get("category") or ""),
        )
        _audit(
            request,
            "admin.wiki.mutate",
            resource_type="wiki",
            resource_id=str(out.get("path") or ""),
            meta={"action": "update"},
        )
        return _j(out)
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 500)


@router.post("/api/admin/wiki/upload")
async def admin_wiki_upload(
    request: Request,
    file: UploadFile = File(...),
    section: str = Form("code"),
    title: str = Form(""),
    category: str = Form(""),
):
    denied = _guard(request)
    if denied:
        return denied
    from services import admin_wiki_entries

    try:
        raw = await file.read()
        out = admin_wiki_entries.create_entry_from_upload(
            section=(section or "code").strip().lower(),
            filename=file.filename or "upload.md",
            raw_bytes=raw,
            title=title or "",
            category=category or "",
        )
        _audit(
            request,
            "admin.wiki.mutate",
            resource_type="wiki",
            resource_id=str(out.get("path") or ""),
            meta={"action": "upload", "filename": file.filename or ""},
        )
        return _j(out)
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)
    except Exception as e:
        return _j({"ok": False, "error": str(e)}, 500)


@router.delete("/api/admin/wiki/entries")
async def admin_wiki_delete(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import admin_wiki_entries

    try:
        body = await request.json()
    except Exception:
        body = {}
    path = ""
    if isinstance(body, dict):
        path = str(body.get("path") or "")
    path = path or (request.query_params.get("path") or "")
    try:
        out = admin_wiki_entries.delete_entry(path=path)
        _audit(
            request,
            "admin.wiki.mutate",
            resource_type="wiki",
            resource_id=path,
            meta={"action": "delete"},
        )
        return _j(out)
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 400)


@router.get("/api/admin/community/posts")
async def admin_community_posts(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import local_community

    try:
        page = max(1, int(request.query_params.get("page") or 1))
    except ValueError:
        page = 1
    try:
        limit = max(1, min(int(request.query_params.get("limit") or 20), 100))
    except ValueError:
        limit = 20
    kw = (request.query_params.get("q") or "").strip()
    status = (request.query_params.get("status") or "all").strip().lower()
    post_type = (request.query_params.get("type") or "all").strip().lower()
    reported = (request.query_params.get("reported") or "").strip() in (
        "1", "true", "yes", "on",
    )
    items, total = local_community.list_posts_admin(
        keyword=kw or None,
        page=page,
        page_size=limit,
        include_hidden=status != "visible",
        hidden_only=status == "hidden",
        reported_only=reported,
        post_type=None if post_type in ("", "all") else post_type,
    )
    return _j(
        {
            "ok": True,
            "items": items,
            "total": total,
            "page": page,
            "limit": limit,
            "filters": {
                "status": status,
                "type": post_type,
                "reported": reported,
                "q": kw,
            },
        }
    )


@router.get("/api/admin/community/reports")
async def admin_community_reports(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import local_community

    try:
        page = max(1, int(request.query_params.get("page") or 1))
    except ValueError:
        page = 1
    try:
        limit = max(1, min(int(request.query_params.get("limit") or 50), 200))
    except ValueError:
        limit = 50
    items, total = local_community.list_reports(page=page, page_size=limit)
    return _j({"ok": True, "items": items, "total": total, "page": page, "limit": limit})


@router.post("/api/admin/community/posts/{post_id}/hide")
async def admin_hide_post(request: Request, post_id: int):
    denied = _guard(request)
    if denied:
        return denied
    from services import local_community

    try:
        out = local_community.hide_post(post_id, admin=True)
        _audit(
            request,
            "admin.community.moderate",
            resource_type="post",
            resource_id=str(post_id),
            meta={"action": "hide"},
        )
        return _j(out)
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 404)


@router.post("/api/admin/community/posts/{post_id}/unhide")
async def admin_unhide_post(request: Request, post_id: int):
    denied = _guard(request)
    if denied:
        return denied
    from services import local_community

    try:
        out = local_community.unhide_post(post_id)
        _audit(
            request,
            "admin.community.moderate",
            resource_type="post",
            resource_id=str(post_id),
            meta={"action": "unhide"},
        )
        return _j(out)
    except ValueError as e:
        return _j({"ok": False, "error": str(e)}, 404)


@router.delete("/api/admin/community/posts/{post_id}")
async def admin_delete_post(request: Request, post_id: int):
    denied = _guard(request)
    if denied:
        return denied
    from services import local_community

    ok = local_community.admin_delete_post(post_id)
    if not ok:
        return _j({"ok": False, "error": "帖子不存在或删除失败"}, 404)
    _audit(
        request,
        "admin.community.moderate",
        resource_type="post",
        resource_id=str(post_id),
        meta={"action": "delete"},
    )
    return _j({"ok": True, "deleted": post_id})


@router.get("/api/admin/feedback")
async def admin_feedback(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services.kb_iterate import list_feedback

    try:
        limit = max(1, min(int(request.query_params.get("limit") or 100), 500))
    except ValueError:
        limit = 100
    return _j(list_feedback(limit=limit))


@router.get("/api/admin/login-guard")
async def admin_login_guard(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from config import LOGIN_LOCK_SECONDS, LOGIN_MAX_FAILS
    from services import login_guard

    return _j(
        {
            "ok": True,
            "threshold": LOGIN_MAX_FAILS,
            "lock_seconds": LOGIN_LOCK_SECONDS,
            "accounts": login_guard.stats(),
        }
    )


@router.post("/api/admin/login-guard/unlock")
async def admin_login_unlock(request: Request):
    denied = _guard(request)
    if denied:
        return denied
    from services import login_guard

    try:
        body = await request.json()
    except Exception:
        body = {}
    email = ""
    if isinstance(body, dict):
        email = str(body.get("email") or "").strip().lower()
    if not email:
        return _j({"ok": False, "error": "请提供完整邮箱"}, 400)
    ok = login_guard.unlock(email)
    _audit(
        request,
        "admin.login.unlock",
        resource_type="account",
        resource_id=email,
        meta={"unlocked": bool(ok)},
    )
    return _j({"ok": True, "unlocked": ok, "email": email})
