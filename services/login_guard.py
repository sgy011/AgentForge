# -*- coding: utf-8 -*-
"""登录失败锁定（阶段 1 · P1-6）。

仅有 IP 限流时，攻击者换 IP 即可继续撞库。本模块按**账号维度**计数：
连续失败达阈值 → 账号临时锁定（默认 5 次 / 15 分钟），成功后清零。

存储用 SQLite（`workspace/login_guard.db`），因此 `uvicorn --workers N`
下各 worker 共享同一份计数，不会像进程内计数那样被稀释。

配置：
    AGENT_LOGIN_MAX_FAILS=5        连续失败次数阈值
    AGENT_LOGIN_LOCK_SECONDS=900   锁定时长（秒）
    AGENT_LOGIN_FAIL_WINDOW=900    失败计数窗口（秒），窗口内未再失败则自动衰减
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path
from typing import Tuple

from config import WORKSPACE

DB_PATH = Path(os.getenv("AGENT_LOGIN_GUARD_DB", str(WORKSPACE / "login_guard.db")))

MAX_FAILS = int(os.getenv("AGENT_LOGIN_MAX_FAILS", "5"))
LOCK_SECONDS = int(os.getenv("AGENT_LOGIN_LOCK_SECONDS", "900"))
FAIL_WINDOW = int(os.getenv("AGENT_LOGIN_FAIL_WINDOW", "900"))

_INIT_DONE = False


def _connect() -> sqlite3.Connection:
    con = sqlite3.connect(str(DB_PATH), timeout=5.0)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=4000")
    return con


def _init() -> None:
    global _INIT_DONE
    if _INIT_DONE:
        return
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _connect() as con:
            con.execute(
                """
                CREATE TABLE IF NOT EXISTS login_fail (
                  email      TEXT PRIMARY KEY,
                  fail_count INTEGER NOT NULL DEFAULT 0,
                  first_ts   REAL    NOT NULL,
                  last_ts    REAL    NOT NULL,
                  locked_ts  REAL    NOT NULL DEFAULT 0,
                  last_ip    TEXT    NOT NULL DEFAULT ''
                )
                """
            )
        _INIT_DONE = True
    except Exception:
        _INIT_DONE = True  # 失败也不阻塞请求


def check(email: str) -> Tuple[bool, int, int]:
    """登录前调用。返回 (是否锁定, 剩余秒数, 已失败次数)。"""
    _init()
    email = (email or "").strip().lower()
    if not email:
        return False, 0, 0
    now = time.time()
    try:
        with _connect() as con:
            row = con.execute(
                "SELECT fail_count, first_ts, locked_ts FROM login_fail WHERE email = ?",
                (email,),
            ).fetchone()
            if not row:
                return False, 0, 0
            fail_count, first_ts, locked_ts = int(row[0]), float(row[1]), float(row[2])
            # 窗口过期 → 自动衰减为 0（避免历史失败永久累积）
            if not locked_ts and now - first_ts > FAIL_WINDOW:
                con.execute("DELETE FROM login_fail WHERE email = ?", (email,))
                return False, 0, 0
            if locked_ts and now - locked_ts < LOCK_SECONDS:
                return True, int(LOCK_SECONDS - (now - locked_ts)) + 1, fail_count
            if locked_ts:
                # 锁定已过期 → 清零重来
                con.execute("DELETE FROM login_fail WHERE email = ?", (email,))
                return False, 0, 0
            return False, 0, fail_count
    except Exception:
        return False, 0, 0


def record_failure(email: str, ip: str = "") -> Tuple[bool, int, int]:
    """登录失败后调用。返回 (是否已触发锁定, 剩余锁定秒数, 累计失败次数)。"""
    _init()
    email = (email or "").strip().lower()
    if not email:
        return False, 0, 0
    now = time.time()
    try:
        with _connect() as con:
            row = con.execute(
                "SELECT fail_count, first_ts FROM login_fail WHERE email = ?", (email,)
            ).fetchone()
            if not row or now - float(row[1]) > FAIL_WINDOW:
                count, first_ts = 1, now
            else:
                count, first_ts = int(row[0]) + 1, float(row[1])
            locked = count >= MAX_FAILS
            con.execute(
                "INSERT INTO login_fail(email, fail_count, first_ts, last_ts, locked_ts, last_ip) "
                "VALUES (?,?,?,?,?,?) "
                "ON CONFLICT(email) DO UPDATE SET "
                "  fail_count=excluded.fail_count, first_ts=excluded.first_ts, "
                "  last_ts=excluded.last_ts, locked_ts=excluded.locked_ts, last_ip=excluded.last_ip",
                (email, count, first_ts, now, now if locked else 0, (ip or "")[:64]),
            )
            return locked, (LOCK_SECONDS if locked else 0), count
    except Exception:
        return False, 0, 0


def record_success(email: str) -> None:
    """登录成功后清零。"""
    _init()
    email = (email or "").strip().lower()
    if not email:
        return
    try:
        with _connect() as con:
            con.execute("DELETE FROM login_fail WHERE email = ?", (email,))
    except Exception:
        pass


def unlock(email: str) -> bool:
    """管理员解锁账号（清除失败计数与锁定）。"""
    email = (email or "").strip().lower()
    if not email or "@" not in email:
        return False
    _init()
    try:
        with _connect() as con:
            cur = con.execute("DELETE FROM login_fail WHERE email = ?", (email,))
            return cur.rowcount > 0
    except Exception:
        return False


def stats(limit: int = 50) -> list:
    """当前处于失败 / 锁定状态的账号（脱敏，仅给运维看数量与时间）。"""
    _init()
    now = time.time()
    out = []
    try:
        with _connect() as con:
            rows = con.execute(
                "SELECT email, fail_count, last_ts, locked_ts, last_ip FROM login_fail "
                "ORDER BY last_ts DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        for email, cnt, last_ts, locked_ts, ip in rows:
            locked = bool(locked_ts) and (now - float(locked_ts) < LOCK_SECONDS)
            out.append(
                {
                    "email_masked": _mask(email),
                    "fail_count": int(cnt),
                    "last_fail_ago_s": int(now - float(last_ts)),
                    "locked": locked,
                    "unlock_in_s": max(0, int(LOCK_SECONDS - (now - float(locked_ts)))) if locked else 0,
                    "ip": ip,
                }
            )
    except Exception:
        pass
    return out


def _mask(email: str) -> str:
    if "@" not in (email or ""):
        return "***"
    name, _, domain = email.partition("@")
    keep = name[:2] if len(name) > 2 else name[:1]
    return f"{keep}***@{domain}"
