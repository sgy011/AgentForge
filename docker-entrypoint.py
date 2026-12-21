# -*- coding: utf-8 -*-
"""Docker 入口：初始化目录与认证后启动 gunicorn（与 start_bt.sh 一致）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parent
    os.chdir(root)
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    for sub in (
        "uploads",
        "downloads",
        "kb_chroma",
        "zsk",
        "datasets",
        "profile",
    ):
        (root / "workspace" / sub).mkdir(parents=True, exist_ok=True)

    try:
        from services import auth_bridge

        auth_bridge.bootstrap_auth_db()
        print("auth ready")
    except Exception as e:
        print(f"auth bootstrap warning: {e}")

    cmd = sys.argv[1:]
    if not cmd:
        cmd = [
            "uvicorn",
            "asgi:app",
            "--host",
            "0.0.0.0",
            "--port",
            os.environ.get("AGENT_PORT") or "5100",
            "--timeout-keep-alive",
            "75",
        ]
    os.execvp(cmd[0], cmd)


if __name__ == "__main__":
    main()
