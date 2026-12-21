#!/usr/bin/env python
# coding=utf-8
"""RollingGo npx CLI 执行工具（酒店 rgh / 机票 rollinggo-flight）。"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional

_ROOT = Path(__file__).resolve().parents[1]
try:
    from dotenv import load_dotenv
    load_dotenv(_ROOT / ".env")
except Exception:
    pass

logger = logging.getLogger("rollinggo-npx")


def resolve_npx() -> str:
    for name in ("npx", "npx.cmd"):
        path = shutil.which(name)
        if path:
            return path
    raise FileNotFoundError("未找到 npx，请先安装 Node.js：https://nodejs.org/")


def rollinggo_api_key() -> str:
    return (
        os.getenv("ROLLINGGO_API_KEY")
        or os.getenv("RollingGo_API_KEY")
        or ""
    ).strip()


async def run_npx(
    package: str,
    subcommand_args: List[str],
    *,
    timeout: int = 120,
    use_pkg_flag: bool = False,
    capture_stderr: bool = False,
) -> str:
    return await asyncio.to_thread(
        run_npx_sync,
        package,
        subcommand_args,
        timeout=timeout,
        use_pkg_flag=use_pkg_flag,
        capture_stderr=capture_stderr,
    )


def run_npx_sync(
    package: str,
    subcommand_args: List[str],
    *,
    timeout: int = 120,
    use_pkg_flag: bool = False,
    capture_stderr: bool = False,
) -> str:
    cmd = [resolve_npx(), "--yes"]
    if use_pkg_flag:
        cmd.extend(["-p", package])
    else:
        cmd.append(package)
    cmd.extend(subcommand_args)

    env = os.environ.copy()
    key = rollinggo_api_key()
    if key:
        env.setdefault("ROLLINGGO_API_KEY", key)
        env.setdefault("RollingGo_API_KEY", key)

    logger.info("exec: %s", " ".join(cmd[:10]) + (" ..." if len(cmd) > 10 else ""))
    proc = subprocess.run(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE if capture_stderr else subprocess.DEVNULL,
        text=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    stdout = (proc.stdout or "").strip()
    stderr = (proc.stderr or "").strip() if capture_stderr else ""
    if proc.returncode != 0:
        err = stderr or stdout or f"CLI 退出码 {proc.returncode}"
        return json.dumps({"ok": False, "error": err}, ensure_ascii=False)
    out = stdout
    if capture_stderr and stderr:
        out = f"{stdout}\n{stderr}".strip() if stdout else stderr
    if not out:
        return json.dumps({"ok": False, "error": "CLI 无输出"}, ensure_ascii=False)
    try:
        json.loads(out)
        return out
    except json.JSONDecodeError:
        return json.dumps({"ok": True, "raw": out}, ensure_ascii=False)
