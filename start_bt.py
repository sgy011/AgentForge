#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""宝塔 Python 项目管理器启动入口（面板会用 python 执行本文件）。

添加项目时：
  启动方式：python / 自定义
  启动文件：start_bt.py
  端口：5100
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import _boot_codecs  # noqa: E402, F401
except Exception as e:
    print(f"start_bt _boot_codecs skip: {e}", flush=True)

os.environ["AGENT_HOST"] = "0.0.0.0"
os.environ.setdefault("AGENT_PORT", "5100")
os.environ["AGENT_DEBUG"] = "0"

# 加载 .env（不覆盖上面强制项）
env_path = ROOT / ".env"
if env_path.is_file():
    for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and k not in ("AGENT_HOST", "AGENT_DEBUG"):
            os.environ.setdefault(k, v)
os.environ["AGENT_HOST"] = "0.0.0.0"
os.environ["AGENT_DEBUG"] = "0"

PIP_MIRROR = os.environ.get("PIP_MIRROR", "https://mirrors.aliyun.com/pypi/simple/")
TRUSTED = os.environ.get("PIP_TRUSTED", "mirrors.aliyun.com")


def _need_deps() -> bool:
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
        return False
    except ImportError:
        return True


def _install_deps() -> None:
    req = ROOT / "requirements.txt"
    print(f"[start_bt] 安装依赖 → {sys.executable}", flush=True)
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", "-U", "pip", "-i", PIP_MIRROR, "--trusted-host", TRUSTED]
    )
    subprocess.check_call(
        [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-r",
            str(req),
            "-i",
            PIP_MIRROR,
            "--trusted-host",
            TRUSTED,
        ]
    )


def _ensure_dirs() -> None:
    for rel in (
        "workspace/uploads",
        "workspace/downloads",
        "workspace/kb_chroma",
        "workspace/zsk",
        "workspace/datasets",
        "workspace/profile",
        "logs",
    ):
        (ROOT / rel).mkdir(parents=True, exist_ok=True)


def _free_port(port: int) -> None:
    """释放被旧 gunicorn / 上次失败进程占用的端口。"""
    cmds = [
        ["fuser", "-k", f"{port}/tcp"],
        ["bash", "-lc", f"pids=$(lsof -t -iTCP:{port} -sTCP:LISTEN 2>/dev/null); "
         f"[ -n \"$pids\" ] && kill -9 $pids || true"],
        ["bash", "-lc", f"pids=$(ss -lptn 'sport = :{port}' 2>/dev/null | "
         r"sed -n 's/.*pid=\([0-9]\+\).*/\1/p' | sort -u); "
         f"[ -n \"$pids\" ] && kill -9 $pids || true"],
    ]
    for cmd in cmds:
        try:
            subprocess.run(cmd, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            continue
    # 再确认一下
    try:
        out = subprocess.check_output(
            ["bash", "-lc", f"ss -lptn 'sport = :{port}' 2>/dev/null || true"],
            text=True,
        )
        if f":{port}" in out and "LISTEN" in out.upper():
            print(f"[start_bt] 警告: 端口 {port} 可能仍被占用:\n{out}", flush=True)
        else:
            print(f"[start_bt] 端口 {port} 已空闲", flush=True)
    except Exception:
        print(f"[start_bt] 已尝试释放端口 {port}", flush=True)


def main() -> None:
    port = int((os.environ.get("AGENT_PORT") or "5100").strip() or "5100")
    print(f"[start_bt] Python={sys.executable} ({sys.version.split()[0]})", flush=True)
    if _need_deps():
        _install_deps()
    _ensure_dirs()
    _free_port(port)
    try:
        from services import auth_bridge

        auth_bridge.bootstrap_auth_db()
    except Exception as e:
        print(f"[start_bt] auth bootstrap skip: {e}", flush=True)

    # 默认 uvicorn；设 AGENT_USE_GUNICORN=1 时用 gunicorn+UvicornWorker
    use_gunicorn = os.environ.get("AGENT_USE_GUNICORN", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if use_gunicorn:
        os.execv(
            sys.executable,
            [
                sys.executable,
                "-m",
                "gunicorn",
                "-c",
                str(ROOT / "gunicorn.conf.py"),
                "asgi:app",
            ],
        )
    os.execv(
        sys.executable,
        [
            sys.executable,
            "-m",
            "uvicorn",
            "asgi:app",
            "--host",
            "0.0.0.0",
            "--port",
            str(port),
            "--timeout-keep-alive",
            "75",
        ],
    )


if __name__ == "__main__":
    main()
