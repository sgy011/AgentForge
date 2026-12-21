# -*- coding: utf-8 -*-
"""部署后验收：从外部（或本机）对指定 base URL 做功能 + 安全回归。

用法：
    python scripts/verify_deployment.py --base http://47.250.90.197:5500
    python scripts/verify_deployment.py --base http://47.250.90.197:5500 --email a@b.c --password xxx
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import time

import httpx

PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  → {detail}" if detail else ""))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--email", default="demo@qq.com")
    ap.add_argument("--password", default="Demo1234")
    ap.add_argument("--rate-probe", type=int, default=45,
                    help="限流探测次数（多 worker 需放宽；单 worker 用 13 即可）")
    a = ap.parse_args()
    prob = a.rate_probe
    base = a.base.rstrip("/")

    print("═" * 72)
    print(f" 部署验收：{base}")
    print("═" * 72)

    # 注意 trust_env=False：本机 http_proxy 会把连公网的请求也劫走
    c = httpx.Client(base_url=base, timeout=60.0, trust_env=False, follow_redirects=False)

    print("\n【1】连通性与健康检查")
    try:
        t0 = time.time()
        r = c.get("/api/health")
        dt = (time.time() - t0) * 1000
        j = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
        check("公网可达 + /api/health 200", r.status_code == 200, f"HTTP {r.status_code} {dt:.0f}ms")
        check("服务自报身份正确", j.get("agent") == "AgentForge", str(j.get("agent")))
        check("auth_db 正常", j.get("auth_db") is True, f"error={j.get('auth_error')}")
        check("工具已注册", (j.get("tools") or 0) >= 20, f"tools={j.get('tools')}")
    except Exception as e:
        check("公网可达", False, f"{type(e).__name__}: {e}")
        print("\n⚠️ 无法连通，可能是安全组未放行 5500 端口")
        return 1

    print("\n【2】安全响应头")
    r = c.get("/login")
    h = {k.lower(): v for k, v in r.headers.items()}
    check("/login 200", r.status_code == 200, f"HTTP {r.status_code}")
    check("X-Content-Type-Options: nosniff", h.get("x-content-type-options") == "nosniff")
    check("X-Frame-Options 存在", bool(h.get("x-frame-options")), h.get("x-frame-options", ""))
    check("Referrer-Policy 存在", bool(h.get("referrer-policy")), h.get("referrer-policy", ""))
    check("Permissions-Policy 存在", bool(h.get("permissions-policy")), h.get("permissions-policy", "")[:46])
    csp = h.get("content-security-policy", "")
    check("CSP 存在且含 frame-ancestors", "frame-ancestors" in csp)
    check("CSP 允许 jsdelivr（不破坏前端）", "cdn.jsdelivr.net" in csp)
    check("CSP 允许 Google Fonts", "fonts.googleapis.com" in csp and "fonts.gstatic.com" in csp)
    check("Permissions-Policy 允许摄像头（面试通话可用）", "camera=(self)" in h.get("permissions-policy", ""))
    check("Server 头已隐藏", "uvicorn" not in (h.get("server") or "").lower(), f"server={h.get('server')!r}")

    print("\n【3】未登录访问控制")
    r = c.get("/api/community/feed")
    check("社区 Feed 游客可读", r.status_code == 200, f"HTTP {r.status_code}")
    r = c.get("/api/auth/me")
    check("/api/auth/me 未登录不报 500", r.status_code in (200, 401), f"HTTP {r.status_code}")
    r = c.post("/api/studio/project/run", json={"project_id": "x", "command": "python -c \"print(1)\""})
    check("未登录访问运行接口被拒（非 200）", r.status_code in (401, 403), f"HTTP {r.status_code}")
    r = c.get("/dashboard")
    check("未登录访问受保护页面被重定向", r.status_code in (302, 303, 307, 401), f"HTTP {r.status_code}")

    print("\n【4】静态资源")
    for path in ("/static/js/studio-panel.js", "/static/index.html", "/favicon.ico"):
        rr = c.get(path)
        check(f"{path} 可访问", rr.status_code in (200, 304), f"HTTP {rr.status_code}")

    print("\n【5】登录与鉴权")
    r = c.post("/api/auth/login", json={"email": a.email, "password": a.password})
    ok = r.status_code == 200 and (r.json().get("ok") if r.headers.get("content-type", "").startswith("application/json") else False)
    check("种子账号可登录", bool(ok), f"HTTP {r.status_code}")
    if ok:
        sc = "; ".join(v for k, v in r.headers.items() if k.lower() == "set-cookie")
        check("下发会话 Cookie", "session=" in sc, sc[:60])
        check("纯 HTTP 部署 Cookie 未强制 Secure（否则无法登录）", "secure" not in sc.lower(),
              "含 Secure" if "secure" in sc.lower() else "不含 Secure（正确）")
        me = c.get("/api/auth/me")
        check("携带会话可访问 /api/auth/me", me.status_code == 200, f"HTTP {me.status_code}")
        meta = c.get("/api/meta")
        mj = meta.json()
        check("/api/meta 正常", meta.status_code == 200, f"HTTP {meta.status_code}")
        check("运行代码开关下发为 false", mj.get("studio_code_run_enabled") is False)
        names = {t.get("name") for t in (mj.get("tools") or [])}
        check("工具清单不含 run_workspace_command", "run_workspace_command" not in names, f"{len(names)} 个工具")
        rr = c.post("/api/studio/project/run", json={"project_id": "x", "command": "echo hi"})
        body = {}
        try:
            body = rr.json()
        except Exception:
            pass
        check("已登录调用运行接口 → 403 FEATURE_DISABLED",
              rr.status_code == 403 and body.get("code") == "FEATURE_DISABLED",
              f"HTTP {rr.status_code} {json.dumps(body, ensure_ascii=False)[:60]}")

    print("\n【6】上传功能")
    small = io.BytesIO(b"deploy-verify" * 100)
    r = c.post("/api/upload", files={"file": ("verify.txt", small, "text/plain")})
    check("小文件上传不被 413（上限 300MB）", r.status_code != 413, f"HTTP {r.status_code}")

    print(f"\n【7】登录限流（{prob} 次探测；多 worker 会摊薄阈值，故次数放宽）")
    codes = []
    for i in range(prob):
        rr = httpx.post(f"{base}/api/auth/login",
                        json={"email": f"nobody{i}@example.com", "password": "x"},
                        timeout=30.0, trust_env=False)
        codes.append(rr.status_code)
    check("出现 429", 429 in codes, f"codes={codes}")
    if 429 in codes:
        idx = codes.index(429)
        print(f"     （第 {idx+1} 次开始 429；单 worker 预期 11，3 worker 预期约 31）")
        rr = httpx.post(f"{base}/api/auth/login", json={"email": "x@x.com", "password": "x"},
                        timeout=30.0, trust_env=False)
        hh = {k.lower(): v for k, v in rr.headers.items()}
        check("429 也带安全响应头", hh.get("x-content-type-options") == "nosniff")
        check("429 带 Retry-After", bool(hh.get("retry-after")), hh.get("retry-after", ""))

    c.close()
    print("\n" + "═" * 72)
    print(f" 结果：通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print("   ❌", f)
    print("═" * 72)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
