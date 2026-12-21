# -*- coding: utf-8 -*-
"""安全加固验收脚本（P0-1 上传限制 / P0-3 会话安全 / P0-4 响应头 / P0-5 限流）。

脚本会自动临时改写 .env 来验证「非默认配置」下的行为，并在 finally 中还原。

用法：
    python scripts/verify_security_hardening.py
    python scripts/verify_security_hardening.py --port 5420
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

ENV = ROOT / ".env"
ENV_BAK = ROOT / ".env.verify_bak"
PASS, FAIL = [], []


def check(name: str, cond: bool, detail: str = "") -> None:
    (PASS if cond else FAIL).append(name)
    print(f"  {'✅' if cond else '❌'} {name}" + (f"  → {detail}" if detail else ""))


# ──────────────────────────────────────────────────────────────
# 服务生命周期
# ──────────────────────────────────────────────────────────────
def wait_ready(port: int, timeout: float = 90.0) -> bool:
    import httpx
    t0 = time.time()
    while time.time() - t0 < timeout:
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/api/health", timeout=4.0, trust_env=False)
            if r.status_code < 500:
                return True
        except Exception:
            time.sleep(0.7)
    return False


class Server:
    def __init__(self, port: int):
        self.port = port
        self.proc = None
        self.log = ROOT / "logs" / f"_verify_sec_{port}.log"
        self.log.parent.mkdir(exist_ok=True)
        self._fh = None

    def __enter__(self):
        self._fh = open(self.log, "w", encoding="utf-8", errors="replace")
        # 与生产启动命令保持一致（--no-server-header 才能去掉 server: uvicorn）
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "asgi:app", "--host", "127.0.0.1",
             "--port", str(self.port), "--log-level", "warning", "--no-server-header"],
            cwd=str(ROOT), stdout=self._fh, stderr=subprocess.STDOUT,
        )
        self.ok = wait_ready(self.port)
        return self

    def __exit__(self, *exc):
        if self.proc:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=12)
            except Exception:
                self.proc.kill()
        if self._fh:
            self._fh.close()
        return False

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}"


# ──────────────────────────────────────────────────────────────
# .env 读写
# ──────────────────────────────────────────────────────────────
def env_set(pairs: dict) -> None:
    lines = ENV.read_text(encoding="utf-8").splitlines()
    for k, v in pairs.items():
        newline = f"{k}={v}"
        for i, ln in enumerate(lines):
            if re.match(rf"^\s*{re.escape(k)}\s*=", ln):
                lines[i] = newline
                break
        else:
            lines.append(newline)
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def env_unset(keys) -> None:
    lines = [ln for ln in ENV.read_text(encoding="utf-8").splitlines()
             if not any(re.match(rf"^\s*{re.escape(k)}\s*=", ln) for k in keys)]
    ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")


def backup_env() -> None:
    if not ENV_BAK.exists():
        ENV_BAK.write_bytes(ENV.read_bytes())


def restore_env() -> None:
    if ENV_BAK.exists():
        ENV.write_bytes(ENV_BAK.read_bytes())
        ENV_BAK.unlink()


# ──────────────────────────────────────────────────────────────
# P0-3：SECRET_KEY 缺失必须启动失败
# ──────────────────────────────────────────────────────────────
def part_secret_key() -> None:
    print("\n【P0-3a】SECRET_KEY 缺失/默认值时禁止静默启动")
    src = ENV.read_text(encoding="utf-8")
    code = (
        "import sys;sys.path.insert(0,'.');"
        "import config;print('STARTED', config.SECRET_KEY)"
    )
    try:
        # 1) 完全没有 AGENT_SECRET_KEY
        lines = [ln for ln in src.splitlines()
                 if not re.match(r"^\s*(AGENT_SECRET_KEY|SECRET_KEY)\s*=", ln)]
        lines.append("AGENT_DEBUG=0")
        ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
        p = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=120)
        err = (p.stderr or "") + (p.stdout or "")
        check("未配置密钥时拒绝启动（非 0 退出）", p.returncode != 0, f"exit={p.returncode}")
        check("给出明确的中文提示", "AGENT_SECRET_KEY" in err, err.strip().splitlines()[-1][:70] if err.strip() else "")

        # 2) 显式使用开发默认密钥
        lines = [ln for ln in src.splitlines()
                 if not re.match(r"^\s*(AGENT_SECRET_KEY|SECRET_KEY)\s*=", ln)]
        lines += ["AGENT_DEBUG=0", "AGENT_SECRET_KEY=yunzhan-agent-dev-secret"]
        ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
        p = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=120)
        check("开发默认密钥被拒绝", p.returncode != 0, f"exit={p.returncode}")

        # 3) 调试模式下允许默认值（不能把开发体验彻底堵死）
        lines = [ln for ln in src.splitlines()
                 if not re.match(r"^\s*(AGENT_SECRET_KEY|SECRET_KEY)\s*=", ln)]
        lines.append("AGENT_DEBUG=1")
        ENV.write_text("\n".join(lines) + "\n", encoding="utf-8")
        p = subprocess.run([sys.executable, "-c", code], cwd=str(ROOT),
                           capture_output=True, text=True, timeout=120)
        check("AGENT_DEBUG=1 时允许默认密钥", p.returncode == 0 and "STARTED" in p.stdout)
    finally:
        ENV.write_text(src, encoding="utf-8")


# ──────────────────────────────────────────────────────────────
# 默认配置：安全响应头 + 限流
# ──────────────────────────────────────────────────────────────
def part_headers_and_rate(port: int) -> None:
    print(f"\n【P0-4】安全响应头（端口 {port}）")
    import httpx

    with Server(port) as srv:
        if not srv.ok:
            check("服务启动", False, f"见 {srv.log}")
            return
        check("服务启动", True)
        with httpx.Client(base_url=srv.base, timeout=40.0, trust_env=False) as c:
            for path in ("/login", "/api/health"):
                r = c.get(path)
                h = {k.lower(): v for k, v in r.headers.items()}
                check(f"{path} 返回 X-Content-Type-Options", h.get("x-content-type-options") == "nosniff")
                check(f"{path} 返回 X-Frame-Options", bool(h.get("x-frame-options")), h.get("x-frame-options", ""))
                check(f"{path} 返回 Referrer-Policy", bool(h.get("referrer-policy")), h.get("referrer-policy", ""))
                check(f"{path} 返回 Content-Security-Policy", "frame-ancestors" in h.get("content-security-policy", ""))
                check(f"{path} 隐藏 server 头", h.get("server") != "uvicorn", f"server={h.get('server')!r}")

            r = c.get("/api/health")
            check("Health 业务不受影响", r.status_code == 200 and r.json().get("ok") is True)

    print(f"\n【P0-5】认证接口限流（端口 {port}）")
    with Server(port) as srv:
        if not srv.ok:
            check("服务启动（限流阶段）", False, f"见 {srv.log}")
            return
        with httpx.Client(base_url=srv.base, timeout=40.0, trust_env=False) as c:
            codes = []
            for i in range(14):
                r = c.post("/api/auth/login",
                           json={"email": f"nobody{i}@example.com", "password": "x"})
                codes.append(r.status_code)
            check("登录接口出现 429（限流生效）", 429 in codes, f"codes={codes}")
            idx = codes.index(429) if 429 in codes else -1
            check("限流阈值约为 10 次/分钟", idx == -1 or 8 <= idx <= 11, f"第 {idx+1} 次开始 429")
            r = c.post("/api/auth/login", json={"email": "x@x.com", "password": "x"})
            h = {k.lower(): v for k, v in r.headers.items()}
            check("429 响应也带安全响应头（最外层生效）",
                  r.status_code == 429 and h.get("x-content-type-options") == "nosniff",
                  f"HTTP {r.status_code}")
            check("429 带 Retry-After", bool(h.get("retry-after")), h.get("retry-after", ""))
            check("健康检查不被限流", c.get("/api/health").status_code == 200)


# ──────────────────────────────────────────────────────────────
# 小体积限制 + Secure Cookie + HSTS：需要改 .env 后重启
# ──────────────────────────────────────────────────────────────
def chunked_post(port: int, path: str, total_bytes: int, chunk: int = 64 * 1024) -> str:
    """用裸 socket 发 Transfer-Encoding: chunked 的请求，返回状态行。"""
    s = socket.create_connection(("127.0.0.1", port), timeout=30)
    try:
        head = (
            f"POST {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Content-Type: multipart/form-data; boundary=----x\r\n"
            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        )
        s.sendall(head.encode())
        sent = 0
        payload = b"A" * chunk
        try:
            while sent < total_bytes:
                n = min(chunk, total_bytes - sent)
                s.sendall(f"{n:x}\r\n".encode() + payload[:n] + b"\r\n")
                sent += n
            s.sendall(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass  # 服务端提前拒绝并关闭连接，属预期
        s.settimeout(20)
        buf = b""
        try:
            while len(buf) < 4096:
                d = s.recv(4096)
                if not d:
                    break
                buf += d
        except socket.timeout:
            pass
        return buf.decode("latin-1", "replace").split("\r\n")[0] or "(无响应)"
    finally:
        s.close()


def part_upload_limit(port: int) -> None:
    print(f"\n【P0-1】上传大小限制（端口 {port}，临时把上限压到 1MB 验证）")
    import httpx

    env_set({"AGENT_MAX_UPLOAD_BYTES": "1048576",      # 1MB
             "AGENT_COOKIE_SECURE": "1",               # 验证 secure 属性会写进 Set-Cookie
             "AGENT_HSTS": "1"})                       # 验证 HSTS 开关
    try:
        with Server(port) as srv:
            if not srv.ok:
                check("服务启动（上传限制阶段）", False, f"见 {srv.log}")
                return
            check("服务启动（上传限制阶段）", True)
            with httpx.Client(base_url=srv.base, timeout=120.0, trust_env=False) as c:
                # 1) 超限（有 Content-Length）→ 413
                big = io.BytesIO(b"B" * (2 * 1024 * 1024))
                r = c.post("/api/upload", files={"file": ("big.bin", big, "application/octet-stream")})
                body = {}
                try:
                    body = r.json()
                except Exception:
                    pass
                check("2MB 上传被拒 413", r.status_code == 413, f"HTTP {r.status_code}")
                check("413 带 code=PAYLOAD_TOO_LARGE", body.get("code") == "PAYLOAD_TOO_LARGE",
                      json.dumps(body, ensure_ascii=False)[:70])
                h = {k.lower(): v for k, v in r.headers.items()}
                check("413 带安全响应头", h.get("x-content-type-options") == "nosniff")

                # 2) 未超限 → 不能是 413（未登录会是 401，属正常）
                small = io.BytesIO(b"C" * (200 * 1024))
                r2 = c.post("/api/upload", files={"file": ("small.bin", small, "application/octet-stream")})
                check("200KB 上传不被 413 拦截", r2.status_code != 413, f"HTTP {r2.status_code}")

                # 3) 分块传输（无 Content-Length）→ 也要 413
                status = chunked_post(port, "/api/upload", 3 * 1024 * 1024)
                check("分块传输超限同样 413", "413" in status, status)

                # 4) Secure Cookie：必须走「会真正写入 session」的请求（登录成功），
                #    否则 Starlette 不会下发 Set-Cookie（登录失败不改 session）
                r3 = c.post("/api/auth/login",
                            json={"email": "demo@qq.com", "password": "Demo1234"})
                sc = "; ".join(v for k, v in r3.headers.items() if k.lower() == "set-cookie")
                check("AGENT_COOKIE_SECURE=1 时会话 Cookie 带 Secure",
                      bool(sc) and "secure" in sc.lower(),
                      (sc[:90] or "(无 Set-Cookie)") + f" [HTTP {r3.status_code}]")

                # 5) HSTS
                h2 = {k.lower(): v for k, v in c.get("/login").headers.items()}
                check("AGENT_HSTS=1 时返回 Strict-Transport-Security",
                      "max-age" in h2.get("strict-transport-security", ""),
                      h2.get("strict-transport-security", ""))

                # 6) 正常功能不受影响
                check("健康检查仍正常", c.get("/api/health").status_code == 200)
    finally:
        env_unset(["AGENT_MAX_UPLOAD_BYTES", "AGENT_COOKIE_SECURE", "AGENT_HSTS"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=5420)
    a = ap.parse_args()

    print("═" * 70)
    print(" 安全加固验收：P0-1 上传限制 / P0-3 会话安全 / P0-4 响应头 / P0-5 限流")
    print("═" * 70)
    backup_env()
    try:
        part_secret_key()
        part_headers_and_rate(a.port)
        part_upload_limit(a.port + 1)
    finally:
        restore_env()
        print("\n[.env 已还原]")

    print("\n" + "═" * 70)
    print(f" 结果：通过 {len(PASS)} 项，失败 {len(FAIL)} 项")
    for f in FAIL:
        print("   ❌", f)
    print("═" * 70)
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
