# -*- coding: utf-8 -*-
"""线上核对「续作必须继续交付文档」。

复现场景（2026-10-08 用户截图）：
    第 1 轮：整理成讲义并导出 → 拿到《xxx.docx》
    第 2 轮：「要有导航栏点击跳转相关知识」
第 2 轮消息里没有 Word/HTML/导出 字样。修复前交付意图只看当轮，判成
「用户不要文件」，执行层被明确要求不要落盘 → 用户只收到一段带目录的文字。

通过标准：两轮都给出可下载文件路径；第 2 轮不得出现「未通过自动验收」。

用法:
    python scripts/check_export_followup_e2e.py [base_url] [email] [password]
"""
from __future__ import annotations

import http.cookiejar
import json
import re
import sys
import time
import urllib.error
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5500").rstrip("/")
EMAIL = sys.argv[2] if len(sys.argv) > 2 else "demo@qq.com"
PWD = sys.argv[3] if len(sys.argv) > 3 else "Demo1234"

FIRST_Q = "把快速排序的核心要点整理成一份简短学习笔记，导出成 Word 文档给我"
FOLLOW_Q = "要有导航栏点击跳转相关知识"

_cj = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPCookieProcessor(_cj),
)

RESULTS = []

#: 回复里出现这些，说明真的给了可下载成品
_DL_RE = re.compile(r"downloads[/\\][^\s`\"'<>|)\]]+\.(?:docx|doc|html?|pdf)", re.I)


def _csrf():
    for c in _cj:
        if c.name == "csrf_token":
            return c.value
    return ""


def req(path, method="GET", body=None, timeout=120):
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
        headers["X-CSRF-Token"] = _csrf()
    r = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with _opener.open(r, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def check(name, ok, detail=""):
    RESULTS.append((ok, name, detail))
    print(f"  {'OK ' if ok else '!! '}{name}" + (f"  → {detail[:220]}" if detail else ""))
    return ok


def login():
    code, text = req("/api/auth/login", "POST", {"email": EMAIL, "password": PWD})
    if code != 200:
        print("登录失败：", code, text[:200])
        sys.exit(2)
    print(f"  登录成功（{EMAIL}）")


def stream(message, session_id, history=None, timeout=900):
    """逐行读 SSE（requests 的 iter_content 会在分块边界卡住，别换）。"""
    body = {"message": message, "session_id": session_id, "mode": "cosight"}
    if history:
        # 与前端一致：显式回传历史。线上 uvicorn 有 2 个 worker，
        # 服务端 _SESSIONS 是进程内的，只靠它跨轮会随机丢历史。
        body["history"] = history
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


def _paths(reply: str):
    return sorted(set(m.group(0) for m in _DL_RE.finditer(reply.replace("\\", "/"))))


def turn(label, q, session_id, history=None):
    print(f"\n[{label}] {q}")
    events, dt = stream(q, session_id, history=history)
    verify = [e for e in events if e.get("type") == "verify"]
    finals = [e for e in events if e.get("type") == "final"]
    errors = [e for e in events if e.get("type") == "error"]
    print(f"  用时 {dt:.1f}s｜验收动作: {[v.get('action') for v in verify]}")
    for v in verify:
        print(f"    - {v.get('action')} | {v.get('summary', '')}")
    if errors:
        print(f"  错误: {errors[:1]}")
    reply = finals[0].get("reply", "") if finals else ""
    tail = reply.strip().replace("\n", " ")[-160:]
    print(f"  回复结尾：…{tail}")
    new_history = finals[0].get("history") if finals else None
    return reply, verify, bool(finals), bool(errors), new_history


def main():
    login()
    sid = "followup-" + uuid.uuid4().hex[:8]

    reply1, verify1, final1, err1, hist1 = turn("第1轮", FIRST_Q, sid)
    check("第1轮流式未报错", not err1)
    check("第1轮收到最终回复", final1)
    p1 = _paths(reply1)
    check("第1轮给出了下载文件", bool(p1), str(p1))
    check("第1轮的历史里带上了交付证据", bool(hist1 and _paths(json.dumps(hist1, ensure_ascii=False))),
          str((hist1 or [])[-1:])[:160])

    reply2, verify2, final2, err2, _h2 = turn(
        "第2轮·续作", FOLLOW_Q, sid, history=hist1 if hist1 else None
    )
    check("第2轮流式未报错", not err2)
    check("第2轮收到最终回复", final2)
    p2 = _paths(reply2)
    check("★ 续作仍然真的产出了文档（修复前这里是空的）", bool(p2), str(p2))
    check("第2轮没有降级说明（交付验收应通过）", "未通过自动验收" not in reply2)
    check(
        "第2轮不是「只描述改了啥」的空交付",
        len(reply2.strip()) > 0 and (bool(p2) or "下载" in reply2),
        f"{len(reply2)} 字",
    )

    bad = [n for ok, n, _ in RESULTS if not ok]
    print(f"\n结果: {len(RESULTS) - len(bad)}/{len(RESULTS)} 通过")
    for n in bad:
        print(f"  未通过：{n}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
