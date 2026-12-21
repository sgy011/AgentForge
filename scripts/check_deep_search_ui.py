# -*- coding: utf-8 -*-
"""UI 校验：深度搜索开关只在多智能体模式出现。

用法: python scripts/check_deep_search_ui.py [http://host:port]
"""
from __future__ import annotations

import sys

from playwright.sync_api import sync_playwright

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://47.250.90.197:5500").rstrip("/")
EMAIL = "demo@qq.com"
PWD = "Demo1234"

results = []


def check(name, ok, detail=""):
    results.append((ok, name))
    print(f"  {'OK ' if ok else '!! '}{name}" + (f"  → {detail}" if detail else ""))


def visible(loc) -> bool:
    try:
        return loc.is_visible()
    except Exception:  # noqa: BLE001
        return False


with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", args=["--no-sandbox"])
    try:
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(BASE + "/login", wait_until="domcontentloaded", timeout=60000)
        page.fill("input[name='email'], #email", EMAIL)
        page.fill("input[name='password'], #password", PWD)
        page.click("button[type='submit'], #btnLogin")
        page.wait_for_url("**/", timeout=60000)
        page.wait_for_selector("#btnDeepSearch", state="attached", timeout=30000)
        page.wait_for_timeout(1500)

        print("URL:", page.url)
        ds = page.locator("#btnDeepSearch")
        single_btn = page.locator("#modeSingle")
        cosight_btn = page.locator("#modeCosight")

        # 1. 默认/单智能体模式：深度搜索按钮应不可见
        active = page.evaluate(
            "() => document.querySelector('.mode-btn.active')?.getAttribute('data-mode')"
        )
        print("  当前模式:", active)
        if active != "single":
            single_btn.click()
            page.wait_for_timeout(800)
            active = page.evaluate(
                "() => document.querySelector('.mode-btn.active')?.getAttribute('data-mode')"
            )
        check("单智能体模式下深度搜索按钮隐藏", not visible(ds), f"模式={active}")

        # 2. 切到多智能体：按钮应显示
        cosight_btn.click()
        page.wait_for_timeout(1000)
        active = page.evaluate(
            "() => document.querySelector('.mode-btn.active')?.getAttribute('data-mode')"
        )
        check("多智能体模式下深度搜索按钮显示", visible(ds), f"模式={active}")

        # 3. 点击可切换开关态
        label_before = ds.inner_text()
        ds.click()
        page.wait_for_timeout(600)
        label_after = ds.inner_text()
        check("点击可切换开/关", label_before != label_after, f"{label_before} → {label_after}")

        # 4. 回到单智能体：再次隐藏
        single_btn.click()
        page.wait_for_timeout(900)
        check("切回单智能体后重新隐藏", not visible(ds), "")

        page.screenshot(path="workspace/ds_scope_ui.png", full_page=False)
        print("  截图: workspace/ds_scope_ui.png")
    finally:
        browser.close()

bad = [n for ok, n in results if not ok]
print("\n" + "=" * 46)
if bad:
    print(f"✗ {len(bad)} 项失败：{bad}")
    sys.exit(1)
print(f"✓ UI 校验通过（{len(results)} 项）")
