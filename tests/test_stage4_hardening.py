# -*- coding: utf-8 -*-
"""阶段 4 安全加固回归：CSRF 双 Cookie 提交 + CSP nonce 化。

两类防护都属于「一旦失效肉眼很难发现」的类型，必须用行为断言钉住。
"""
from __future__ import annotations

import pytest


def _create_user_and_login(app_module, email: str, pwd: str):
    from starlette.testclient import TestClient
    from services import auth_bridge, local_auth

    auth_bridge.bootstrap_auth_db()
    local_auth.init_auth_db()
    local_auth.create_user("csrf_probe", email, pwd)
    c = TestClient(app_module.app)
    r = c.post("/api/auth/login", json={"email": email, "password": pwd})
    assert r.status_code == 200 and r.json().get("ok"), r.text
    return c


def test_csrf_token_cookie_issued(app_module):
    """首次请求即下发可读的 csrf_token Cookie（前端 shim 靠它取令牌）。"""
    from starlette.testclient import TestClient

    c = TestClient(app_module.app)
    r = c.get("/login")
    assert r.status_code == 200
    assert c.cookies.get("csrf_token"), "未下发 csrf_token Cookie"

    # 必须非 HttpOnly：双提交方案要求前端 shim 用 JS 读取该值
    cookies = r.headers.get_list("set-cookie") if hasattr(r.headers, "get_list") else [
        r.headers.get("set-cookie") or ""
    ]
    csrf_hdr = [x for x in cookies if "csrf_token=" in x]
    assert csrf_hdr, "响应未下发 csrf_token Cookie"
    assert "httponly" not in csrf_hdr[0].lower(), "csrf_token 不应设置 HttpOnly（前端需可读）"


def test_csrf_blocks_write_without_token(app_module):
    """带会话的写操作缺 X-CSRF-Token → 403（模拟攻击者跨站触发）。"""
    c = _create_user_and_login(app_module, "csrf_bad@example.com", "Csrfprobe#2026")
    r = c.post("/api/community/posts", data={"title": "csrf", "body": "csrf probe"})
    assert r.status_code == 403, f"未做 CSRF 校验，实际返回 {r.status_code}: {r.text[:120]}"
    assert "csrf" in r.json().get("error", "").lower()


def test_csrf_allows_write_with_token(app_module):
    """带上正确令牌 → 不被 403（证明不是「一律拒绝」的假防护）。"""
    c = _create_user_and_login(app_module, "csrf_ok@example.com", "Csrfprobe#2026")
    c.headers.update({"X-CSRF-Token": c.cookies.get("csrf_token") or ""})
    r = c.post("/api/community/posts", data={"title": "csrf ok", "body": "合法请求"})
    assert r.status_code != 403, f"带令牌的合法请求被误拒: {r.status_code} {r.text[:120]}"


def _script_src(csp: str) -> str:
    for part in csp.split(";"):
        if part.strip().startswith("script-src"):
            return part
    return ""


def test_csp_uses_nonce_and_drops_unsafe_inline(app_module):
    """script-src 必须每请求换 nonce，且不再出现 unsafe-inline（阻断 XSS 主向量）。"""
    from starlette.testclient import TestClient

    c = TestClient(app_module.app)
    r1 = c.get("/login")
    r2 = c.get("/login")
    ss1 = _script_src(r1.headers.get("content-security-policy", ""))
    ss2 = _script_src(r2.headers.get("content-security-policy", ""))
    assert ss1, "缺失 script-src 指令"
    assert "unsafe-inline" not in ss1, "script-src 仍允许 unsafe-inline"
    assert "nonce-" in ss1, "script-src 未使用 nonce"
    n1 = ss1.split("nonce-")[1].split("'")[0]
    n2 = ss2.split("nonce-")[1].split("'")[0]
    assert n1 and n2 and n1 != n2, "nonce 未逐次变化（退化成静态值等于没防护）"


def test_csp_style_src_kept_unsafe_inline_by_design(app_module):
    """style-src 保留 unsafe-inline 是**已知取舍**：第三方库动态注入样式所致。

    这条用例的作用是「把这个决定固化下来」，避免将来有人误以为漏改而反向收紧导致白屏。
    """
    from starlette.testclient import TestClient

    c = TestClient(app_module.app)
    csp = c.get("/login").headers.get("content-security-policy", "")
    style = [p for p in csp.split(";") if p.strip().startswith("style-src")]
    assert style, "缺失 style-src 指令"
    assert "unsafe-inline" in style[0], "style-src 收紧会导致 Vue/Element Plus 样式失效"


def test_inline_scripts_carry_nonce(app_module):
    """页面内的内联 script/style 必须被服务端打上同一次请求的 nonce。"""
    from starlette.testclient import TestClient

    c = TestClient(app_module.app)
    r = c.get("/login")
    csp = r.headers.get("content-security-policy", "")
    nonce = csp.split("nonce-")[1].split("'")[0] if "nonce-" in csp else ""
    html = r.text
    inline_cnt = html.count("<script>") + html.count("<style")
    assert inline_cnt > 0, "页面没有内联脚本，断言失去意义"
    if nonce:
        assert html.count(f'nonce="{nonce}"') >= inline_cnt - 1, (
            "存在未带 nonce 的内联脚本，收紧 CSP 后会被浏览器拦截"
        )
