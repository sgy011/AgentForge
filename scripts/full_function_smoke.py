#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AgentForge 全功能冒烟检查（对指定 Base URL 跑一遍关键路径）。

用法:
    python full_function_smoke.py [base_url] [email] [password]
默认:
    http://127.0.0.1:5500  demo@qq.com  Demo1234
"""
import http.cookiejar
import json
import sys
import urllib.error
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5500"
EMAIL = sys.argv[2] if len(sys.argv) > 2 else "demo@qq.com"
PWD = sys.argv[3] if len(sys.argv) > 3 else "Demo1234"

_cj = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPCookieProcessor(_cj),
)
results = []


def _csrf_token():
    """模拟前端 csrf-shim：从 Cookie jar 取令牌（服务端部署的时候必须有）。"""
    try:
        import http.cookiejar
        for c in _cj:
            if c.name == "csrf_token":
                return c.value
    except Exception:
        pass
    return ""


def probe(path, method="GET", body=None, expect=None, tag="", show=True, record=True):
    url = BASE + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data:
        req.add_header("Content-Type", "application/json")
    # CSRF：写操作按前端 shim 同样行为自动附带令牌
    tok = _csrf_token()
    if tok and method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
        req.add_header("X-CSRF-Token", tok)
    try:
        with _opener.open(req, timeout=25) as r:
            code, text, hdr = r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        code, text, hdr = e.code, e.read(), dict(e.headers)
    except Exception as e:
        code, text, hdr = 0, str(e).encode(), {}
    ok = (code in expect) if expect else (code < 400)
    name = tag or f"{method} {path}"
    if record:
        results.append((ok, name, code, expect))
    if show:
        print(f"    {'OK ' if ok else '!! '}{name} -> {code}")
    return code, text, hdr


def sect(name):
    print("\n=== " + name + " ===")


# 1) 页面可达性
sect("1. 页面可达性（应 200/302）")
for p in ["/", "/login", "/community", "/ai-wiki", "/analyze", "/profile",
          "/annotate", "/interview/call", "/favicon.ico", "/static/login.html",
          "/static/js/studio-panel.js", "/static/shell.css",
          "/static/logo/agentforge-mark.svg",
          "/static/logo/agentforge-mark.png"]:
    probe(p, expect={200, 204, 302}, tag=f"PAGE {p}")

# 2) 未登录时受保护接口应被拒
sect("2. 未登录访问受保护接口（应 401/403）")
for p in ["/api/studio/projects", "/api/community/notifications", "/api/chat/history"]:
    probe(p, expect={401, 403}, tag=f"GUARD {p}")

# 3) 公开接口
sect("3. 公开接口（应 200；meta 设计为需登录）")
for p, exp in [("/api/health", {200}), ("/api/community/posts?page=1&page_size=5", {200}),
               ("/api/community/categories", {200}), ("/api/meta", {200, 401})]:
    probe(p, expect=exp, tag=f"PUBLIC {p}")

# 4) 登录 + 会话安全
sect("4. 登录 + 会话 Cookie 属性")
c, t, hdr = probe("/api/auth/login", "POST", {"email": EMAIL, "password": PWD},
                  expect={200}, tag="LOGIN")
print("     resp:", t[:110])
sc = hdr.get("set-cookie", "") or hdr.get("Set-Cookie", "")
print("     Set-Cookie:", sc.replace("\r", "").replace("\n", " ")[:220])
flags = []
for k in ["HttpOnly", "Secure", "SameSite"]:
    flags.append(f"{k}={'Y' if k.lower() in sc.lower() else 'N'}")
print("     cookie flags:", " ".join(flags), "| max-age有:" , "max-age" in sc.lower())
for ck in _cj:
    print(f"     cookie: {ck.name} domain={ck.domain} path={ck.path} "
          f"secure={ck.secure} expires={ck.expires}")

# 5) 登录后鉴权接口
sect("5. 登录后接口（应 200）")
for p in ["/api/auth/me", "/api/studio/projects", "/api/studio/files",
          "/api/chat/history", "/api/ai-analysis/project/history",
          "/api/ai-analysis/resume/history", "/api/profile/radar",
          "/api/community/follows/me", "/api/community/notifications",
          "/api/dataset/config", "/api/kb/lint", "/api/ai-wiki/overview"]:
    probe(p, expect={200}, tag=f"AUTH {p}")

# 6) 工作区文件接口（信息性：真实上传走 /api/studio/project/upload，需 multipart 项目结构）
sect("6. 工作区文件接口（信息性）")
probe("/api/studio/projects", expect={200}, tag="INFO /api/studio/projects")
probe("/api/studio/files", expect={200}, tag="INFO /api/studio/files")

# 7) 创作空间运行代码闸门（自适应：未开放应 403；已开放时空参应 400）
sect("7. 创作空间运行代码闸门（403=未开放 / 400=已开放待参数）")
c, t, _ = probe("/api/studio/project/run", "POST", {},
                expect={403, 400}, tag="GATE studio/run", show=False)
state = "已开放（空参 400）" if c == 400 else "未开放（403）"
print(f"    {'OK ' if c in (403, 400) else '!! '}GATE studio/run -> {c} [{state}] {t[:100]}")

# 8) 内容审核
sect("8. 内容审核（敏感词应 400）")
probe("/api/community/moderation-check", "POST",
      {"title": "正常标题", "body": "出售冰毒"}, expect={200},
      tag="MODERATION preflight(疑似)")
c, t, _ = probe("/api/community/posts", "POST",
                {"title": "冒烟测试敏感帖", "body": "法 轮 功 资料",
                 "post_type": "question", "category": "其他"}, expect={400},
                tag="MODERATION block", show=False)
print(f"    {'OK ' if c == 400 else '!! '}MODERATION block -> {c}")

# 9) 限流（放最后，信息性：验证 429 会出现，但触发后不影响其它结论）
sect("9. 限流（/api/auth/login 配置 10/60s，信息性）")
codes = []
for _ in range(14):
    c, _, _ = probe("/api/auth/login", "POST",
                    {"email": "nobody@example.com", "password": "wrong123"},
                    expect=None, tag="RATE", show=False, record=False)
    codes.append(c)
hit429 = 429 in codes
print(f"    限流序列: {codes}  -> {'限流生效（出现 429）' if hit429 else '未观察到 429'}")

# 汇总
print("\n" + "=" * 58)
fail = [r for r in results if not r[0]]
print(f"总计 {len(results)} 项，通过 {len(results) - len(fail)}，失败 {len(fail)}")
if fail:
    print("\n失败清单：")
    for _, name, code, exp in fail:
        print(f"  x {name}  实际={code} 期望={exp}")
sys.exit(1 if fail else 0)
