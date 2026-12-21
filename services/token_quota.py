# -*- coding: utf-8 -*-
"""平台免费 Token 额度：默认每账号 6000000；超限须接入自有 API。

豁免：AGENT_TOKEN_QUOTA_EXEMPT（默认含 2139424961@qq.com）。
新注册用户同样适用（无用量则剩余=额度）。
已开启「我的模型」且 Key 有效时不拦截。
"""
from __future__ import annotations

import os
from typing import Any, Dict, Optional, Set

_DEFAULT_FREE_QUOTA = 6_000_000


def free_token_limit() -> int:
    raw = (os.getenv("AGENT_FREE_TOKEN_QUOTA") or str(_DEFAULT_FREE_QUOTA)).strip()
    try:
        n = int(raw)
    except ValueError:
        n = _DEFAULT_FREE_QUOTA
    return max(0, n)


def _quota_overrides() -> Dict[str, int]:
    """邮箱/用户名 → 专属额度。默认含 demo@qq.com:50000。

    环境变量 AGENT_TOKEN_QUOTA_BY_EMAIL=demo@qq.com:50000,foo@bar.com:20000
    """
    raw = (os.getenv("AGENT_TOKEN_QUOTA_BY_EMAIL") or "demo@qq.com:50000").strip()
    out: Dict[str, int] = {}
    for part in raw.replace(";", ",").split(","):
        item = part.strip()
        if not item or ":" not in item:
            continue
        key, val = item.rsplit(":", 1)
        k = key.strip().lower()
        try:
            n = int(val.strip())
        except ValueError:
            continue
        if k and n >= 0:
            out[k] = n
    return out


def limit_for_user(*, email: str = "", username: str = "") -> int:
    overrides = _quota_overrides()
    mail = (email or "").strip().lower()
    name = (username or "").strip().lower()
    local = mail.split("@", 1)[0] if mail else ""
    for key in (mail, name, local):
        if key and key in overrides:
            return overrides[key]
    return free_token_limit()


def _exempt_tokens() -> Set[str]:
    raw = (
        os.getenv("AGENT_TOKEN_QUOTA_EXEMPT")
        or os.getenv("AGENT_TOKEN_QUOTA_EXEMPT_EMAILS")
        or "2139424961@qq.com,2139424961"
    ).strip()
    out: Set[str] = set()
    for part in raw.replace(";", ",").split(","):
        s = part.strip().lower()
        if s:
            out.add(s)
    return out


def is_exempt(*, email: str = "", username: str = "", user_id: Optional[int] = None) -> bool:
    tokens = _exempt_tokens()
    if not tokens:
        return False
    mail = (email or "").strip().lower()
    name = (username or "").strip().lower()
    local = mail.split("@", 1)[0] if mail else ""
    checks = {mail, name, local}
    if user_id is not None:
        checks.add(str(int(user_id)))
    for c in checks:
        if c and c in tokens:
            return True
    # 宽松：配置了纯数字 2139424961 时匹配邮箱本地部分前缀
    for t in tokens:
        if t.isdigit() and (local == t or local.startswith(t) or name == t):
            return True
    return False


def status(
    user_id: Optional[int],
    *,
    email: str = "",
    username: str = "",
    has_byok: bool = False,
) -> Dict[str, Any]:
    """返回额度快照；allowed=False 表示禁止继续使用平台 Key。"""
    limit = limit_for_user(email=email, username=username)
    exempt = is_exempt(email=email, username=username, user_id=user_id)
    used = 0
    calls = 0
    if user_id is not None:
        try:
            from services import usage_meter

            s = usage_meter.sum_tokens_for_user(int(user_id))
            used = int(s.get("total_tokens") or 0)
            calls = int(s.get("calls") or 0)
        except Exception:
            used = 0
            calls = 0
    remaining = None if exempt or limit <= 0 else max(0, limit - used)
    over = (not exempt) and limit > 0 and used >= limit
    allowed = bool(exempt or has_byok or not over or limit <= 0)
    msg = ""
    if over and not has_byok and not exempt:
        msg = (
            f"免费额度已用尽（{used}/{limit} Tokens）。"
            "请到「设置 → 我的模型」开启并填写你自己的 API Key 后继续使用。"
        )
    return {
        "ok": True,
        "allowed": allowed,
        "exempt": exempt,
        "has_byok": bool(has_byok),
        "used": used,
        "limit": limit if not exempt else None,
        "remaining": remaining,
        "calls": calls,
        "over_quota": over,
        "code": "token_quota_exceeded" if (over and not has_byok and not exempt) else "",
        "message": msg,
    }


def check_or_error(
    user_id: Optional[int],
    *,
    email: str = "",
    username: str = "",
    has_byok: bool = False,
) -> Optional[Dict[str, Any]]:
    """允许则返回 None；否则返回可直接 JSON 化的错误体。"""
    st = status(
        user_id, email=email, username=username, has_byok=has_byok
    )
    if st.get("allowed"):
        return None
    return {
        "ok": False,
        "success": False,
        "error": st.get("message") or "免费 Token 已用尽，请接入自己的 API",
        "code": "token_quota_exceeded",
        "quota": st,
    }
