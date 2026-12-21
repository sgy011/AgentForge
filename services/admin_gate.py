# -*- coding: utf-8 -*-
"""管理员鉴权：AGENT_ADMIN_EMAILS 邮箱白名单。

会话分槽（同一 Cookie 内互不顶号）：
- 业务：user_id / user_email / user_name …
- 管理：admin_id / admin_email / admin_name …
"""
from __future__ import annotations

import os
from typing import Any, FrozenSet, Optional, Set

from starlette.requests import Request

_ADMIN_KEYS = ("admin_id", "admin_email", "admin_name")
_USER_KEYS = ("user_id", "user_email", "user_name", "user_avatar")


def admin_emails() -> FrozenSet[str]:
    raw = (os.getenv("AGENT_ADMIN_EMAILS") or "").strip()
    if not raw:
        try:
            from config import ADMIN_EMAILS

            raw = ADMIN_EMAILS or ""
        except Exception:
            raw = ""
    out: Set[str] = set()
    for part in str(raw).replace(";", ",").split(","):
        e = part.strip().lower()
        if e and "@" in e:
            out.add(e)
    return frozenset(out)


def email_is_admin(email: Optional[str]) -> bool:
    e = (email or "").strip().lower()
    if not e:
        return False
    return e in admin_emails()


def clear_admin_session(request: Request) -> None:
    for k in _ADMIN_KEYS:
        request.session.pop(k, None)


def clear_user_session(request: Request) -> None:
    for k in _USER_KEYS:
        request.session.pop(k, None)


def set_admin_session(
    request: Request, *, user_id: int, email: str, username: str = ""
) -> None:
    request.session["admin_id"] = int(user_id)
    request.session["admin_email"] = (email or "").strip().lower()
    request.session["admin_name"] = (username or "").strip()


def admin_session_active(request: Request) -> bool:
    """独立管理槽是否已登录。"""
    if not request.session.get("admin_id"):
        return False
    return email_is_admin(request.session.get("admin_email"))


def is_admin(request: Request) -> bool:
    """管理后台鉴权：优先管理槽；兼容仅用业务槽登录的管理员账号。"""
    if admin_session_active(request):
        return True
    email = (request.session.get("user_email") or "").strip().lower()
    if not email or not request.session.get("user_id"):
        return False
    return email_is_admin(email)


def require_admin(request: Request) -> Optional[dict]:
    """通过返回 None；否则返回可直接 JSON 响应的错误 dict（含 status）。"""
    if admin_session_active(request):
        return None
    if not request.session.get("user_id"):
        return {"ok": False, "error": "请先登录管理员账号", "status": 401}
    if not is_admin(request):
        return {"ok": False, "error": "需要管理员权限", "status": 403}
    return None


def admin_public_flags(request: Request) -> dict[str, Any]:
    return {
        "is_admin": is_admin(request),
        "admin_logged_in": admin_session_active(request),
        "admin_email": (request.session.get("admin_email") or "")
        if admin_session_active(request)
        else "",
    }
