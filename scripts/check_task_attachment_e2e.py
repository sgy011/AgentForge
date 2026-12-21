# -*- coding: utf-8 -*-
"""
「任务 + 附件一起发送」上下文联系能力 · 线上端到端体检。

要验的不是「能不能读到文件」（那由 services/attachment_context.py 负责，已另有测试），
而是**同轮任务与附件是否真的被模型关联起来执行**：

  A 单附件 + 任务        → 回复必须落在真实内容上，不能瞎编/说读不到
  B 双附件 + 同源文件 ●源在前 → fill_word_template 的 source/template 角色不能反
  C 双附件 ●模板在前    → 顺序反转后角色依然正确（不依赖上传顺序）
  D 跨轮后续指令        → 第 2 轮「导出成 PDF」应接着上一轮产物干，而不是要重传

用法：
  python scripts/check_task_attachment_e2e.py [base] [email] [pwd]

坑备记：POST /api/* 需 CookieJar + X-CSRF-Token，否则 ConnectionResetError(10054)。
"""
from __future__ import annotations

import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5500").rstrip("/")
EMAIL = sys.argv[2] if len(sys.argv) > 2 else "demo@qq.com"
PWD = sys.argv[3] if len(sys.argv) > 3 else "Demo1234"

SRC = Path(r"D:\a\实验七.docx")
TPL = Path(r"D:\a\实验七模板.docx")

DOCX_CT = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

PASS, FAIL = [], []


def check(ok: bool, label: str, detail: str = "") -> None:
    (PASS if ok else FAIL).append(label)
    print(f"  {'OK  ' if ok else 'FAIL'} {label}" + (f"  → {detail}" if detail else ""))


class Client:
    def __init__(self, base: str) -> None:
        self.base = base
        self.cj = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self.cj),
        )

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
        req = urllib.request.Request(
            self.base + "/api/auth/login",
            data=json.dumps({"email": EMAIL, "password": PWD}).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        return self._open(req, timeout=60)[0] == 200

    def upload(self, p: Path) -> dict:
        b = "----wb" + uuid.uuid4().hex
        head = (
            f"--{b}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="{p.name}"\r\n'
            f"Content-Type: {DOCX_CT}\r\n\r\n"
        ).encode("utf-8")
        tail = f"\r\n--{b}--\r\n".encode("utf-8")
        req = urllib.request.Request(
            self.base + "/api/upload/batch?no_zip=1",
            data=head + p.read_bytes() + tail,
            headers={
                "Content-Type": f"multipart/form-data; boundary={b}",
                "X-CSRF-Token": self.csrf(),
            },
            method="POST",
        )
        code, text = self._open(req, timeout=180)
        try:
            j = json.loads(text)
        except Exception:  # noqa: BLE001
            return {"ok": False, "error": f"HTTP {code} {text[:200]}"}
        return j

    def chat(self, message: str, history=None, session_id: str = "") -> dict:
        payload = {"message": message, "mode": "single"}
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
            },
            method="POST",
        )
        events, reply, trace, hist = [], "", None, None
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
                    if ev.get("type") == "replace":
                        reply = ev.get("text") or reply
                    if ev.get("type") == "final":
                        reply = ev.get("reply") or reply
                        trace = ev.get("tool_trace")
                        hist = ev.get("history")
        except urllib.error.HTTPError as e:
            reply = f"HTTP {e.code}: " + e.read().decode("utf-8", "replace")[:200]
        return {"events": events, "reply": reply, "trace": trace, "history": hist}


def tool_calls_of(res: dict, name: str) -> list[dict]:
    """取出某工具的所有调用参数（优先 tool_trace，回退 tool_start 事件）。

    arguments 在不同链路上可能是 dict，也可能是 JSON 字符串，这里统一成 dict。
    """

    def _as_dict(v) -> dict:
        if isinstance(v, dict):
            return v
        if isinstance(v, str) and v.strip():
            try:
                d = json.loads(v)
                return d if isinstance(d, dict) else {}
            except Exception:  # noqa: BLE001
                return {}
        if isinstance(v, list):
            return {"file_paths": v}
        return {}

    out = []
    for t in res.get("trace") or []:
        if t.get("tool") == name:
            out.append(_as_dict(t.get("arguments")))
    if not out:
        for e in res.get("events") or []:
            if e.get("type") == "tool_start" and e.get("tool") == name:
                out.append(_as_dict(e.get("arguments")))
    return out


def main() -> int:
    if not SRC.exists() or not TPL.exists():
        print(f"缺少本地样本：{SRC} / {TPL}")
        return 2

    c = Client(BASE)
    print("=== 0. 登录 + 上传素材 ===")
    if not c.login():
        print("登录失败，终止")
        return 2
    check(True, "登录成功")

    # 每次跑用不同后缀，避免服务端同名复用影响判断
    tag = uuid.uuid4().hex[:6]
    r_src = c.upload(SRC)
    r_tpl = c.upload(TPL)
    p_src = (r_src.get("files") or [{}])[0].get("path") or ""
    p_tpl = (r_tpl.get("files") or [{}])[0].get("path") or ""
    n_src, n_tpl = Path(p_src).name, Path(p_tpl).name
    check(bool(p_src and p_tpl), "素材上传", f"{n_src} / {n_tpl}")
    if not (p_src and p_tpl):
        print(json.dumps(r_src, ensure_ascii=False)[:300])
        print(json.dumps(r_tpl, ensure_ascii=False)[:300])
        return 2

    # ── A. 单附件 + 任务：必须落在真实内容上 ───────────────────────
    print("\n=== A. 单附件 + 任务（内容是否真的被用上） ===")
    t0 = time.time()
    ra = c.chat(f"这份实验报告做的是哪个实验？给出结论要点\n文件路径: {p_src}",
                session_id=f"ctxa-{tag}")
    check(bool(ra["reply"]), "A 有回复", f"{time.time()-t0:.1f}s")
    bad_a = ("无法读取", "读不到", "没有提供", "请上传", "看不到内容")
    hit_a = [k for k in bad_a if k in ra["reply"]]
    check(not hit_a, "A 未声称读不到文件", f"命中: {hit_a}" if hit_a else "")
    check(len(ra["reply"]) > 40, "A 回复有实质内容", f"{len(ra['reply'])} 字")
    print(f"  回复: {ra['reply'][:260]}")

    # ── B. 双附件 + 源在前：角色不能反 ─────────────────────────────
    print("\n=== B. 双附件 ●源在前：'按模板编写' 角色绑定 ===")
    rb = c.chat(
        f"按模板编写\n文件路径: {p_src}\n文件路径: {p_tpl}",
        session_id=f"ctxb-{tag}",
    )
    calls_b = tool_calls_of(rb, "fill_word_template")
    check(bool(calls_b), "B 调用了 fill_word_template",
          f"{[x.get('tool') for x in (rb['trace'] or [])]}")
    if calls_b:
        a0 = calls_b[0]
        ok_src = str(a0.get("source_path") or "").find(n_src) >= 0 or (
            isinstance(a0.get("file_paths"), list)
            and str(a0["file_paths"][0]).find(n_src) >= 0
        )
        ok_tpl = str(a0.get("template_path") or "").find(n_tpl) >= 0 or (
            isinstance(a0.get("file_paths"), list)
            and len(a0["file_paths"]) > 1
            and str(a0["file_paths"][1]).find(n_tpl) >= 0
        )
        check(ok_src, "B source_path=内容稿", str(a0.get("source_path") or a0.get("file_paths")))
        check(ok_tpl, "B template_path=模板", str(a0.get("template_path") or a0.get("file_paths")))
    hit_b = [k for k in ("请上传", "都上传", "请提供文件") if k in rb["reply"]]
    check(not hit_b, "B 未要求重新上传", f"命中: {hit_b}" if hit_b else "")
    print(f"  回复: {rb['reply'][:200]}")

    # ── C. 双附件 ●模板在前：顺序反转仍正确 ────────────────────────
    print("\n=== C. 双附件 ●模板在前（顺序反转） ===")
    rc = c.chat(
        f"把我的内容按这个模板重新整理成一份\n文件路径: {p_tpl}\n文件路径: {p_src}",
        session_id=f"ctxc-{tag}",
    )
    calls_c = tool_calls_of(rc, "fill_word_template")
    check(bool(calls_c), "C 调用了 fill_word_template",
          f"{[x.get('tool') for x in (rc['trace'] or [])]}")
    if calls_c:
        a0 = calls_c[0]
        ok_src = str(a0.get("source_path") or "").find(n_src) >= 0
        ok_tpl = str(a0.get("template_path") or "").find(n_tpl) >= 0
        check(ok_src, "C 顺序反转后 source 仍正确", str(a0.get("source_path")))
        check(ok_tpl, "C 顺序反转后 template 仍正确", str(a0.get("template_path")))
    print(f"  回复: {rc['reply'][:200]}")

    # ── D. 跨轮：第 2 轮指令接着上一轮产物继续 ────────────────────
    print("\n=== D. 第 2 轮裸指令「导出成 PDF」是否接着上一轮产物 ===")
    hist_d = rc.get("history") or []
    if len(hist_d) < 2:
        check(False, "D 取到可回传 history", f"仅 {len(hist_d)} 条")
    else:
        rd = c.chat("把它导出成 PDF", history=hist_d, session_id=f"ctxc-{tag}")
        tools_d = [x.get("tool") for x in (rd.get("trace") or [])]
        names_d = [e.get("tool") for e in rd["events"] if e.get("type") == "tool_start"]
        used = tools_d or names_d
        check(bool(used), "D 触发了工具", str(used))
        check("export_word_pdf" in (used or []), "D 调用 export_word_pdf", str(used))
        # 反向守卫：明确的续作指令必须拿到全文（mode=full），不能被降级成清单
        ev_dd = [e for e in rd["events"] if e.get("type") == "attachment"]
        modes_d = {(e.get("mode") or "full") for e in ev_dd}
        check(
            not ev_dd or modes_d == {"full"},
            "D 续作指令拿到的是全文注入",
            f"mode={modes_d or '-'}",
        )
        hit_d = [k for k in ("请上传", "重新上传", "请提供文件") if k in rd["reply"]]
        check(not hit_d, "D 未要求重传", f"命中: {hit_d}" if hit_d else "")
        print(f"  回复: {rd['reply'][:200]}")

    # ── E. 反例：全新话题不应被强塞上一轮附件 ────────────────────
    print("\n=== E. 反例：无关话题是否误继承上一轮附件（纯知识问答） ===")
    hist_e = rb.get("history") or []
    if len(hist_e) < 2:
        check(False, "E 取到可回传 history", f"仅 {len(hist_e)} 条")
    else:
        re_ = c.chat("Python 里 list 和 tuple 的区别是什么？",
                     history=hist_e, session_id=f"ctxe-{tag}")
        ev_e = [e for e in re_["events"] if e.get("type") == "attachment"]
        # 期望：保留文件清单（用户不必重传），但**不得注入正文** → mode=listing
        modes = {(e.get("mode") or "full") for e in ev_e}
        check(
            not ev_e or modes == {"listing"},
            "E 纯问答只列清单不注正文",
            f"注入 {ev_e[0].get('count') if ev_e else 0} 个，mode={modes or '-'}",
        )
        check(bool(ev_e), "E 仍保留文件清单（不必重传）",
              f"{ev_e[0].get('count') if ev_e else 0} 个")
        print(f"  回复: {re_['reply'][:160]}")

    print("\n=== 汇总 ===")
    print(f"通过 {len(PASS)}/{len(PASS)+len(FAIL)}")
    for f in FAIL:
        print("  失败:", f)
    return 0 if not FAIL else 1


if __name__ == "__main__":
    raise SystemExit(main())
