# -*- coding: utf-8 -*-
"""注册邮箱验证码：SMTP 发送 → 用户填写 → 校验通过后再注册。

验证码落盘到 auth.db，避免 gunicorn 多 worker 时「已发送却提示请先获取验证码」。
"""
from __future__ import annotations

import os
import random
import smtplib
import sqlite3
import threading
import time
from contextlib import contextmanager
from email.header import Header
from email.mime.text import MIMEText
from pathlib import Path
from typing import Iterator, Optional, Tuple

from config import AUTH_DB_PATH

_lock = threading.Lock()
# 仅作进程内缓存；权威数据在 SQLite
_CODES: dict = {}

CODE_TTL_SEC = 10 * 60
RESEND_INTERVAL_SEC = 60
MAX_TRIES = 8


def _env(name: str, default: str = "") -> str:
    v = os.getenv(name, default)
    if v is None:
        return default
    s = str(v).strip()
    if len(s) >= 2 and ((s[0] == s[-1] == '"') or (s[0] == s[-1] == "'")):
        s = s[1:-1].strip()
    return s


def _norm_email(email: str) -> str:
    return (email or "").strip().lower()


def generate_code() -> str:
    # 固定 6 位数字；邮件正文勿在码后紧跟阿拉伯数字，以免收件箱预览拼成「8 位」
    return f"{random.randint(100000, 999999)}"


@contextmanager
def _db() -> Iterator[sqlite3.Connection]:
    path = Path(AUTH_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(path), timeout=30)
    con.row_factory = sqlite3.Row
    try:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS email_codes (
              email TEXT PRIMARY KEY,
              code TEXT NOT NULL,
              expire_at REAL NOT NULL,
              sent_at REAL NOT NULL,
              tries INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _store_code(mail: str, code: str, *, now: Optional[float] = None) -> None:
    now = float(now if now is not None else time.time())
    item = {
        "code": code,
        "expire_at": now + CODE_TTL_SEC,
        "sent_at": now,
        "tries": 0,
    }
    with _lock:
        _CODES[mail] = dict(item)
    with _db() as con:
        con.execute(
            """
            INSERT INTO email_codes (email, code, expire_at, sent_at, tries)
            VALUES (?, ?, ?, ?, 0)
            ON CONFLICT(email) DO UPDATE SET
              code=excluded.code,
              expire_at=excluded.expire_at,
              sent_at=excluded.sent_at,
              tries=0
            """,
            (mail, code, item["expire_at"], item["sent_at"]),
        )


def _load_code(mail: str) -> Optional[dict]:
    """以 SQLite 为唯一权威读取验证码。

    多 worker（uvicorn --workers N）部署时，每个进程各有一份内存缓存，
    若优先读内存，A worker 新发的码会被 B worker 的陈旧缓存覆盖，
    表现为用户「明明收到新码却提示验证码错误」。故此处一律回源 DB，
    内存缓存只做写入侧镜像（供同一进程后续快速命中，不做读优先）。
    """
    with _db() as con:
        row = con.execute(
            "SELECT code, expire_at, sent_at, tries FROM email_codes WHERE email=?",
            (mail,),
        ).fetchone()
    if not row:
        with _lock:
            _CODES.pop(mail, None)  # 与 DB 对齐，清掉本进程陈旧镜像
        return None
    item = {
        "code": str(row["code"]),
        "expire_at": float(row["expire_at"]),
        "sent_at": float(row["sent_at"]),
        "tries": int(row["tries"] or 0),
    }
    with _lock:
        _CODES[mail] = dict(item)
    return item


def _delete_code(mail: str) -> None:
    with _lock:
        _CODES.pop(mail, None)
    with _db() as con:
        con.execute("DELETE FROM email_codes WHERE email=?", (mail,))


def _bump_tries(mail: str, tries: int) -> None:
    with _lock:
        if mail in _CODES:
            _CODES[mail]["tries"] = tries
    with _db() as con:
        con.execute(
            "UPDATE email_codes SET tries=? WHERE email=?",
            (tries, mail),
        )


def _smtp_config() -> Tuple[str, int, str, str, str, bool]:
    """
    读取邮件配置。优先 QQ_SMTP_*（与现有 .env 一致），其次 SMTP_*。
    返回 (host, port, user, password, sender, use_ssl)
    """
    host = _env("QQ_SMTP_HOST") or _env("SMTP_HOST")
    port_s = _env("QQ_SMTP_PORT") or _env("SMTP_PORT") or "465"
    try:
        port = int(port_s)
    except ValueError:
        port = 465
    sender = _env("QQ_SMTP_SENDER") or _env("SMTP_FROM") or _env("SMTP_USER")
    password = _env("QQ_SMTP_PASSWORD") or _env("SMTP_PASSWORD")
    user = _env("SMTP_USER") or sender
    use_ssl = _env("SMTP_SSL", "1").lower() in ("1", "true", "yes", "on")
    if port == 587:
        use_ssl = False
    return host, port, user, password, sender, use_ssl


def issue_code(email: str, *, purpose: str = "register") -> Tuple[bool, str, Optional[str]]:
    """
    为邮箱签发并发送验证码。
    purpose: register | password（登录后改密）| reset（未登录找回密码）
    返回 (ok, message, code_for_echo_or_none)。
    正常模式不回显验证码；仅 REGISTER_CODE_ECHO=1 时才返回第三项。
    """
    mail = _norm_email(email)
    purpose = (purpose or "register").strip().lower() or "register"
    if purpose not in ("register", "password", "reset"):
        purpose = "register"
    if not mail or "@" not in mail:
        return False, "请输入有效邮箱", None
    if not mail.endswith("@qq.com"):
        return False, "仅支持 QQ 邮箱（@qq.com）", None

    host, port, user, password, sender, use_ssl = _smtp_config()
    if not host or not sender or not password:
        return (
            False,
            "邮件服务未配置：请在 .env 设置 QQ_SMTP_HOST / QQ_SMTP_SENDER / QQ_SMTP_PASSWORD",
            None,
        )

    store_key = f"{purpose}:{mail}"
    now = time.time()
    prev = _load_code(store_key)
    if prev and now - float(prev.get("sent_at") or 0) < RESEND_INTERVAL_SEC:
        wait = int(RESEND_INTERVAL_SEC - (now - float(prev["sent_at"])))
        return False, f"发送过于频繁，请 {wait} 秒后再试", None

    code = generate_code()
    _store_code(store_key, code, now=now)

    sent, send_err = _try_send_email(
        to_email=mail,
        code=code,
        host=host,
        port=port,
        user=user,
        password=password,
        sender=sender,
        use_ssl=use_ssl,
        purpose=purpose,
    )
    if not sent:
        # 发送失败则作废刚签发的码，避免「其实没发到却能猜」
        cur = _load_code(store_key)
        if cur and cur.get("code") == code:
            _delete_code(store_key)
        allow_echo = _env("REGISTER_ALLOW_ECHO_ON_FAIL", "0").lower() in (
            "1",
            "true",
            "yes",
            "on",
        ) or _env("REGISTER_CODE_ECHO", "0").lower() in ("1", "true", "yes", "on")
        if allow_echo:
            _store_code(store_key, code, now=now)
            if purpose == "password":
                tip = "修改密码"
            elif purpose == "reset":
                tip = "找回密码"
            else:
                tip = "注册"
            return (
                True,
                f"邮件发送失败（{send_err or 'SMTP'}），已在下方显示验证码，请手动填写后{tip}",
                code,
            )
        return False, send_err or "验证码发送失败，请稍后重试", None

    echo = _env("REGISTER_CODE_ECHO", "0").lower() in ("1", "true", "yes", "on")
    return True, "验证码已发送到邮箱（共 6 位，请点开邮件查看），十分钟内有效", (code if echo else None)


def verify_code(email: str, code: str, *, purpose: str = "register") -> Tuple[bool, str]:
    mail = _norm_email(email)
    purpose = (purpose or "register").strip().lower() or "register"
    store_key = f"{purpose}:{mail}"
    raw = (code or "").strip()
    if not mail or not raw:
        return False, "请输入邮箱验证码"
    now = time.time()
    item = _load_code(store_key)
    if not item:
        return False, "验证码不存在或已失效，请重新点击「发送验证码」"
    if now > float(item.get("expire_at") or 0):
        _delete_code(store_key)
        return False, "验证码已过期，请重新获取"
    tries = int(item.get("tries") or 0) + 1
    _bump_tries(store_key, tries)
    if tries > MAX_TRIES:
        _delete_code(store_key)
        return False, "验证码错误次数过多，请重新获取"
    if raw != str(item.get("code") or ""):
        return False, "验证码错误"
    _delete_code(store_key)
    return True, ""


def _try_send_email(
    *,
    to_email: str,
    code: str,
    host: str,
    port: int,
    user: str,
    password: str,
    sender: str,
    use_ssl: bool,
    purpose: str = "register",
) -> Tuple[bool, str]:
    import socket
    import ssl
    from email.mime.multipart import MIMEMultipart

    _ = use_ssl
    if purpose in ("password", "reset"):
        action = "找回密码" if purpose == "reset" else "修改密码"
        body = (
            f"【AgentForge】{action}验证码（共六位数字）\n\n"
            f"您的验证码是：{code}\n\n"
            f"请在十分钟内完成{action}。请勿泄露给他人。如非本人操作请忽略本邮件。"
        )
        subject = f"AgentForge {action}验证码（六位）：{code}"
    else:
        body = (
            f"【AgentForge】注册验证码（共六位数字）\n\n"
            f"您的验证码是：{code}\n\n"
            f"请在十分钟内完成注册。请勿泄露给他人。如非本人操作请忽略本邮件。"
        )
        subject = f"AgentForge 注册验证码（六位）：{code}"
    message = MIMEMultipart()
    message.attach(MIMEText(body, "plain", "utf-8"))
    # 主题写明「六位」，避免收件箱预览把「验证码+10分钟」拼成看似 8 位
    message["Subject"] = Header(subject, "utf-8")
    message["From"] = sender
    message["To"] = to_email

    timeout = float(_env("QQ_SMTP_TIMEOUT_SEC") or "25")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    login_user = user or sender
    errors: list[str] = []

    def _ipv4(host_name: str, port_try: int) -> str:
        infos = socket.getaddrinfo(host_name, port_try, socket.AF_INET, socket.SOCK_STREAM)
        if not infos:
            raise OSError(f"无法解析 IPv4：{host_name}")
        return infos[0][4][0]

    def _ssl(port_try: int) -> None:
        ip = _ipv4(host, port_try)
        with smtplib.SMTP_SSL(ip, port_try, timeout=timeout, context=ctx) as smtp:
            try:
                smtp.ehlo(host)
            except Exception:
                smtp.ehlo()
            smtp.login(login_user, password)
            smtp.sendmail(sender, [to_email], message.as_string())

    def _starttls(port_try: int) -> None:
        ip = _ipv4(host, port_try)
        with smtplib.SMTP(ip, port_try, timeout=timeout) as smtp:
            try:
                smtp.ehlo(host)
            except Exception:
                smtp.ehlo()
            smtp.starttls(context=ctx)
            try:
                smtp.ehlo(host)
            except Exception:
                smtp.ehlo()
            smtp.login(login_user, password)
            smtp.sendmail(sender, [to_email], message.as_string())

    if port == 587:
        attempts = [lambda: _starttls(587), lambda: _ssl(465)]
    else:
        attempts = [lambda: _ssl(465), lambda: _starttls(587)]

    for fn in attempts:
        try:
            fn()
            return True, ""
        except smtplib.SMTPAuthenticationError:
            return False, "邮箱授权失败：请检查 QQ 邮箱是否开启 SMTP，以及授权码是否最新"
        except Exception as e:
            errors.append(f"{type(e).__name__}")
            continue
    return False, "邮件发送失败：" + (" / ".join(errors) or "未知错误")
