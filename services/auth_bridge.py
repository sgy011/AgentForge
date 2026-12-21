# -*- coding: utf-8 -*-
"""Agent 本地认证桥接（SQLite，无外部项目依赖）。"""
from __future__ import annotations

import re
from typing import Any, Dict, Optional, Tuple

from services import local_auth


def _password_ok(password: str) -> bool:
    s = password or ""
    if len(s) < 8:
        return False
    return any(c.isalpha() for c in s) and any(c.isdigit() for c in s)


def bootstrap_auth_db() -> None:
    local_auth.init_auth_db()
    local_auth.ensure_admin_account()
    local_auth.seed_default_user()


def verify_login(email: str, password: str) -> Tuple[bool, Optional[int], str]:
    return local_auth.verify_login(email, password)


def register_user(
    username: str, email: str, password: str
) -> Tuple[bool, Optional[int], str]:
    name = (username or "").strip()
    mail = (email or "").strip().lower()
    pwd = password or ""
    if not name:
        return False, None, "请输入账号名"
    if len(name) > 40:
        return False, None, "账号名过长"
    if not mail or "@" not in mail:
        return False, None, "请输入有效邮箱"
    if not mail.endswith("@qq.com"):
        return False, None, "仅支持 QQ 邮箱（@qq.com）"
    if not re.match(r"^[^@\s]+@qq\.com$", mail):
        return False, None, "请输入有效的 QQ 邮箱"
    if not _password_ok(pwd):
        return False, None, "密码至少 8 位，且必须包含英文字母与数字"
    if local_auth.get_user_by_email(mail):
        return False, None, "该邮箱已注册，请直接登录"
    try:
        uid = local_auth.create_user(name, mail, pwd)
    except Exception as e:
        msg = str(e)
        if "UNIQUE" in msg.upper() or "unique" in msg.lower():
            return False, None, "该邮箱已注册，请直接登录"
        return False, None, f"注册失败：{e}"
    return True, int(uid), ""


def get_user_public(uid: int) -> Optional[Dict[str, Any]]:
    u = local_auth.get_user_by_id(uid)
    if not u:
        return None
    return local_auth.row_to_public(u)


def reset_password(email: str, new_password: str) -> Tuple[bool, str]:
    """未登录找回密码（调用方须已校验邮箱验证码）。"""
    mail = (email or "").strip().lower()
    pwd = new_password or ""
    if not mail or "@" not in mail:
        return False, "请输入有效邮箱"
    if not mail.endswith("@qq.com"):
        return False, "仅支持 QQ 邮箱（@qq.com）"
    if not re.match(r"^[^@\s]+@qq\.com$", mail):
        return False, "请输入有效的 QQ 邮箱"
    if not _password_ok(pwd):
        return False, "新密码至少 8 位，且必须包含英文字母与数字"
    return local_auth.reset_password_by_email(mail, pwd)


def reset_password(email: str, new_password: str) -> Tuple[bool, str]:
    """未登录找回密码（调用方须已验证邮箱验证码）。"""
    mail = (email or "").strip().lower()
    pwd = new_password or ""
    if not mail or "@" not in mail:
        return False, "请输入有效邮箱"
    if not mail.endswith("@qq.com"):
        return False, "仅支持 QQ 邮箱（@qq.com）"
    if not re.match(r"^[^@\s]+@qq\.com$", mail):
        return False, "请输入有效的 QQ 邮箱"
    if not _password_ok(pwd):
        return False, "新密码至少 8 位，且必须包含英文字母与数字"
    return local_auth.reset_password_by_email(mail, pwd)


def update_profile(
    user_id: int,
    *,
    username: str = "",
    email: str = "",
    password: str = "",
    current_password: str = "",
    bio: str = "",
    avatar: Optional[str] = None,
) -> Tuple[bool, str, Optional[Dict[str, Any]]]:
    name = (username or "").strip()
    mail = (email or "").strip().lower()
    pwd = password or ""
    if not name:
        return False, "请输入名称", None
    if len(name) > 40:
        return False, "名称过长", None
    if not mail or "@" not in mail:
        return False, "请输入有效邮箱", None
    if not mail.endswith("@qq.com"):
        return False, "仅支持 QQ 邮箱（@qq.com）"
    if not re.match(r"^[^@\s]+@qq\.com$", mail):
        return False, "请输入有效的 QQ 邮箱"
    if pwd and not _password_ok(pwd):
        return False, "新密码至少 8 位，且必须包含英文字母与数字", None
    ok, err = local_auth.update_user_profile(
        user_id,
        username=name,
        email=mail,
        password=pwd or None,
        current_password=current_password or None,
        bio=bio,
        avatar=avatar,
    )
    if not ok:
        return False, err, None
    return True, "", get_user_public(user_id)
