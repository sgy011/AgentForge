#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
主界面密度 / 本机-服务器一致性检查。

用法（本机已登录或可匿名拉静态资源时）：
  python scripts/check_ui_consistency.py
  python scripts/check_ui_consistency.py --local http://127.0.0.1:5100 --remote http://SERVER:5100

说明：
  - 根字号必须为 16px（禁止按屏宽改 rem）
  - 侧栏宽度 / 品牌字号 / 新窗口按钮等需落在「图2」紧凑区间
  - 若提供 --remote，则本地与远端对应指标相对误差 ≤ 8%
"""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, Optional, Tuple

# 图2目标区间（CSS 紧凑规范，单位 px）
EXPECT = {
    "rootFontPx": (15.5, 16.5),
    "sidebarW": (250, 290),
    "brandFontPx": (18, 26),
    "newWinFontPx": (12, 16),
    "newWinPadY": (8, 14),
    "historyFontPx": (12, 16),
    "composerH": (36, 44),
    "noPageZoom": True,
}


PROBE_JS = r"""
() => {
  const cs = (el, prop) => el ? getComputedStyle(el)[prop] : null;
  const px = (v) => {
    if (!v) return null;
    const n = parseFloat(v);
    return Number.isFinite(n) ? n : null;
  };
  const root = document.documentElement;
  const sidebar = document.querySelector('.sidebar');
  const brand = document.querySelector('.brand');
  const btn = document.querySelector('.btn-new-window');
  const hist = document.querySelector('.history-item');
  const send = document.querySelector('.composer-send');
  const attach = document.querySelector('.composer-attach');
  const zoom = cs(root, 'zoom') || '1';
  const transform = cs(document.body, 'transform') || 'none';
  return {
    rootFontPx: px(cs(root, 'fontSize')),
    sidebarW: sidebar ? sidebar.getBoundingClientRect().width : null,
    brandFontPx: px(cs(brand, 'fontSize')),
    newWinFontPx: px(cs(btn, 'fontSize')),
    newWinPadY: btn ? (parseFloat(cs(btn, 'paddingTop')) || 0) : null,
    historyFontPx: px(cs(hist, 'fontSize')),
    composerH: send ? send.getBoundingClientRect().height : (attach ? attach.getBoundingClientRect().height : null),
    zoom,
    bodyTransform: transform,
    innerWidth: window.innerWidth,
    devicePixelRatio: window.devicePixelRatio,
  };
}
"""


def _in_range(name: str, val: Optional[float], lo: float, hi: float) -> Tuple[bool, str]:
    if val is None:
        return False, f"{name}: missing"
    ok = lo <= val <= hi
    return ok, f"{name}: {val:.2f} (expect {lo}-{hi}){' OK' if ok else ' FAIL'}"


def _probe_playwright(
    url: str,
    cookie: Optional[str] = None,
    email: Optional[str] = None,
    password: Optional[str] = None,
) -> Dict[str, Any]:
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        if cookie:
            name, _, value = cookie.partition("=")
            context.add_cookies(
                [
                    {
                        "name": name.strip(),
                        "value": value.strip(),
                        "url": url.rstrip("/") + "/",
                    }
                ]
            )
        page = context.new_page()
        page.goto(url.rstrip("/") + "/", wait_until="domcontentloaded", timeout=60000)
        if email and password:
            try:
                if "/login" in (page.url or ""):
                    page.fill("#email", email)
                    page.fill("#password", password)
                    page.click("#btn")
                    page.wait_for_url(lambda u: "/login" not in u, timeout=20000)
                    page.wait_for_timeout(800)
            except Exception:
                pass
        page.wait_for_timeout(500)
        data = page.evaluate(PROBE_JS)
        browser.close()
        return data


def _probe_fallback_static(url: str) -> Dict[str, Any]:
    """无 Playwright 时：至少检查 base.css / index 是否含紧凑变量。"""
    import urllib.request

    out: Dict[str, Any] = {"mode": "static-fallback", "rootFontPx": 16.0}
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/static/css/base.css", timeout=10) as r:
            base = r.read().decode("utf-8", "ignore")
        out["baseHas16"] = "font-size: 16px" in base.replace(" ", "")
        out["baseForbidsZoom"] = "禁止" in base or "zoom" in base.lower()
    except Exception as e:
        out["baseError"] = str(e)
        out["baseHas16"] = False
    try:
        with urllib.request.urlopen(url.rstrip("/") + "/static/index.html", timeout=10) as r:
            html = r.read().decode("utf-8", "ignore")
        out["indexCompactSidebar"] = "--sidebar-w: 272px" in html or "--sidebar-w:272px" in html.replace(" ", "")
        out["indexNoAppZoom"] = "--app-zoom" not in html
        out["indexHasDensityVars"] = "--ui-text:" in html or "--ui-text :" in html
    except Exception as e:
        out["indexError"] = str(e)
        out["indexCompactSidebar"] = False
        out["indexNoAppZoom"] = False
    return out


def check_metrics(label: str, m: Dict[str, Any]) -> bool:
    print(f"\n=== {label} ===")
    print(json.dumps(m, ensure_ascii=False, indent=2))
    if m.get("mode") == "static-fallback":
        ok = bool(m.get("baseHas16")) and bool(m.get("indexCompactSidebar")) and bool(m.get("indexNoAppZoom"))
        print("static checks:", "PASS" if ok else "FAIL")
        return ok

    # 未登录落到 /login 时主界面节点为空：改用静态规范检查
    if m.get("sidebarW") is None and m.get("brandFontPx") is None:
        print("  note: DOM 未见 .sidebar（可能未登录），改做静态规范检查")
        base_url = m.get("_base_url") or ""
        if base_url:
            fb = _probe_fallback_static(base_url)
            print(json.dumps(fb, ensure_ascii=False, indent=2))
            root_ok, root_msg = _in_range("rootFontPx", m.get("rootFontPx"), *EXPECT["rootFontPx"])
            print(("  [OK] " if root_ok else "  [FAIL] ") + root_msg)
            ok = (
                root_ok
                and bool(fb.get("baseHas16"))
                and bool(fb.get("indexCompactSidebar"))
                and bool(fb.get("indexNoAppZoom"))
            )
            print("combined:", "PASS" if ok else "FAIL")
            return ok

    rows = [
        _in_range("rootFontPx", m.get("rootFontPx"), *EXPECT["rootFontPx"]),
        _in_range("sidebarW", m.get("sidebarW"), *EXPECT["sidebarW"]),
        _in_range("brandFontPx", m.get("brandFontPx"), *EXPECT["brandFontPx"]),
        _in_range("newWinFontPx", m.get("newWinFontPx"), *EXPECT["newWinFontPx"]),
        _in_range("historyFontPx", m.get("historyFontPx"), *EXPECT["historyFontPx"]),
        _in_range("composerH", m.get("composerH"), *EXPECT["composerH"]),
    ]
    all_ok = True
    for ok, msg in rows:
        print(("  [OK] " if ok else "  [FAIL] ") + msg)
        all_ok = all_ok and ok

    zoom = str(m.get("zoom") or "1")
    transform = str(m.get("bodyTransform") or "none")
    try:
        zoom_f = float(zoom)
        zoom_ok = abs(zoom_f - 1.0) < 0.02
    except Exception:
        zoom_ok = zoom in ("1", "normal", "100%")
    no_scale = "scale(" not in transform.lower() or "scale(1)" in transform.lower()
    print(("  [OK] " if zoom_ok else "  [FAIL] ") + f"html zoom={zoom}")
    print(("  [OK] " if no_scale else "  [FAIL] ") + f"body transform={transform}")
    return all_ok and zoom_ok and no_scale


def compare(a: Dict[str, Any], b: Dict[str, Any], tol: float = 0.08) -> bool:
    print("\n=== local vs remote delta ===")
    keys = ["rootFontPx", "sidebarW", "brandFontPx", "newWinFontPx", "historyFontPx", "composerH"]
    ok = True
    for k in keys:
        va, vb = a.get(k), b.get(k)
        if va is None or vb is None:
            print(f"  - {k}: skip (missing)")
            continue
        base = max(abs(va), 1e-6)
        rel = abs(va - vb) / base
        good = rel <= tol
        print(("  [OK] " if good else "  [FAIL] ") + f"{k}: local={va:.2f} remote={vb:.2f} d={rel*100:.1f}%")
        ok = ok and good
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description="UI density / consistency check")
    ap.add_argument("--local", default="http://127.0.0.1:5100")
    ap.add_argument("--remote", default="", help="服务器基址，如 http://x.x.x.x:5100")
    ap.add_argument("--cookie", default="", help="可选登录 cookie，如 session=...")
    ap.add_argument("--email", default="", help="可选：用演示账号登录后再测主界面")
    ap.add_argument("--password", default="", help="配合 --email")
    args = ap.parse_args()

    use_pw = True
    try:
        import playwright  # noqa: F401
    except ImportError:
        use_pw = False
        print("提示: 未安装 playwright，将做静态资源回退检查。")
        print("完整检查请: pip install playwright && playwright install chromium")

    cookie = args.cookie or None

    def probe(url: str) -> Dict[str, Any]:
        if use_pw:
            try:
                data = _probe_playwright(
                    url,
                    cookie=cookie,
                    email=args.email or None,
                    password=args.password or None,
                )
                data["_base_url"] = url
                return data
            except Exception as e:
                print("Playwright 探测失败，回退静态检查:", e)
        data = _probe_fallback_static(url)
        data["_base_url"] = url
        return data

    local = probe(args.local)
    ok_local = check_metrics("LOCAL " + args.local, local)
    ok_remote = True
    ok_cmp = True
    if args.remote:
        remote = probe(args.remote)
        ok_remote = check_metrics("REMOTE " + args.remote, remote)
        if local.get("mode") != "static-fallback" and remote.get("mode") != "static-fallback":
            if local.get("sidebarW") is not None and remote.get("sidebarW") is not None:
                ok_cmp = compare(local, remote)
            else:
                print("\n=== local vs remote ===")
                print("  skip DOM compare (need login); comparing static flags")
                ok_cmp = (
                    bool(_probe_fallback_static(args.local).get("indexCompactSidebar"))
                    and bool(_probe_fallback_static(args.remote).get("indexCompactSidebar"))
                )

    print("\n======== SUMMARY ========")
    print("local :", "PASS" if ok_local else "FAIL")
    if args.remote:
        print("remote:", "PASS" if ok_remote else "FAIL")
        print("match :", "PASS" if ok_cmp else "FAIL")
    passed = ok_local and ok_remote and ok_cmp
    print("result:", "PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
