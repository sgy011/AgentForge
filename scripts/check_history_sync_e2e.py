# -*- coding: utf-8 -*-
"""线上核对：改过「历史回灌门控」后，新消息仍能同步到服务端。

背景：为避免每次刷新都 GET→PUT 整份历史，前端加了 lastSyncedBody 去重：
与上次同步内容一致时不再上传。风险是**误判为「已同步」而丢掉真实改动**。
本脚本用真浏览器发一条消息，再去服务端核对窗口标题/正文里确实有这条内容。

用法: python scripts/check_history_sync_e2e.py [base_url]
"""
from __future__ import annotations

import http.cookiejar
import json
import sys
import urllib.request
import uuid

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://47.250.90.197:5500").rstrip("/")
EMAIL = "demo@qq.com"
PWD = "Demo1234"
NONCE = uuid.uuid4().hex[:6]
Q = f"请只回复这句话：历史同步校验 {NONCE}"

RESULTS = []


def check(name, ok, detail=""):
    RESULTS.append((ok, name))
    print(f"  {'OK ' if ok else '!! '}{name}" + (f"  → {detail[:160]}" if detail else ""))
    return ok


def api_history():
    cj = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))
    body = json.dumps({"email": EMAIL, "password": PWD}).encode()
    req = urllib.request.Request(
        BASE + "/api/auth/login", data=body, headers={"Content-Type": "application/json"}
    )
    op.open(req, timeout=30)
    r = op.open(BASE + "/api/chat/history", timeout=30)
    return json.loads(r.read().decode())


def main():
    before = api_history()
    before_ids = {w.get("id") for w in before.get("windows", [])}

    with sync_playwright() as p:
        b = p.chromium.launch(channel="msedge", args=["--no-sandbox"])
        ctx = b.new_context(viewport={"width": 1440, "height": 900})
        pg = ctx.new_page()
        pg.set_default_timeout(90000)
        pg.goto(BASE + "/login", wait_until="domcontentloaded", timeout=90000)
        pg.fill("#email", EMAIL)
        pg.fill("#password", PWD)
        pg.click("#btn")
        pg.wait_for_url("**/", timeout=90000)
        pg.wait_for_selector("#input", timeout=60000)
        pg.wait_for_timeout(3000)

        # 新建一个干净窗口，避免污染既有对话
        pg.click("#btnNewWindow")
        pg.wait_for_timeout(1200)
        pg.fill("#input", Q)
        pg.dispatch_event("#input", "input")
        pg.wait_for_function(
            "() => { const b = document.querySelector('#send'); return b && !b.disabled; }", timeout=30000
        )
        pg.click("#send")
        pg.wait_for_function("() => !document.querySelector('.msg.bot.streaming')", timeout=300000)
        pg.wait_for_timeout(2500)   # 等 400ms 防抖 + PUT 完成
        url = pg.url
        items = pg.eval_on_selector_all("#historyList .history-item", "els => els.length")
        b.close()

    check("会话仍在应用页（未被踢回登录）", "/login" not in url, url)
    check("侧栏有条目", items > 0, f"条数={items}")

    after = api_history()
    windows = after.get("windows", [])
    hit = [w for w in windows if Q in json.dumps(w, ensure_ascii=False)]
    check("★ 服务端已保存本轮提问（PUT 没有被误跳过）", bool(hit),
          f"命中窗口={[w.get('title') for w in hit]} / 共 {len(windows)} 个窗口")
    if hit:
        msgs = hit[0].get("messages") or []
        check("窗口里有用户消息与助手回复",
              any(m.get("role") == "user" for m in msgs) and any(m.get("role") == "bot" for m in msgs),
              f"角色={[m.get('role') for m in msgs][:6]}")
        check("窗口标题已更新（不再是「新对话」）",
              hit[0].get("title") not in (None, "", "新对话"), str(hit[0].get("title")))
    check("没有把旧窗口搞丢", before_ids.issubset({w.get("id") for w in windows}),
          f"原有 {len(before_ids)} 个 → 现 {len(windows)} 个")

    bad = [n for ok, n in RESULTS if not ok]
    print(f"\n结果: {len(RESULTS) - len(bad)}/{len(RESULTS)} 通过")
    for n in bad:
        print(f"  未通过：{n}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
