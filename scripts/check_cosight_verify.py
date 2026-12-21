# -*- coding: utf-8 -*-
"""线上核对 Co-Sight 交付验收（方案 B）是否真的接进去了。

重点不是「能不能跑」，而是两件事：
    1. 正常交付**不能**被误杀 —— 一旦误判就会白白多跑一轮返工（几十秒 + 双倍 token）
    2. 真没交付时**必须**被拦住并如实告知（空回复不能原样丢给用户）

用法:
    python scripts/check_cosight_verify.py [base_url] [email] [password] [场景]
场景: chat（默认，普通问答，期望一次过）/ export（要求导出 Word，看验收如何判定）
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
SCENE = sys.argv[4] if len(sys.argv) > 4 else "chat"

_cj = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPCookieProcessor(_cj),
)

RESULTS = []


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
    RESULTS.append((ok, name, detail))
    print(f"  {'OK ' if ok else '!! '}{name}" + (f"  → {detail[:200]}" if detail else ""))
    return ok


def login():
    code, text = req("/api/auth/login", "POST", {"email": EMAIL, "password": PWD})
    if code != 200:
        print("登录失败：", code, text[:200])
        sys.exit(2)
    print(f"  登录成功（{EMAIL}）")


def stream(message, timeout=600):
    """逐行读 SSE（requests 的 iter_content 会在分块边界卡住，别换）。"""
    body = {
        "message": message,
        "session_id": "verify-" + uuid.uuid4().hex[:8],
        "mode": "cosight",
    }
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "X-CSRF-Token": _csrf(),
    }
    r = urllib.request.Request(
        BASE + "/api/chat/stream", data=data, headers=headers, method="POST"
    )
    events = []
    t0 = time.time()
    with _opener.open(r, timeout=timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line.startswith("data: "):
                continue
            try:
                events.append(json.loads(line[6:]))
            except Exception:  # noqa: BLE001
                pass
    return events, time.time() - t0


def main():
    login()
    if SCENE == "export":
        q = "把 Transformer 的核心知识点整理成一份 Word 文档给我"
    else:
        q = "用通俗的话讲讲 Transformer 里的自注意力机制是怎么回事"

    print(f"\n场景={SCENE} 问题={q}")
    events, dt = stream(q)
    kinds = [e.get("type") for e in events]
    verify = [e for e in events if e.get("type") == "verify"]
    finals = [e for e in events if e.get("type") == "final"]
    errors = [e for e in events if e.get("type") == "error"]

    print(f"  用时 {dt:.1f}s，事件 {len(events)} 个，类型序列: {kinds}")

    check("流式未报错", not errors, str(errors[:1]))
    check("收到最终回复", bool(finals), str(finals[0].get("reply", "")[:80] if finals else ""))
    check("验收环节已生效（有 verify 事件）", bool(verify),
          json.dumps(verify, ensure_ascii=False)[:200])

    if verify:
        acts = [v.get("action") for v in verify]
        print(f"  验收动作序列: {acts}")
        for v in verify:
            print(f"    - {v.get('action')} | {v.get('summary', '')}")

    reply = finals[0].get("reply", "") if finals else ""
    if SCENE == "chat":
        check("普通问答不应触发返工（避免白白多跑一轮）",
              all(v.get("action") != "rework" for v in verify), str([v.get("action") for v in verify]))
        check("普通问答不应出现降级说明", "未通过自动验收" not in reply)
        check("正文非空", len(reply.strip()) > 40, f"{len(reply)} 字")
    else:
        check("要求导出时，要么真给了文件、要么明确告知缺什么",
              ("未通过自动验收" in reply) or (".docx" in reply) or ("下载" in reply),
              reply[:120].replace("\n", " "))

    bad = [n for ok, n, _ in RESULTS if not ok]
    print(f"\n结果: {len(RESULTS) - len(bad)}/{len(RESULTS)} 通过")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
