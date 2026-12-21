# -*- coding: utf-8 -*-
"""线上核对上传限制（最多 10 个文件 / 单个 ≤ 300MB / 单次总量 ≤ 3000MB）。

服务端 `services/upload_policy.py` 是唯一真源，前端从 `/api/upload/policy` 拉同一份做预检，
所以这个脚本只验服务端：策略值对不对、超限时是不是真的拒了、没超时是不是真的放行。

用法:
    python scripts/check_upload_limits.py [base_url] [email] [password]
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import sys
import urllib.error
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5500").rstrip("/")
EMAIL = sys.argv[2] if len(sys.argv) > 2 else "demo@qq.com"
PWD = sys.argv[3] if len(sys.argv) > 3 else "Demo1234"

MB = 1024 * 1024

_cj = http.cookiejar.CookieJar()
_opener = urllib.request.build_opener(
    urllib.request.ProxyHandler({}),
    urllib.request.HTTPCookieProcessor(_cj),
)

RESULTS = []
CREATED: list = []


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
    print(f"  {'OK ' if ok else '!! '}{name}" + (f"  → {detail[:220]}" if detail else ""))
    return ok


def login():
    code, text = req("/api/auth/login", "POST", {"email": EMAIL, "password": PWD})
    if code != 200:
        print("登录失败：", code, text[:200])
        sys.exit(2)
    print(f"  登录成功（{EMAIL}）")


def upload(files, timeout=300):
    """:param files: [(filename, bytes), ...]"""
    boundary = "----lim" + uuid.uuid4().hex
    parts = []
    for name, raw in files:
        head = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="files"; filename="{name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        parts.append(head)
        parts.append(raw)
        parts.append(b"\r\n")
    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    headers = {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "X-CSRF-Token": _csrf(),
    }
    r = urllib.request.Request(
        BASE + "/api/upload/batch?no_zip=1",
        data=b"".join(parts),
        headers=headers,
        method="POST",
    )
    try:
        with _opener.open(r, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def main():
    login()

    # 1) 策略值（前端预检也用这一份）
    code, text = req("/api/upload/policy")
    pol = {}
    try:
        pol = (json.loads(text).get("policy") or {})
    except Exception:  # noqa: BLE001
        pass
    print(f"\n[1] /api/upload/policy → {json.dumps(pol, ensure_ascii=False)[:160]}")
    check("单个文件上限 = 300MB", pol.get("max_file_mb") == 300, str(pol.get("max_file_mb")))
    check("单次最多文件数 = 10", pol.get("max_files") == 10, str(pol.get("max_files")))
    check("单次总量上限 = 3000MB（= 10 × 300MB）", pol.get("max_total_mb") == 3000,
          str(pol.get("max_total_mb")))

    # 2) 第 11 个必须被拒（拒绝发生在写盘之前，不会留下垃圾文件）
    files = [(f"lim_{i}.txt", b"hello") for i in range(11)]
    code, text = upload(files)
    try:
        j = json.loads(text)
    except Exception:  # noqa: BLE001
        j = {}
    print(f"\n[2] 传 11 个小文件 → HTTP {code}: {(j.get('error') or text)[:120]}")
    check("传 11 个文件被拒", j.get("code") == "too_many", j.get("code") or str(code))
    check("提示里写清了上限", "10" in (j.get("error") or ""), j.get("error") or "")

    # 3a) 51MB 单文件必须放行（单文件上限已从 50MB 上调到 300MB，覆盖 YOLO 等模型权重）
    code, text = upload([("lim_big.bin", b"\0" * (51 * MB))], timeout=600)
    try:
        j = json.loads(text)
    except Exception:  # noqa: BLE001
        j = {}
    print(f"\n[3a] 传 51MB 单文件 → HTTP {code}: {(j.get('error') or text)[:110]}")
    check("51MB 单文件放行（模型权重场景）", bool(j.get("ok")) and code == 200,
          j.get("code") or f"HTTP {code}")
    if j.get("path"):
        CREATED.append(os.path.basename(j["path"]))

    # 3b) 超过 300MB 必须被拒（301MB：靠 Content-Length 在写盘前就拒，不实际传输 301MB）
    code, text = upload([("lim_huge.bin", b"\0" * (301 * MB))], timeout=600)
    try:
        j = json.loads(text)
    except Exception:  # noqa: BLE001
        j = {}
    print(f"\n[3b] 传 301MB 单文件 → HTTP {code}: {(j.get('error') or text)[:110]}")
    check("301MB 单文件被拒", j.get("code") in ("file_too_big", "total_too_big")
          or code == 413, j.get("code") or str(code))

    # 4) 正好 10 个必须放行
    names = [f"lim_ok_{i}.txt" for i in range(10)]
    code, text = upload([(n, b"hello AgentForge") for n in names])
    try:
        j = json.loads(text)
    except Exception:  # noqa: BLE001
        j = {}
    got = j.get("files") or []
    print(f"\n[4] 传 10 个小文件 → HTTP {code}，落盘 {len(got)} 个")
    check("正好 10 个文件放行", bool(j.get("ok")) and len(got) == 10,
          f"ok={j.get('ok')} n={len(got)}")

    if got:
        CREATED.extend(names)
        print("  注意：以下测试文件已落在 uploads 目录，可按需清理：")
        for n in names:
            print(f"    workspace/users/<uid>/uploads/{n}")

    bad = [n for ok, n, _ in RESULTS if not ok]
    print(f"\n结果: {len(RESULTS) - len(bad)}/{len(RESULTS)} 通过")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
