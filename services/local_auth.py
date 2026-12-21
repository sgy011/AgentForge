# -*- coding: utf-8 -*-
"""本地 SQLite 用户认证（Agent 独立部署，不依赖外部项目）。"""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Tuple

from werkzeug.security import check_password_hash, generate_password_hash

from config import AUTH_DB_PATH


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    path = Path(AUTH_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_auth_db() -> None:
    with _conn() as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              username TEXT NOT NULL,
              email TEXT NOT NULL UNIQUE,
              password_hash TEXT NOT NULL,
              created_at INTEGER NOT NULL
            )
            """
        )
        # 兼容旧库：补充个人资料字段
        cols = {r[1] for r in con.execute("PRAGMA table_info(users)").fetchall()}
        if "avatar" not in cols:
            con.execute("ALTER TABLE users ADD COLUMN avatar TEXT")
        if "bio" not in cols:
            con.execute("ALTER TABLE users ADD COLUMN bio TEXT")


def _upsert_seed_user(con: sqlite3.Connection, username: str, email: str, password: str) -> None:
    """写入种子账号；已存在则同步密码（独立部署演示账号可登录）。"""
    email = (email or "").strip().lower()
    username = (username or "").strip() or email.split("@")[0]
    password = password or ""
    if not email or not password:
        return
    ph = generate_password_hash(password)
    now = int(time.time())
    cur = con.execute("SELECT id FROM users WHERE email=?", (email,))
    row = cur.fetchone()
    if row:
        con.execute(
            "UPDATE users SET username=?, password_hash=? WHERE email=?",
            (username, ph, email),
        )
    else:
        con.execute(
            "INSERT INTO users (username, email, password_hash, created_at) VALUES (?,?,?,?)",
            (username, email, ph, now),
        )


def ensure_admin_account() -> Optional[Dict[str, Any]]:
    """确保独立管理员账号存在（与业务用户分离，不共用普通邮箱）。

    环境变量：
      AGENT_ADMIN_EMAIL / AGENT_ADMIN_BOOTSTRAP_EMAIL  — 默认 ts_admin@qq.com
      AGENT_ADMIN_PASSWORD / AGENT_ADMIN_BOOTSTRAP_PASSWORD — 须字母+数字且≥8 位
    同时把该邮箱写入 AGENT_ADMIN_EMAILS（若尚未包含）。
    """
    email = (
        (os.getenv("AGENT_ADMIN_EMAIL") or "").strip()
        or (os.getenv("AGENT_ADMIN_BOOTSTRAP_EMAIL") or "").strip()
        or "ts_admin@qq.com"
    ).lower()
    password = (
        (os.getenv("AGENT_ADMIN_PASSWORD") or "").strip()
        or (os.getenv("AGENT_ADMIN_BOOTSTRAP_PASSWORD") or "").strip()
    )
    if not password:
        # 无密码则不自动建号，避免空白口令
        return None
    if len(password) < 8 or not any(c.isalpha() for c in password) or not any(
        c.isdigit() for c in password
    ):
        return None
    username = (os.getenv("AGENT_ADMIN_USERNAME") or "管理员").strip() or "管理员"
    init_auth_db()
    with _conn() as con:
        _upsert_seed_user(con, username, email, password)
    # 同步白名单：仅保证独立管理员邮箱在列表中（不自动清掉其它配置）
    raw = (os.getenv("AGENT_ADMIN_EMAILS") or "").strip()
    parts = [p.strip().lower() for p in raw.replace(";", ",").split(",") if p.strip()]
    if email not in parts:
        parts.append(email)
        os.environ["AGENT_ADMIN_EMAILS"] = ",".join(parts)
    u = get_user_by_email(email)
    return row_to_public(u) if u else {"email": email}


def seed_default_user() -> None:
    """仅当 AGENT_SEED_USERS=1 时写入种子账号（默认关闭，避免弱口令上线）。"""
    ensure_admin_account()
    flag = (os.getenv("AGENT_SEED_USERS") or "0").strip().lower()
    if flag not in ("1", "true", "yes", "on"):
        return
    seeds = [
        (
            os.getenv("SEED_USER_NAME", "demo").strip() or "demo",
            (os.getenv("SEED_USER_EMAIL", "demo@qq.com").strip() or "demo@qq.com").lower(),
            os.getenv("SEED_USER_PASSWORD", "Demo1234"),
        ),
        (
            os.getenv("SEED_USER2_NAME", "2139424961").strip() or "2139424961",
            (
                os.getenv("SEED_USER2_EMAIL", "2139424961@qq.com").strip()
                or "2139424961@qq.com"
            ).lower(),
            os.getenv("SEED_USER2_PASSWORD", "123456SS"),
        ),
    ]
    with _conn() as con:
        for username, email, password in seeds:
            _upsert_seed_user(con, username, email, password)


def get_user_by_email(email: str) -> Optional[sqlite3.Row]:
    with _conn() as con:
        cur = con.execute(
            "SELECT * FROM users WHERE email=?",
            ((email or "").strip().lower(),),
        )
        return cur.fetchone()


def get_user_by_id(user_id: int) -> Optional[sqlite3.Row]:
    try:
        uid = int(user_id)
    except Exception:
        return None
    with _conn() as con:
        cur = con.execute("SELECT * FROM users WHERE id=?", (uid,))
        return cur.fetchone()


def create_user(username: str, email: str, password: str) -> int:
    with _conn() as con:
        cur = con.execute(
            "INSERT INTO users (username, email, password_hash, created_at) VALUES (?,?,?,?)",
            (
                (username or "").strip(),
                (email or "").strip().lower(),
                generate_password_hash(password),
                int(time.time()),
            ),
        )
        return int(cur.lastrowid)


def verify_login(email: str, password: str) -> Tuple[bool, Optional[int], str]:
    u = get_user_by_email(email)
    if not u:
        return False, None, "邮箱或密码错误"
    if not check_password_hash(u["password_hash"], password or ""):
        return False, None, "邮箱或密码错误"
    return True, int(u["id"]), ""


def row_to_public(u: Any) -> Dict[str, Any]:
    if not u:
        return {}
    keys = u.keys() if hasattr(u, "keys") else []
    avatar = ""
    bio = ""
    if "avatar" in keys:
        avatar = (u["avatar"] or "").strip()
    if "bio" in keys:
        bio = (u["bio"] or "").strip()
    uid = int(u["id"])
    if not avatar:
        avatar = "/static/logo/default-avatar.svg"
    elif avatar.startswith("/") or avatar.startswith("http"):
        pass
    else:
        avatar = f"/api/auth/avatar/{uid}"
    return {
        "id": uid,
        "user_id": uid,
        "username": (u["username"] or "") if "username" in keys else "",
        "email": (u["email"] or "") if "email" in keys else "",
        "avatar": avatar,
        "bio": bio,
    }


def update_user_profile(
    user_id: int,
    *,
    username: Optional[str] = None,
    email: Optional[str] = None,
    password: Optional[str] = None,
    current_password: Optional[str] = None,
    avatar: Optional[str] = None,
    bio: Optional[str] = None,
) -> Tuple[bool, str]:
    """更新用户资料。email 变更时检查唯一性；password 为空则不改。"""
    try:
        uid = int(user_id)
    except Exception:
        return False, "无效用户"
    u = get_user_by_id(uid)
    if not u:
        return False, "用户不存在"

    new_name = (username if username is not None else (u["username"] or "")).strip()
    new_mail = (email if email is not None else (u["email"] or "")).strip().lower()
    new_pwd = (password or "").strip()
    keys = u.keys()
    old_avatar = (u["avatar"] or "").strip() if "avatar" in keys else ""
    old_bio = (u["bio"] or "").strip() if "bio" in keys else ""
    new_avatar = old_avatar if avatar is None else str(avatar or "").strip()
    new_bio = old_bio if bio is None else str(bio or "").strip()[:200]

    if not new_name:
        return False, "请输入名称"
    if len(new_name) > 40:
        return False, "名称过长"
    if not new_mail or "@" not in new_mail:
        return False, "请输入有效邮箱"

    old_mail = (u["email"] or "").strip().lower()
    if new_mail != old_mail:
        other = get_user_by_email(new_mail)
        if other and int(other["id"]) != uid:
            return False, "该邮箱已被其他账号使用"

    if new_pwd:
        cur = (current_password or "").strip()
        if not cur:
            return False, "修改密码请先填写当前密码"
        if not check_password_hash(u["password_hash"], cur):
            return False, "当前密码不正确"

    try:
        with _conn() as con:
            if new_pwd:
                con.execute(
                    "UPDATE users SET username=?, email=?, password_hash=?, avatar=?, bio=? WHERE id=?",
                    (new_name, new_mail, generate_password_hash(new_pwd), new_avatar or None, new_bio or None, uid),
                )
            else:
                con.execute(
                    "UPDATE users SET username=?, email=?, avatar=?, bio=? WHERE id=?",
                    (new_name, new_mail, new_avatar or None, new_bio or None, uid),
                )
    except Exception as e:
        msg = str(e)
        if "UNIQUE" in msg.upper() or "unique" in msg.lower():
            return False, "该邮箱已被其他账号使用"
        return False, f"保存失败：{e}"
    return True, ""


def reset_password_by_email(email: str, new_password: str) -> Tuple[bool, str]:
    """未登录找回：校验邮箱存在后直接设置新密码（调用方须先验证邮箱验证码）。"""
    mail = (email or "").strip().lower()
    pwd = (new_password or "").strip()
    if not mail or "@" not in mail:
        return False, "请输入有效邮箱"
    if len(pwd) < 8 or not any(c.isalpha() for c in pwd) or not any(c.isdigit() for c in pwd):
        return False, "新密码至少 8 位，且必须包含英文字母与数字"
    u = get_user_by_email(mail)
    if not u:
        return False, "该邮箱未注册"
    try:
        with _conn() as con:
            con.execute(
                "UPDATE users SET password_hash=? WHERE id=?",
                (generate_password_hash(pwd), int(u["id"])),
            )
    except Exception as e:
        return False, f"重置失败：{e}"
    return True, ""


def set_user_avatar(user_id: int, avatar_url: str) -> Tuple[bool, str]:
    try:
        uid = int(user_id)
    except Exception:
        return False, "无效用户"
    if not get_user_by_id(uid):
        return False, "用户不存在"
    with _conn() as con:
        con.execute("UPDATE users SET avatar=? WHERE id=?", (str(avatar_url or "").strip() or None, uid))
    return True, ""


def get_user_avatar_path(user_id: int) -> Optional[str]:
    u = get_user_by_id(user_id)
    if not u:
        return None
    keys = u.keys()
    if "avatar" not in keys:
        return None
    return (u["avatar"] or "").strip() or None


def count_users() -> int:
    with _conn() as con:
        return int(con.execute("SELECT COUNT(*) FROM users").fetchone()[0])


def count_users_since(ts: int) -> int:
    with _conn() as con:
        return int(
            con.execute(
                "SELECT COUNT(*) FROM users WHERE created_at >= ?",
                (int(ts),),
            ).fetchone()[0]
        )


def list_users(
    *,
    q: str = "",
    offset: int = 0,
    limit: int = 50,
) -> Tuple[List[Dict[str, Any]], int]:
    """管理员用户列表（不含密码哈希）。"""
    offset = max(0, int(offset or 0))
    limit = max(1, min(int(limit or 50), 200))
    kw = (q or "").strip()
    where = ""
    params: list = []
    if kw:
        where = "WHERE username LIKE ? OR email LIKE ?"
        like = f"%{kw}%"
        params = [like, like]
    with _conn() as con:
        total = int(
            con.execute(f"SELECT COUNT(*) FROM users {where}", params).fetchone()[0]
        )
        rows = con.execute(
            f"""
            SELECT id, username, email, created_at, avatar, bio
            FROM users {where}
            ORDER BY id DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()
    items: List[Dict[str, Any]] = []
    for r in rows:
        pub = row_to_public(r)
        pub["created_at"] = int(r["created_at"] or 0) if "created_at" in r.keys() else 0
        items.append(pub)
    return items, total

