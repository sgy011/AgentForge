# -*- coding: utf-8 -*-
"""线上深度搜索能力边界核验：单智能体不可用，多智能体（Co-Sight）可用。

用法:
    python scripts/check_deep_search_scope.py [base_url] [email] [password]
默认:
    http://127.0.0.1:5500  demo@qq.com  Demo1234
"""
from __future__ import annotations

import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5500").rstrip("/")
EMAIL = sys.argv[2] if len(sys.argv) > 2 else "demo@qq.com"
PWD = sys.argv[3] if len(sys.argv) > 3 else "Demo1234"

_cj = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPCookieProcessor(_cj),
)

FAILED = []


def _csrf():
    for c in _cj:
        if c.name == "csrf_token":
            return c.value
    return ""


def req(path, method="GET", body=None, timeout=120):
    url = BASE + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["X-CSRF-Token"] = _csrf()
    r = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _opener.open(r, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def check(name, ok, detail=""):
    if not ok:
        FAILED.append(name)
    print(f"  {'OK ' if ok else '!! '}{name}" + (f"  → {detail[:200]}" if detail else ""))
    return ok


def stream_chat(mode, deep, message, timeout=150):
    """返回 (events, elapsed)"""
    body = {
        "message": message,
        "mode": mode,
        "deep_search": deep,
        "session_id": "ds-scope-" + uuid.uuid4().hex[:8],
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    r = urllib.request.Request(
        BASE + "/api/chat/stream",
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "X-CSRF-Token": _csrf(),
        },
        method="POST",
    )
    events = []
    t0 = time.time()
    with _opener.open(r, timeout=timeout) as resp:
        while time.time() - t0 < timeout:
            line = resp.readline()
            if not line:
                break
            s = line.decode("utf-8", "replace").strip()
            if not s.startswith("data:"):
                continue
            payload = s[5:].strip()
            try:
                ev = json.loads(payload)
            except Exception:  # noqa: BLE001
                continue
            events.append(ev)
            if ev.get("type") in ("done", "final", "error"):
                break
    return events, time.time() - t0


def summarize(tag, events, elapsed):
    tools = [e.get("tool") for e in events if e.get("type") == "tool_start"]
    info = [e.get("text") for e in events if e.get("type") == "info"]
    kb_ds = [e.get("deep_search") for e in events if e.get("type") == "kb"]
    finals = [e.get("reply") or "" for e in events if e.get("type") == "final"]
    errs = [e.get("error") for e in events if e.get("type") == "error"]
    meta = [e for e in events if e.get("type") == "meta"]
    print(f"\n--- {tag} （{elapsed:.1f}s，{len(events)} 事件）---")
    print("  meta:", [(m.get("mode")) for m in meta])
    print("  info:", info)
    print("  tools:", tools)
    print("  kb.deep_search:", kb_ds)
    print("  reply:", (finals[0][:180].replace("\n", " ") if finals else None))
    if errs:
        print("  errors:", errs)
    return {"tools": tools, "info": info, "kb_ds": kb_ds, "finals": finals, "errs": errs}


def main():
    code, text = req("/api/auth/login", "POST", {"email": EMAIL, "password": PWD})
    if code != 200:
        print("登录失败：", code, text[:200])
        return 2
    print("登录成功", EMAIL)

    code, text = req("/api/meta")
    try:
        meta = json.loads(text)
    except Exception:  # noqa: BLE001
        meta = {}
    print(
        "meta:",
        {
            "cosight_available": meta.get("cosight_available"),
            "cosight_reason": meta.get("cosight_reason"),
            "deep_search_default": meta.get("deep_search_default"),
        },
    )

    print("\n=== 1) 单智能体 + deep_search=true（应完全无视） ===")
    ev1, t1 = stream_chat("single", True, "你现在具备深度搜索能力吗？一句话回答，并说明今天日期。")
    r1 = summarize("single / ds=true", ev1, t1)
    check("单智能体未调用 deep_search 工具", "deep_search" not in r1["tools"], str(r1["tools"]))
    check(
        "单智能体未广播「深度搜索已开启」",
        not any("深度搜索已开启" in (t or "") for t in r1["info"]),
        str(r1["info"]),
    )
    check(
        "单智能体 kb 事件未标记深度搜索",
        all(v is False or v is None for v in r1["kb_ds"]),
        str(r1["kb_ds"]),
    )
    check("单智能体正常出回复", bool(r1["finals"]), (r1["finals"][0][:120] if r1["finals"] else ""))

    print("\n=== 2) 单智能体 + deep_search=false ===")
    ev2, t2 = stream_chat("single", False, "一句话自我介绍")
    r2 = summarize("single / ds=false", ev2, t2)
    check("单智能体常规对话正常", bool(r2["finals"]) and not r2["errs"], str(r2["errs"])[:120])

    print("\n=== 3) 多智能体 Co-Sight + deep_search=true（应放行） ===")
    if meta.get("cosight_available"):
        ev3, t3 = stream_chat("cosight", True, "只回答一句话：深度搜索是否可用。",
                              timeout=180)
        r3 = summarize("cosight / ds=true", ev3, t3)
        print("  （Co-Sight 是否触发 deep_search 由编排决定，此处只确认请求被接受、无 400）")
        check("多智能体请求未被拒绝", not r3["errs"], str(r3["errs"])[:200])
    else:
        print("  跳过：Co-Sight 不可用 ——", meta.get("cosight_reason"))

    print("\n" + ("=" * 50))
    if FAILED:
        print(f"✗ {len(FAILED)} 项失败：{FAILED}")
        return 1
    print("✓ 全部通过：单智能体已下线深度搜索，多智能体保留")
    return 0


if __name__ == "__main__":
    sys.exit(main())
