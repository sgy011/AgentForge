# -*- coding: utf-8 -*-
"""UI 校验：重新发送 / 重新生成**不会**重复插入用户消息气泡。

线上真实反馈（用户截图）：同一句「整理成PDF文件」出现了两条用户气泡。
根因是 `regenerateFromBot()` 调用 `send()` 时它又 addMsg('user', ...) 了一遍。
这个脚本用真浏览器把三条重发路径都点一遍，数气泡数量。

用法: python scripts/check_resend_no_duplicate_ui.py [http://host:port]
"""
from __future__ import annotations

import sys

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://47.250.90.197:5500").rstrip("/")
EMAIL = sys.argv[2] if len(sys.argv) > 2 else "demo@qq.com"
PWD = sys.argv[3] if len(sys.argv) > 3 else "Demo1234"

PROMPT = "用一句话说明什么是变量"

results = []


def check(name, ok, detail=""):
    results.append((ok, name))
    print(f"  {'OK ' if ok else '!! '}{name}" + (f"  → {detail}" if detail else ""))


def user_texts(page):
    return [t.strip() for t in page.locator(".msg.user .body").all_inner_texts()]


def wait_send_enabled(page, timeout=30000):
    """等发送按钮真的可点（首屏 JS 初始化期间它是 disabled 的）。

    不等的话 Playwright 会一直重试点击，时机会漂、结果不可复现。
    """
    page.wait_for_function(
        """() => {
            const b = document.getElementById('send');
            return !!b && !b.disabled;
        }""",
        timeout=timeout,
    )


def wait_reply_done(page, timeout=200000):
    """等最后一个 bot 气泡结束流式并拿到非空正文。"""
    page.wait_for_function(
        """() => {
            const bots = document.querySelectorAll('.msg.bot');
            if (!bots.length) return false;
            const last = bots[bots.length - 1];
            if (last.classList.contains('streaming')) return false;
            const b = last.querySelector('.body');
            return !!(b && (b.innerText || '').trim());
        }""",
        timeout=timeout,
    )


def send_text(page, text):
    # 顺序不能反：输入框为空时发送按钮本身就是 disabled 的，
    # 先等 enabled 会直接超时
    page.fill("#input", text)
    page.dispatch_event("#input", "input")   # 保证 syncSendEnabled 一定被触发
    wait_send_enabled(page)
    page.click("#send")
    page.wait_for_function(
        """() => !!document.querySelector('.msg.bot.streaming')""", timeout=30000
    )
    wait_reply_done(page)


def click_action(page, msg_sel, act, index=-1):
    """hover 出操作条再点按钮（.msg-actions 默认 opacity:0）。"""
    msg = page.locator(msg_sel).nth(index)
    msg.hover()
    page.wait_for_timeout(250)
    btn = msg.locator(f'.msg-actions [data-act="{act}"]')
    btn.click()
    page.wait_for_timeout(400)


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", args=["--no-sandbox"])
    try:
        # 远程站点 + 220KB 内联脚本，冷启动偶尔要十几秒；默认 30s 太紧会假失败
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.set_default_timeout(60000)

        # 统计真实打出去的流式请求数：气泡数必须与请求数对得上，
        # 否则分不清是「后端被调了两次」还是「前端重复渲染」
        stream_reqs = []
        page.on(
            "request",
            lambda r: stream_reqs.append(r.url) if "/api/chat/stream" in r.url else None,
        )

        page.goto(BASE + "/login", wait_until="domcontentloaded", timeout=60000)
        page.fill("input[name='email'], #email", EMAIL)
        page.fill("input[name='password'], #password", PWD)
        page.click("button[type='submit'], #btnLogin")
        page.wait_for_url("**/", timeout=60000)
        page.wait_for_selector("#input", timeout=30000)
        # 清掉本地历史并重载，保证从「新对话」开始，不受上一次运行的残留影响
        page.evaluate("() => { try { localStorage.clear(); } catch (e) {} }")
        page.reload(wait_until="domcontentloaded")
        page.wait_for_selector("#input", timeout=30000)
        # 等应用把事件绑定完（模式按钮由 JS 渲染），否则 fill 不会触发 input 事件
        page.wait_for_function(
            "() => !!document.querySelector('.mode-btn.active')", timeout=30000
        )
        page.wait_for_timeout(300)

        # 0. 起手必须是干净的空对话
        check("初始无用户气泡", page.locator(".msg.user").count() == 0)

        # 1. 发一条，拿到第一轮回复
        send_text(page, PROMPT)
        before = user_texts(page)
        check("首次发送后只有 1 条用户气泡", len(before) == 1, f"{before}")
        check(
            "气泡数与实际请求数一致",
            len(before) == len(stream_reqs) == 1,
            f"气泡={len(before)} 请求={len(stream_reqs)}",
        )

        # 2. 用户气泡上应有「重新发送」按钮
        page.locator(".msg.user").first.hover()
        page.wait_for_timeout(250)
        has_resend = page.locator('.msg.user .msg-actions [data-act="resend"]').count() > 0
        check("用户消息带「重新发送」按钮", has_resend)

        # 3. 点「重新发送」→ 用户气泡数不能变多
        click_action(page, ".msg.user", "resend")
        wait_reply_done(page)
        after_resend = user_texts(page)
        check("重新发送后用户气泡仍是 1 条", len(after_resend) == 1, f"{after_resend}")
        check(
            "重新发送后正文内容未变",
            after_resend == before,
            f"before={before} after={after_resend}",
        )

        # 4. 点 bot 的「重新生成」→ 用户气泡数同样不能变多
        click_action(page, ".msg.bot", "retry")
        wait_reply_done(page)
        after_regen = user_texts(page)
        check("重新生成后用户气泡仍是 1 条", len(after_regen) == 1, f"{after_regen}")

        # 5. 连续两次重新发送 → 依然只有 1 条（防累积）
        click_action(page, ".msg.user", "resend")
        wait_reply_done(page)
        click_action(page, ".msg.user", "resend")
        wait_reply_done(page)
        after_loop = user_texts(page)
        check("连续重新发送 2 次后仍是 1 条", len(after_loop) == 1, f"{after_loop}")
        check(
            "全程用户气泡数始终等于用户消息数（无重复渲染）",
            len(after_loop) == 1 and page.locator(".msg.user").count() == 1,
            f"{after_loop}",
        )

        # 6. 编辑重发：改文案后仍应只有 1 条用户气泡
        msg = page.locator(".msg.user").first
        msg.hover()
        page.wait_for_timeout(250)
        msg.locator('.msg-actions [data-act="edit"]').click()
        page.wait_for_timeout(400)
        ta = page.locator(".msg.user.is-editing textarea").first
        ta.fill(PROMPT + "（编辑过）")
        page.locator('.msg.user.is-editing [data-edit="send"]').click()
        wait_reply_done(page)
        after_edit = user_texts(page)
        check("编辑重发后用户气泡仍是 1 条", len(after_edit) == 1, f"{after_edit}")
        check(
            "编辑重发后正文已更新",
            after_edit and "编辑过" in after_edit[0],
            f"{after_edit}",
        )

        page.screenshot(path="workspace/resend_no_duplicate.png", full_page=False)
        print("  截图: workspace/resend_no_duplicate.png")
    finally:
        browser.close()

bad = [n for ok, n in results if not ok]
print("\n" + "=" * 46)
if bad:
    print(f"✗ {len(bad)} 项失败：{bad}")
    sys.exit(1)
print(f"✓ UI 校验通过（{len(results)} 项）")
