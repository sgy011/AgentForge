# -*- coding: utf-8 -*-
"""文件上传限制策略（服务端唯一真源）。

设计原则：
1. **服务端是唯一真源**。前端通过 `/api/upload/policy` 拉同一份策略做预检，
   避免前后端各写一套阈值、改一处漏一处。
2. **先便宜后昂贵**：数量 → 单文件 → 总量 → 名字 → 扩展名 → 配额 → 内容嗅探。
   能在读完数据之前判定的，绝不拖到写完磁盘。
3. **宁可提示清楚，不要静默丢弃**。每条拒绝都带 `code` + 人话 `message`，
   前端原样展示，用户知道该怎么改。

可调项（全部走环境变量，改完重启生效）：
    AGENT_UPLOAD_MAX_FILE_MB    单文件上限，默认 300
    AGENT_UPLOAD_MAX_FILES      单次最多文件数，默认 10
    AGENT_UPLOAD_MAX_TOTAL_MB   单次总量上限，默认 3000（= 个数 × 单个，随单文件上调）
    AGENT_UPLOAD_QUOTA_MB       用户 uploads 总配额，默认 4096（0=不限），须 ≥ 单次总量
    AGENT_UPLOAD_ALLOW_EXT      扩展名白名单（逗号分隔，配了就只准这些）
    AGENT_UPLOAD_BLOCK_EXT      扩展名黑名单（逗号分隔，追加到默认黑名单之后）
    AGENT_UPLOAD_SNIFF          内容嗅探（扩展名与真实类型是否一致），默认 1

注意：单文件上限由 `AGENT_UPLOAD_MAX_FILE_MB` 控制，默认 **300MB**。
      这是为 `.pt/.pth/.onnx` 这类模型文件上调的：YOLO 系列官方权重常在 50–200MB，
      50MB 会把「上传模型转 ONNX」这条主路径直接堵死。

      `MAX_TOTAL_MB` 未显式配置时自动取 `MAX_FILES × MAX_FILE_MB`（10 × 300 = 3000MB），
      保证「最多 N 个、单个 ≤ M MB」两条约束自洽 —— 否则单个文件就能吃光全部额度，
      一次传两个模型必然第二个被总量拦下。
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# ────────────────────────────────────────────────────────────── 阈值

def _env_int(name: str, default: int, lo: int = 0, hi: int = 10 ** 9) -> int:
    try:
        v = int(str(os.environ.get(name) or "").strip() or default)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, v))


def _env_list(name: str) -> Tuple[str, ...]:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return ()
    return tuple(
        e.strip().lower().lstrip(".")
        for e in raw.replace("，", ",").split(",")
        if e.strip()
    )


MAX_FILE_MB = _env_int("AGENT_UPLOAD_MAX_FILE_MB", 300, 1)
MAX_FILES = _env_int("AGENT_UPLOAD_MAX_FILES", 10, 1)
#: 单次总量上限：默认跟随「个数 × 单文件」（10 × 300MB = 3000MB）。
#: 必须 ≥ 单文件上限，否则一个合法单文件都会因为总量不够而传不上去。
MAX_TOTAL_MB = _env_int("AGENT_UPLOAD_MAX_TOTAL_MB", MAX_FILES * MAX_FILE_MB, 1)
#: 单文件上限不能超过单次总量，否则策略自相矛盾（单文件放行、总量必拦）。
#: 静默纠正而不是报错：容器/环境变量配错时不应让整个服务起不来。
if MAX_TOTAL_MB < MAX_FILE_MB:
    MAX_TOTAL_MB = MAX_FILE_MB
#: 用户总配额。必须显著大于单次总量，否则「单次允许 3000MB、账号只装得下 1024MB」
#: 这种配置会让上传永远在配额处失败（本次 50→300MB 调整暴露的历史配置漂移）。
#: 默认 4096MB：够放十余个模型权重 + 日常文档，0 表示不限。
QUOTA_MB = _env_int("AGENT_UPLOAD_QUOTA_MB", 4096, 0)
MAX_NAME_LEN = _env_int("AGENT_UPLOAD_MAX_NAME_LEN", 120, 16, 255)
SNIFF_ON = (os.environ.get("AGENT_UPLOAD_SNIFF") or "1").strip().lower() in (
    "1", "true", "yes", "on",
)

MB = 1024 * 1024

#: 默认黑名单：只禁「没有学习/业务价值、但被误触发后果严重」的类型。
#: 刻意**不**禁 .py/.js/.sh/.ipynb —— 本平台就是用来学这些的，
#: 它们能不能运行由创作空间的运行开关管，不是上传环节该管的事。
DEFAULT_BLOCKED: Tuple[str, ...] = (
    # Windows 可执行 / 安装包 / 驱动
    "exe", "bat", "cmd", "com", "scr", "pif", "msi", "msp", "dll", "sys",
    "lnk", "hta", "cpl", "msc", "inf", "reg", "gadget",
    # 脚本宿主（双击即执行）
    "vbs", "vbe", "wsf", "wsh", "ps1", "psm1", "psd1", "jse", "sct",
    # 服务端脚本（万一被放到可解析目录）
    "php", "phtml", "php3", "php4", "php5", "php7", "phar", "pht",
    "asp", "aspx", "ashx", "asmx", "jsp", "jspx", "war", "cer",
    # 原生二进制 / 动态库
    "so", "dylib", "ko", "o", "a",
)

ALLOWED_EXTS = _env_list("AGENT_UPLOAD_ALLOW_EXT")          # 空 = 不启用白名单
EXTRA_BLOCKED = _env_list("AGENT_UPLOAD_BLOCK_EXT")          # 追加黑名单


def blocked_exts() -> Tuple[str, ...]:
    return tuple(dict.fromkeys(DEFAULT_BLOCKED + EXTRA_BLOCKED))


def policy() -> Dict[str, Any]:
    """给前端的同一份策略（预检用，避免两套阈值不一致）。"""
    return {
        "max_file_mb": MAX_FILE_MB,
        "max_files": MAX_FILES,
        "max_total_mb": MAX_TOTAL_MB,
        "quota_mb": QUOTA_MB,
        "max_name_len": MAX_NAME_LEN,
        "allow_ext": list(ALLOWED_EXTS),
        "block_ext": list(blocked_exts()),
        "sniff": SNIFF_ON,
    }


# ────────────────────────────────────────────────────────────── 文件名

_BAD_CHARS = set('/\\:*?"<>|\x00')


def ext_of(name: str) -> str:
    p = Path(name or "")
    suf = p.suffix
    return suf[1:].lower() if len(suf) > 1 else ""


def safe_name(name: str) -> str:
    """清洗文件名：去目录、去控制字符与 Windows 保留字符、截断长度。"""
    # 自己按 / 与 \ 切，不依赖 Path —— Windows 与 Linux 对分隔符的处理不同，
    # 交给 Path 会让同一份代码在两个平台上得到不同结果
    raw = str(name or "").replace("\\", "/").split("/")[-1]
    out = "".join(ch for ch in raw if ch not in _BAD_CHARS and ord(ch) >= 32)
    out = out.strip().strip(".") or "upload"
    if len(out) > MAX_NAME_LEN:
        stem, dot, suf = out.rpartition(".")
        keep = max(1, MAX_NAME_LEN - (len(suf) + 1) if dot else MAX_NAME_LEN)
        out = (stem[:keep] + dot + suf) if dot else stem[:keep]
    return out


def check_name(name: str) -> Optional[str]:
    """返回 None 表示通过，否则返回人话错误。"""
    raw = str(name or "")
    if not raw.strip():
        return "文件名为空"
    if len(raw) > MAX_NAME_LEN:
        return f"文件名超过 {MAX_NAME_LEN} 个字符，请改短一点"
    if raw.replace("\\", "/").split("/")[-1] != raw:
        return "文件名不能包含路径"
    if ".." in raw:
        return "文件名不能包含 .."
    if any(ch in _BAD_CHARS for ch in raw):
        return '文件名不能包含 / \\ : * ? " < > | 这些字符'
    return None


# ────────────────────────────────────────────────────────────── 内容嗅探

#: 魔数签名：(偏移, 字节序列)；offset 为 None 表示「从开头起任意位置匹配」用不到
_MAGIC: Dict[str, Tuple[bytes, ...]] = {
    "png": (b"\x89PNG\r\n\x1a\n",),
    "jpg": (b"\xff\xd8\xff",),
    "jpeg": (b"\xff\xd8\xff",),
    "gif": (b"GIF87a", b"GIF89a"),
    "bmp": (b"BM",),
    "webp": (b"RIFF",),
    "pdf": (b"%PDF-",),
    "zip": (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"),
    "docx": (b"PK\x03\x04",),
    "xlsx": (b"PK\x03\x04",),
    "pptx": (b"PK\x03\x04",),
    "docx_": (b"PK\x03\x04",),
    "7z": (b"7z\xbc\xaf\x27\x1c",),
    "gz": (b"\x1f\x8b",),
    "wav": (b"RIFF",),
    "mp3": (b"ID3", b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"),
    "mp4": (b"ftyp",),
    "ogg": (b"OggS",),
}


def sniff_ok(name: str, head: bytes) -> Optional[str]:
    """扩展名与真实内容是否一致。只校验已知类型，未知类型放行。"""
    if not SNIFF_ON or not head:
        return None
    ext = ext_of(name)
    sigs = _MAGIC.get(ext)
    if not sigs:
        return None
    if any(head.startswith(s) for s in sigs):
        return None
    if ext == "mp4" and b"ftyp" in head[:16]:  # mp4 的 ftyp 在偏移 4
        return None
    if ext == "webp" and head[8:12] == b"WEBP":
        return None
    if ext == "wav" and head[8:12] == b"WAVE":
        return None
    return f"{name} 的内容与其扩展名 .{ext} 不符，已拒绝（请勿改名绕过类型检查）"


# ────────────────────────────────────────────────────────────── 配额

_quota_cache: Dict[int, Tuple[float, int]] = {}
_QUOTA_TTL = 5.0


def used_bytes(user_id: Optional[int]) -> int:
    """用户 uploads 目录已用字节（带 5 秒缓存，避免每次上传全目录 walk）。"""
    if user_id is None or QUOTA_MB <= 0:
        return 0
    now = time.time()
    hit = _quota_cache.get(int(user_id))
    if hit and now - hit[0] < _QUOTA_TTL:
        return hit[1]
    total = 0
    try:
        from config import user_upload_dir

        root = Path(user_upload_dir(int(user_id)))
        for dirpath, _dirs, filenames in os.walk(root):
            for fn in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, fn))
                except OSError:
                    pass
    except Exception:
        total = 0
    _quota_cache[int(user_id)] = (now, total)
    return total


def invalidate_quota(user_id: Optional[int] = None) -> None:
    if user_id is None:
        _quota_cache.clear()
    else:
        _quota_cache.pop(int(user_id), None)


def _human(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.1f} GB"
    if n >= MB:
        return f"{n / MB:.0f} MB"
    return f"{max(n, 0) / 1024:.0f} KB"


# ────────────────────────────────────────────────────────────── 总入口

class Reject(Exception):
    """上传被拒。带 code / message / http 状态码。"""

    def __init__(self, code: str, message: str, status: int = 400):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status

    def as_dict(self) -> Dict[str, Any]:
        return {"ok": False, "error": self.message, "code": self.code}


def check_files(
    items: Sequence[Dict[str, Any]],
    *,
    user_id: Optional[int] = None,
) -> None:
    """校验一批待上传文件，不通过直接抛 `Reject`。

    :param items: 每项 `{"name": str, "size": int, "head": bytes(可空)}`
    """
    files = [it for it in (items or []) if it]
    if not files:
        raise Reject("no_file", "没有选择文件", 400)

    # 1) 数量
    if len(files) > MAX_FILES:
        raise Reject(
            "too_many",
            f"一次最多上传 {MAX_FILES} 个文件，本次选了 {len(files)} 个，请分批上传",
            400,
        )

    # 2) 单文件 + 空文件
    for it in files:
        name = str(it.get("name") or "")
        size = int(it.get("size") or 0)
        if size <= 0:
            raise Reject("empty_file", f"{name} 是空文件（0 字节），请确认后重传", 400)
        if size > MAX_FILE_MB * MB:
            raise Reject(
                "file_too_big",
                f"{name} 有 {_human(size)}，超过单文件 {MAX_FILE_MB}MB 上限，"
                f"请压缩或分卷后再传",
                413,
            )

    # 3) 总量
    total = sum(int(it.get("size") or 0) for it in files)
    if total > MAX_TOTAL_MB * MB:
        raise Reject(
            "total_too_big",
            f"本次共 {_human(total)}，超过单次 {MAX_TOTAL_MB}MB 上限，请分批上传",
            413,
        )

    # 4) 文件名
    for it in files:
        msg = check_name(str(it.get("name") or ""))
        if msg:
            raise Reject("bad_name", msg, 400)

    # 5) 扩展名：白名单优先，否则黑名单
    blocked = set(blocked_exts())
    for it in files:
        name = str(it.get("name") or "")
        ext = ext_of(name)
        if ALLOWED_EXTS:
            if ext not in ALLOWED_EXTS:
                raise Reject(
                    "ext_not_allowed",
                    f"只允许上传 {', '.join('.' + e for e in ALLOWED_EXTS[:12])}，"
                    f"{name} 不在其中",
                    400,
                )
        elif ext in blocked:
            raise Reject(
                "ext_blocked",
                f"出于安全考虑，不支持上传 .{ext} 文件（{name}）。"
                f"如需传代码/数据集，请改用 .py/.js/.sh/.zip/.csv 等类型",
                400,
            )

    # 6) 用户配额
    if QUOTA_MB > 0 and user_id is not None:
        used = used_bytes(user_id)
        if used + total > QUOTA_MB * MB:
            raise Reject(
                "quota_exceeded",
                f"上传空间已用 {_human(used)} / {QUOTA_MB}MB，"
                f"本次还需要 {_human(total)}。请先清理旧文件再上传",
                413,
            )

    # 7) 内容嗅探（放最后：最贵，且前面已挡掉绝大多数）
    for it in files:
        msg = sniff_ok(str(it.get("name") or ""), it.get("head") or b"")
        if msg:
            raise Reject("sniff_mismatch", msg, 400)


def describe_upload(files: Sequence[Dict[str, Any]]) -> str:
    """日志用：本次上传的规模描述。"""
    n = len(files or [])
    total = sum(int(it.get("size") or 0) for it in (files or []))
    return f"{n} 个文件 / {_human(total)}"
