# -*- coding: utf-8 -*-
"""线上核对：浏览器每轮是否把对话历史回传给服务端。

背景：uvicorn 起了 2 个 worker，服务端 _SESSIONS 是**进程内**字典，
同一会话的下一轮有约一半概率落到另一个进程 → 历史凭空消失
（表现：追问「要有导航栏点击跳转相关知识」时智能不知道上一轮交付过什么）。

修法：前端在请求体里显式带 history。本脚本用真浏览器发两轮，抓第二轮请求体验证。

用法:
    python scripts/check_chat_history_payload_ui.py [base_url]
"""
from __future__ import annotations

import json
import re
import sys
import uuid

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://47.250.90.197:5500").rstrip("/")
EMAIL = "demo@qq.com"
PWD = "Demo1234"

# 带随机后缀，确保断言的是**本轮**第 1 轮原文，而不是恢复出来的旧对话
_NONCE = uuid.uuid4().hex[:6]
Q1 = f"用一句话说明什么是变量（编号 {_NONCE}）"
Q2 = f"再用一句话说明什么是常量（编号 {_NONCE}）"

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((ok, name, detail))
    print(f"  {'OK ' if ok else '!! '}{name}" + (f"  → {detail[:220]}" if detail else ""))
    return ok


def main():
    payloads = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge", args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(120000)

        def on_request(req):
            if "/api/chat/stream" not in req.url:
                return
            try:
                payloads.append(json.loads(req.post_data or "{}"))
            except Exception:
                payloads.append({})

        page.on("request", on_request)
        page.goto(BASE + "/login", wait_until="domcontentloaded", timeout=90000)
        page.fill("input[name='email'], #email", EMAIL)
        page.fill("input[name='password'], #password", PWD)
        page.click("button[type='submit'], #btnLogin")
        page.wait_for_url("**/", timeout=90000)
        page.wait_for_selector("#input", timeout=60000)
        page.evaluate("() => localStorage.clear()")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#input", timeout=60000)
        page.wait_for_timeout(2500)   # 220KB 内联脚本冷启动

        for q in (Q1, Q2):
            page.fill("#input", q)
            page.dispatch_event("#input", "input")
            page.wait_for_function(
                "() => { const b = document.querySelector('#send'); return b && !b.disabled; }",
                timeout=30000,
            )
            page.click("#send")
            page.wait_for_function(
                "() => !document.querySelector('.msg.bot.streaming')", timeout=300000
            )
            page.wait_for_timeout(800)

        browser.close()

    print(f"\n抓到 {len(payloads)} 次 /api/chat/stream 请求")
    check("两轮都发出了流式请求", len(payloads) >= 2, str(len(payloads)))
    if len(payloads) < 2:
        return 1

    p1, p2 = payloads[0], payloads[1]
    # 首轮可能带着「上一轮恢复出来的历史」（服务端会持久化对话窗口），
    # 所以这里只要求字段存在且是列表，不要求为空。
    check("每轮请求都带 history 字段（列表）",
          isinstance(p1.get("history"), list) and isinstance(p2.get("history"), list),
          f"p1={type(p1.get('history')).__name__} p2={type(p2.get('history')).__name__}")
    h2 = p2.get("history")
    check("★ 第2轮请求体里带了 history", isinstance(h2, list) and bool(h2),
          json.dumps(h2, ensure_ascii=False)[:200] if h2 is not None else "字段缺失")
    roles = [m.get("role") for m in (h2 or []) if isinstance(m, dict)]
    check("历史里含上一轮的 user + assistant",
          "user" in roles and "assistant" in roles, str(roles))
    joined = json.dumps(h2 or [], ensure_ascii=False)
    check("历史里能找到上一轮的提问原文", Q1 in joined, joined[:160])
    check("历史末条不是本轮问题（服务端会自己补，避免重复）",
          roles[-1:] != ["user"] if roles else False, str(roles[-3:]))
    check("历史字段条目结构正确（role/content）",
          all(set(m.keys()) >= {"role", "content"} for m in (h2 or []) if isinstance(m, dict)),
          json.dumps((h2 or [])[:1], ensure_ascii=False)[:160])

    bad = [n for ok, n, _ in RESULTS if not ok]
    print(f"\n结果: {len(RESULTS) - len(bad)}/{len(RESULTS)} 通过")
    for n in bad:
        print(f"  未通过：{n}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
