# -*- coding: utf-8 -*-
"""
多轮对话附件复用 · 线上端到端验收。

复现用户反馈的场景：
  第 1 轮：带两个附件（内容稿 + 模板）要求按模板编写
  第 2 轮：只说「重新按照模板编写」，不带附件
期望：第 2 轮不应要求用户重新上传，而应沿用第 1 轮的附件直接干活。

用法：
  python scripts/check_attach_carryover_e2e.py [base] [email] [pwd]

坑备记：服务端开了 CSRF 双 Cookie 校验，所有 POST /api/* 必须带 X-CSRF-Token，
缺失时先返回 403、未读完请求体导致连接被重置（表现为 ConnectionResetError）。
"""
from __future__ import annotations

import http.cookiejar
import json
import sys
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5500").rstrip("/")
EMAIL = sys.argv[2] if len(sys.argv) > 2 else "demo@qq.com"
PWD = sys.argv[3] if len(sys.argv) > 3 else "Demo1234"

SRC = Path(r"D:\a\实验七.docx")
TPL = Path(r"D:\a\实验七模板.docx")

PASS, FAIL = [], []


def check(ok: bool, label: str, detail: str = "") -> None:
    (PASS if ok else FAIL).append(label)
    print(f"  {'OK ' if ok else 'FAIL'} {label}" + (f"  → {detail}" if detail else ""))


_DOCX_CT = (
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
)


class Client:
    def __init__(self, base: str) -> None:
        self.base = base
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self.cj),
        )

    # ── 基础 ──────────────────────────────────────────────────────────
    def csrf(self) -> str:
        for c in self.cj:
            if c.name == "csrf_token":
                return c.value
        return ""

    def _open(self, req, timeout=180):
        try:
            with self.opener.open(req, timeout=timeout) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def login(self) -> bool:
        body = json.dumps({"email": EMAIL, "password": PWD}).encode()
        req = urllib.request.Request(
            self.base + "/api/auth/login",
            data=body,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
            method="POST",
        )
        code, _ = self._open(req, timeout=60)
        return code == 200

    def upload(self, p: Path) -> dict:
        boundary = "----wb" + uuid.uuid4().hex
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="{p.name}"\r\n'
            f"Content-Type: {_DOCX_CT}\r\n\r\n"
        ).encode("utf-8")
        tail = f"\r\n--{boundary}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            self.base + "/api/upload/batch?no_zip=1",
            data=head + p.read_bytes() + tail,
            headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "X-CSRF-Token": self.csrf(),
                "Accept": "application/json",
            },
            method="POST",
        )
        code, text = self._open(req, timeout=180)
        try:
            j = json.loads(text)
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": f"HTTP {code}: {text[:200]}"}
        j["_http"] = code
        return j

    def chat_stream(self, message: str, history=None, mode: str = "single",
                    session_id: str = "") -> dict:
        payload = {"message": message, "mode": mode}
        if history is not None:
            payload["history"] = history
        if session_id:
            payload["session_id"] = session_id
        req = urllib.request.Request(
            self.base + "/api/chat/stream",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "X-CSRF-Token": self.csrf(),
                "Accept": "text/event-stream",
            },
            method="POST",
        )
        events, history_out, reply = [], None, ""
        try:
            with self.opener.open(req, timeout=300) as r:
                for raw in r:
                    line = raw.decode("utf-8", "ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].strip())
                    except Exception:  # noqa: BLE001
                        continue
                    events.append(ev)
                    if ev.get("type") == "final":
                        history_out = ev.get("history")
                        reply = ev.get("reply") or ""
        except urllib.error.HTTPError as e:
            reply = f"HTTP {e.code}: " + e.read().decode("utf-8", "replace")[:200]
        return {"events": events, "history": history_out, "reply": reply}


def main() -> int:
    c = Client(BASE)
    print("=== 0. 登录 ===")
    if not c.login():
        print("登录失败，终止")
        return 2
    check(True, "登录成功")
    sid = "carryover-" + uuid.uuid4().hex[:8]

    print("\n=== 1. 上传内容稿 + 模板 ===")
    if not SRC.exists() or not TPL.exists():
        print(f"缺少本地样本：{SRC} / {TPL}")
        return 2
    r1 = c.upload(SRC)
    r2 = c.upload(TPL)
    p_src = (r1.get("files") or [{}])[0].get("path") or r1.get("path") or ""
    p_tpl = (r2.get("files") or [{}])[0].get("path") or r2.get("path") or ""
    check(bool(p_src), "内容稿上传", str(p_src) or json.dumps(r1, ensure_ascii=False)[:200])
    check(bool(p_tpl), "模板上传", str(p_tpl) or json.dumps(r2, ensure_ascii=False)[:200])
    if not (p_src and p_tpl):
        return 2

    print("\n=== 2. 第 1 轮：带附件的请求 ===")
    msg1 = f"按模板编写\n文件路径: {p_src}\n文件路径: {p_tpl}"
    t1 = c.chat_stream(msg1, session_id=sid)
    e1 = [e for e in t1["events"] if e.get("type") == "attachment"]
    check(bool(e1), "第 1 轮注入了附件上下文",
          f"{e1[0].get('count') if e1 else 0} 个，inferred={e1[0].get('inferred') if e1 else '?'}")
    if e1:
        check(e1[0].get("inferred") is False, "第 1 轮 inferred 应为 False")

    print("\n=== 3. 第 2 轮：不带附件，只说「重新按照模板编写」 ===")
    hist = t1["history"] or []
    check(len(hist) >= 2, "第 1 轮返回了可回传的 history", f"{len(hist)} 条")
    t2 = c.chat_stream("重新按照模板编写", history=hist, session_id=sid)
    e2 = [e for e in t2["events"] if e.get("type") == "attachment"]
    check(bool(e2), "第 2 轮仍注入了附件上下文（继承成功）",
          f"{e2[0].get('count') if e2 else 0} 个")
    if e2:
        check(e2[0].get("inferred") is True, "第 2 轮 inferred 应为 True（标记为继承）")
        names = [f.get("name") for f in (e2[0].get("files") or [])]
        check(len(names) >= 2, "继承到 2 个文件", str(names))
    print(f"  第 2 轮回复: {(t2['reply'] or '')[:300]}")

    print("\n=== 4. 第 2 轮回复不应要求重新上传 ===")
    bad_kw = ("请把", "上传给我", "都上传", "请上传", "请提供文件", "需要您上传", "重新上传")
    hit = [k for k in bad_kw if k in (t2["reply"] or "")]
    check(not hit, "回复未要求用户重新上传", f"命中: {hit}" if hit else "")

    print("\n=== 5. 单次请求自带附件时不受影响（回归） ===")
    t3 = c.chat_stream(f"再看下这个\n文件路径: {p_src}", session_id=sid + "b")
    e3 = [e for e in t3["events"] if e.get("type") == "attachment"]
    check(bool(e3) and e3[0].get("inferred") is False, "本轮自带附件 → inferred=False")

    print("\n=== 汇总 ===")
    print(f"通过 {len(PASS)}/{len(PASS)+len(FAIL)}")
    for f in FAIL:
        print("  失败:", f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
