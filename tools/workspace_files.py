# -*- coding: utf-8 -*-
"""创作空间工作区文件读写删除与本地运行（绑定当前 project_id）。"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:  # Windows 没有 resource 模块，导入失败时降级为「仅环境变量白名单 + bwrap」
    import resource  # type: ignore
except Exception:  # pragma: no cover
    resource = None  # type: ignore

from config import (
    STUDIO_ALLOW_PKG_MANAGER,
    STUDIO_CODE_RUN_ENABLED,
    STUDIO_SANDBOX,
    STUDIO_SANDBOX_CPU_SEC,
    STUDIO_SANDBOX_ENV_ALLOW,
    STUDIO_SANDBOX_FSIZE_MB,
    STUDIO_SANDBOX_MEM_MB,
    STUDIO_SANDBOX_NET,
    STUDIO_SANDBOX_NPROC,
    STUDIO_SANDBOX_STRICT_NET,
    current_request_project_id,
    current_request_user_id,
)
from services.user_project import (
    _safe_rel,
    delete_project_file,
    list_project_files,
    load_meta,
    write_project_file,
)

_TEXT_MAX = 800_000
_SKIP_BIN = {
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".ico",
    ".bmp",
    ".zip",
    ".pdf",
    ".docx",
    ".xlsx",
    ".pptx",
    ".exe",
    ".dll",
    ".so",
    ".pyc",
    ".woff",
    ".woff2",
    ".ttf",
}


def _ctx() -> tuple[int, str, Dict[str, Any]]:
    uid = current_request_user_id()
    pid = current_request_project_id()
    if uid is None or not pid:
        raise ValueError("当前没有打开的工作区，请先进入创作空间后再操作文件")
    meta = load_meta(int(uid), pid)
    if not meta:
        raise ValueError("工作区不存在或已失效")
    return int(uid), str(pid), meta


def _resolve_rel(meta: Dict[str, Any], path: str) -> Path:
    root = Path(meta["path"]).resolve()
    raw = (path or "").strip().replace("\\", "/")
    # 允许绝对路径落在工作区内
    p = Path(raw)
    if p.is_absolute():
        try:
            rel = p.resolve().relative_to(root).as_posix()
        except ValueError as e:
            raise ValueError("路径不在当前工作区内") from e
        rp = _safe_rel(rel)
    else:
        # 去掉 projects/{id}/ 前缀
        marker = f"/projects/{meta.get('id')}/"
        if marker in raw:
            raw = raw.split(marker, 1)[-1]
        if raw.startswith(str(meta.get("rel_path") or "").replace("\\", "/")):
            prefix = str(meta.get("rel_path") or "").replace("\\", "/").rstrip("/") + "/"
            raw = raw[len(prefix) :] if raw.startswith(prefix) else raw
        rp = _safe_rel(raw)
    if rp is None:
        raise ValueError("无效路径")
    target = (root / rp).resolve()
    try:
        target.relative_to(root)
    except ValueError as e:
        raise ValueError("越权路径") from e
    return target


def list_project_workspace(kind: str = "project") -> dict:
    """列出当前创作空间工作区文件。"""
    _ = kind
    uid, pid, meta = _ctx()
    files = list_project_files(uid, pid, limit=300)
    return {
        "ok": True,
        "project": meta.get("name"),
        "project_id": pid,
        "root": meta.get("path"),
        "count": len(files),
        "files": [
            {"path": f.get("name"), "size": f.get("size"), "abs_path": f.get("abs_path")}
            for f in files
        ],
    }


def read_workspace_file(path: str, start_line: int = 0, end_line: int = 0) -> dict:
    """读取工作区文本文件。path 为相对工作区路径，如 SKILL.md 或 src/app.py。"""
    uid, pid, meta = _ctx()
    target = _resolve_rel(meta, path)
    if not target.is_file():
        return {"ok": False, "error": f"文件不存在：{path}"}
    if target.suffix.lower() in _SKIP_BIN:
        return {
            "ok": False,
            "error": f"二进制文件请用其他方式处理：{path}",
            "path": target.relative_to(Path(meta["path"]).resolve()).as_posix(),
        }
    text = target.read_text(encoding="utf-8", errors="replace")
    if len(text) > _TEXT_MAX:
        text = text[:_TEXT_MAX] + "\n…(截断)"
    lines = text.splitlines()
    s = max(0, int(start_line or 0))
    e = int(end_line or 0)
    if e > 0 and e > s:
        chunk = "\n".join(lines[s:e])
    else:
        chunk = text
    rel = target.relative_to(Path(meta["path"]).resolve()).as_posix()
    return {
        "ok": True,
        "path": rel,
        "project_id": pid,
        "lines": len(lines),
        "content": chunk,
    }


def write_workspace_file(
    path: str,
    content: str = "",
    mode: str = "overwrite",
    confirmed: Any = False,
    confirm_id: str = "",
) -> dict:
    """在工作区创建或修改文件。mode=overwrite 覆盖；mode=append 追加。

    覆盖已有文件时须用户确认（除非 AGENT_DESTRUCTIVE_CONFIRM=0）。
    """
    from services import destructive_confirm as DC

    uid, pid, meta = _ctx()
    target = _resolve_rel(meta, path)
    rel = target.relative_to(Path(meta["path"]).resolve()).as_posix()
    m = (mode or "overwrite").strip().lower()
    body = content if content is not None else ""
    if m == "append" and target.is_file():
        old = target.read_text(encoding="utf-8", errors="replace")
        body = old + body
        write_project_file(uid, pid, rel, body)
        return {
            "ok": True,
            "path": rel,
            "project_id": pid,
            "bytes": len(body.encode("utf-8")),
            "message": f"已追加写入工作区文件：{rel}",
        }

    # 新建文件可直接写；覆盖已有文件走确认
    need_gate = (
        DC.confirm_enabled()
        and m != "append"
        and target.is_file()
    )
    if need_gate:
        if DC.truthy_confirmed(confirmed) and confirm_id:
            item = DC.peek_pending(str(confirm_id), int(uid))
            if (
                not item
                or item.get("op") != "overwrite"
                or str(item.get("path") or "") != rel
                or str(item.get("project_id") or "") != str(pid)
            ):
                return {
                    "ok": False,
                    "error": "确认无效或已过期，请重新发起覆盖写入",
                    "need_confirm": True,
                }
            # 用 pending 里冻结的内容，防二次篡改
            if item.get("content") is not None:
                body = str(item.get("content"))
            DC.pop_pending(str(confirm_id), int(uid))
        else:
            cid = DC.create_pending(
                user_id=int(uid),
                op="overwrite",
                path=rel,
                project_id=str(pid),
                content=body,
                mode="overwrite",
                summary=f"覆盖写入 {rel}",
            )
            return {
                "ok": False,
                "need_confirm": True,
                "confirm_id": cid,
                "op": "overwrite",
                "path": rel,
                "project_id": pid,
                "message": f"覆盖「{rel}」需用户确认后才会写入",
            }

    write_project_file(uid, pid, rel, body)
    return {
        "ok": True,
        "path": rel,
        "project_id": pid,
        "bytes": len(body.encode("utf-8")),
        "message": f"已写入工作区文件：{rel}",
    }


def delete_workspace_file(
    path: str,
    confirmed: Any = False,
    confirm_id: str = "",
) -> dict:
    """删除工作区内的文件。默认需用户确认后才真正删除。"""
    from services import destructive_confirm as DC

    uid, pid, meta = _ctx()
    target = _resolve_rel(meta, path)
    if not target.exists():
        return {"ok": False, "error": f"文件不存在：{path}"}
    if target.is_dir():
        # 空目录删除也视为破坏性操作
        rel = target.relative_to(Path(meta["path"]).resolve()).as_posix()
        try:
            # 先探测是否空目录
            next(target.iterdir())
            return {"ok": False, "error": "只能删除空目录；请先删目录内文件"}
        except StopIteration:
            pass
        except OSError:
            return {"ok": False, "error": "只能删除空目录；请先删目录内文件"}
    else:
        rel = target.relative_to(Path(meta["path"]).resolve()).as_posix()

    if DC.confirm_enabled():
        if DC.truthy_confirmed(confirmed) and confirm_id:
            item = DC.peek_pending(str(confirm_id), int(uid))
            if (
                not item
                or item.get("op") != "delete"
                or str(item.get("path") or "") != rel
                or str(item.get("project_id") or "") != str(pid)
            ):
                return {
                    "ok": False,
                    "error": "确认无效或已过期，请重新发起删除",
                    "need_confirm": True,
                }
            DC.pop_pending(str(confirm_id), int(uid))
        else:
            cid = DC.create_pending(
                user_id=int(uid),
                op="delete",
                path=rel,
                project_id=str(pid),
                summary=f"删除 {rel}",
            )
            return {
                "ok": False,
                "need_confirm": True,
                "confirm_id": cid,
                "op": "delete",
                "path": rel,
                "project_id": pid,
                "message": f"删除「{rel}」需用户确认（将移入回收站）",
            }

    if target.is_dir():
        try:
            target.rmdir()
            return {"ok": True, "path": rel, "message": f"已删除空目录：{rel}"}
        except OSError:
            return {"ok": False, "error": "只能删除空目录；请先删目录内文件"}
    if not delete_project_file(uid, pid, rel):
        return {"ok": False, "error": f"删除失败：{rel}"}
    return {"ok": True, "path": rel, "message": f"已移入回收站：{rel}"}


def delete_workspace_files(
    paths: Any = None,
    confirmed: Any = False,
    confirm_id: str = "",
) -> dict:
    """批量删除工作区文件；一次确认列出全部路径。"""
    from services import destructive_confirm as DC

    uid, pid, meta = _ctx()
    raw = paths
    if isinstance(raw, str):
        items = [x.strip() for x in raw.replace(";", ",").split(",") if x.strip()]
    elif isinstance(raw, (list, tuple)):
        items = [str(x).strip() for x in raw if str(x).strip()]
    else:
        items = []
    if not items:
        return {"ok": False, "error": "请提供要删除的路径列表 paths"}
    if len(items) > 100:
        return {"ok": False, "error": "单次最多删除 100 个文件"}

    resolved: list = []
    missing: list = []
    for p in items:
        try:
            target = _resolve_rel(meta, p)
        except Exception:
            missing.append(p)
            continue
        if not target.is_file():
            missing.append(p)
            continue
        rel = target.relative_to(Path(meta["path"]).resolve()).as_posix()
        if rel not in resolved:
            resolved.append(rel)
    if not resolved:
        return {"ok": False, "error": "没有可删除的文件", "missing": missing}

    if DC.confirm_enabled():
        if DC.truthy_confirmed(confirmed) and confirm_id:
            item = DC.peek_pending(str(confirm_id), int(uid))
            want = set(resolved)
            got = set(str(x) for x in (item or {}).get("paths") or [])
            if (
                not item
                or item.get("op") != "delete_batch"
                or want != got
                or str(item.get("project_id") or "") != str(pid)
            ):
                return {
                    "ok": False,
                    "error": "确认无效或已过期，请重新发起批量删除",
                    "need_confirm": True,
                }
            DC.pop_pending(str(confirm_id), int(uid))
        else:
            cid = DC.create_pending(
                user_id=int(uid),
                op="delete_batch",
                paths=resolved,
                project_id=str(pid),
                summary=f"批量删除 {len(resolved)} 个文件",
            )
            return {
                "ok": False,
                "need_confirm": True,
                "confirm_id": cid,
                "op": "delete_batch",
                "paths": resolved,
                "missing": missing,
                "project_id": pid,
                "message": f"批量删除 {len(resolved)} 个文件需用户确认（将移入回收站）",
            }

    ok_paths = []
    fail_paths = []
    for rel in resolved:
        if delete_project_file(uid, pid, rel):
            ok_paths.append(rel)
        else:
            fail_paths.append(rel)
    return {
        "ok": bool(ok_paths) and not fail_paths,
        "paths": ok_paths,
        "failed": fail_paths,
        "missing": missing,
        "message": f"已移入回收站 {len(ok_paths)} 个"
        + (f"，失败 {len(fail_paths)} 个" if fail_paths else ""),
    }


_RUN_TIMEOUT_DEFAULT = 30
_RUN_TIMEOUT_MAX = 120
_RUN_OUTPUT_MAX = 80_000

# 允许的本地解释器（只执行工作区内已有代码，不会联网拉取第三方代码）
_ALLOWED_INTERPRETERS = frozenset(
    {
        "python",
        "python3",
        "py",
        "node",
        "nodejs",
        "ruby",
        "php",
        "lua",
        "java",
        "javac",
        "tsc",
        "pytest",
    }
)

# 包管理器 / 依赖拉取类：`npx --yes <任意包>`、`pip install <任意包>` 等价于
# 让调用方执行任意远程代码 → 默认禁用，仅在 STUDIO_ALLOW_PKG_MANAGER=1 时放行。
_PKG_MANAGERS = frozenset(
    {
        "npm",
        "npx",
        "pip",
        "pip3",
        "uv",
        "cargo",
        "go",
        "dotnet",
        "bun",
        "deno",
    }
)


def _pkg_manager_allowed() -> bool:
    return bool(STUDIO_ALLOW_PKG_MANAGER)


def _allowed_bins() -> frozenset:
    """当前生效的可执行白名单（随特性开关变化）。"""
    if _pkg_manager_allowed():
        return _ALLOWED_INTERPRETERS | _PKG_MANAGERS
    return _ALLOWED_INTERPRETERS

_DENY_SUBSTR = (
    "rm -rf /",
    "mkfs",
    "format ",
    ":(){",
    "shutdown",
    "reboot",
    "reg delete",
    "del /s",
    "rd /s",
    "remove-item -recurse",
)


def _clip_out(s: str, limit: int = _RUN_OUTPUT_MAX) -> str:
    t = s if isinstance(s, str) else str(s or "")
    if len(t) <= limit:
        return t
    return t[:limit] + f"\n…(输出截断，共 {len(t)} 字符)"


def _bin_name(token: str) -> str:
    base = Path(str(token or "").strip().strip('"').strip("'")).name
    if sys.platform == "win32" and base.lower().endswith((".exe", ".cmd", ".bat")):
        base = base.rsplit(".", 1)[0]
    return base.lower()


def _argv_from_command(command: str) -> List[str]:
    raw = (command or "").strip()
    if not raw:
        raise ValueError("command 不能为空")
    low = raw.lower()
    for bad in _DENY_SUBSTR:
        if bad in low:
            raise ValueError(f"命令包含禁止片段：{bad.strip()}")
    # 禁止管道/重定向/链式（强制用参数列表执行，避免 shell 注入）
    for ch in ("|", ";", "&", "`", "\n", "\r", ">", "<"):
        if ch in raw:
            raise ValueError(f"不支持 shell 元字符 `{ch}`，请用简单命令，例如：python main.py")
    if "$(" in raw or "${" in raw:
        raise ValueError("不支持命令替换语法")
    try:
        parts = shlex.split(raw, posix=(sys.platform != "win32"))
    except ValueError as e:
        raise ValueError(f"命令解析失败：{e}") from e
    if not parts:
        raise ValueError("命令为空")
    return parts


def _build_run_argv(
    *,
    meta: Dict[str, Any],
    command: str = "",
    file: str = "",
    args: Optional[Sequence[str]] = None,
) -> tuple[List[str], Path, str]:
    """返回 (argv, cwd, display_cmd)。"""
    root = Path(meta["path"]).resolve()
    extra = [str(a) for a in (args or []) if str(a).strip() != ""]
    for a in extra:
        if any(c in a for c in ("|", ";", "&", "`", "\n", ">", "<")):
            raise ValueError("参数含非法字符")

    file_rel = (file or "").strip()
    if file_rel:
        target = _resolve_rel(meta, file_rel)
        if not target.is_file():
            raise ValueError(f"文件不存在：{file_rel}")
        suf = target.suffix.lower()
        if suf == ".py":
            argv = [sys.executable or "python", str(target), *extra]
        elif suf in (".js", ".mjs", ".cjs"):
            argv = ["node", str(target), *extra]
        elif suf == ".ts":
            # 原实现是 `npx --yes tsx`（每次联网拉包再执行）→ 默认禁用；
            # 优先使用本机已安装的 tsx，其次才在允许包管理器时回退 npx。
            tsx = shutil.which("tsx")
            if tsx:
                argv = [tsx, str(target), *extra]
            elif _pkg_manager_allowed():
                argv = ["npx", "--yes", "tsx", str(target), *extra]
            else:
                raise ValueError(
                    "运行 .ts 需要本机已安装 tsx；如需允许 npx 联网拉包，"
                    "请显式设置 STUDIO_ALLOW_PKG_MANAGER=1"
                )
        elif suf in (".rb",):
            argv = ["ruby", str(target), *extra]
        elif suf in (".php",):
            argv = ["php", str(target), *extra]
        elif suf in (".go",):
            if not _pkg_manager_allowed():
                raise ValueError(
                    "运行 .go 需要 go 工具链联网拉取依赖，当前已禁用；"
                    "如需启用请设置 STUDIO_ALLOW_PKG_MANAGER=1"
                )
            argv = ["go", "run", str(target), *extra]
        else:
            raise ValueError(
                f"暂不支持直接运行该类型（{suf or '无扩展名'}）。"
                "请用 command，例如：python script.py"
            )
        return argv, root, " ".join(shlex.quote(x) for x in argv)

    parts = _argv_from_command(command)
    bin0 = _bin_name(parts[0])
    allowed = _allowed_bins()
    if bin0 not in allowed:
        if bin0 in _PKG_MANAGERS:
            raise ValueError(
                f"包管理器 {parts[0]} 已被禁用（可联网拉取任意第三方代码）。"
                "如确需安装依赖，请由管理员设置 STUDIO_ALLOW_PKG_MANAGER=1"
            )
        raise ValueError(
            f"不允许的程序：{parts[0]}。"
            f"可用：{', '.join(sorted(allowed))}"
        )
    # 相对脚本路径解析到工作区，避免 cwd 外文件
    fixed: List[str] = [parts[0]]
    for tok in parts[1:]:
        if tok.startswith("-"):
            fixed.append(tok)
            continue
        # 疑似工作区内相对路径
        cand = (root / tok.replace("\\", "/")).resolve()
        try:
            cand.relative_to(root)
            if cand.exists():
                fixed.append(str(cand))
                continue
        except ValueError:
            pass
        fixed.append(tok)
    fixed.extend(extra)
    # Windows: py launcher / python → 当前解释器更稳
    if bin0 in ("python", "python3", "py") and sys.executable:
        fixed[0] = sys.executable
    return fixed, root, " ".join(shlex.quote(x) for x in fixed)


# ══════════════════════════════════════════════════════════════════════
# 执行沙箱（bwrap + prlimit）
#
# 被执行的是**人工智能体生成的代码**，它可能刚读过用户上传的文件或检索过的网页，
# prompt injection 面比单智能体大得多。命令白名单只管「怎么调命令」，管不到
# 「代码内部能干什么」，所以这里补上三层隔离：
#   1. 文件系统：只读操作系统与解释器，仅当前项目目录可写，其余不可见
#   2. 网络：默认全断（--unshare-net）
#   3. 环境变量：白名单，杜绝子进程读到服务端密钥
#   4. 资源：prlimit 限 CPU / 地址空间 / 进程数 / 单文件大小
# ══════════════════════════════════════════════════════════════════════

#: 子进程可见的环境变量白名单。刻意**不含**任何 KEY/TOKEN/SECRET/PASS。
#: 需要额外的（如某个许可HOST），在 .env 里追加 STUDIO_SANDBOX_ENV_ALLOW。
_ENV_ALLOW_BASE: tuple = (
    "PATH", "HOME", "TMPDIR", "TEMP", "TMP",
    "LANG", "LC_ALL", "LC_CTYPE",
    "PYTHONUNBUFFERED", "PYTHONIOENCODING", "PYTHONDONTWRITEBYTECODE",
    "PYTHONHASHSEED", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE",
    "TERM", "TZ",
    # 保留 venv 标记，避免子进程落到系统 site-packages
    "VIRTUAL_ENV",
)

#: 只读挂载的操作系统目录（解释器、动态库、时区数据等都在里面）
_RO_BIND_DIRS: tuple = ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/lib32", "/libx32", "/opt")

_sandbox_probe_cache: Optional[Dict[str, Any]] = None


def _posix(p: Any) -> str:
    """把路径规整成 bwrap 认得的 POSIX 形式。

    bwrap 的参数一律按 Linux 路径解析；而 Windows 上 pathlib 会把 "/boot/x"
    显示成 "\\boot\\x"，直接拼进 argv 既错又让本地单测没法断言。
    Linux 路径里出现反斜杠极罕见（工作区路径由系统生成），统一回正是安全的。
    """
    return os.fspath(p).replace("\\", "/")


def _ro_roots() -> List[str]:
    """实际存在的只读挂载点（不同发行版不一定都有 /lib32 等）。"""
    return [d for d in _RO_BIND_DIRS if os.path.isdir(d)]


def _interpreter_prefixes() -> List[str]:
    """解释器所在的目录：虚拟环境必须单独挂载，否则沙箱里找不到 python 本体。"""
    out: List[str] = []
    for cand in (sys.prefix, getattr(sys, "base_prefix", None)):
        if not cand:
            continue
        cand = str(cand)
        if not os.path.isdir(cand):
            continue
        # 已经在只读根目录里就不用重复挂载
        if any(cand == d or cand.startswith(d.rstrip("/") + "/") for d in _ro_roots()):
            continue
        if cand not in out:
            out.append(cand)
    return out


def build_child_env() -> Dict[str, str]:
    """按白名单挑出子进程可见的环境变量。

    这是**修密钥泄露的关键**：原先直接 `os.environ.copy()`，子进程能读到
    AGENT_SECRET_KEY / QQ_SMTP_PASSWORD / 各家 API Key。
    """
    allow = set(_ENV_ALLOW_BASE) | set(STUDIO_SANDBOX_ENV_ALLOW)
    env: Dict[str, str] = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if ku in allow:
            env[k] = v
    return env


#: 在**子进程内部**调用 resource.setrlimit 的引导脚本。
#:
#: 为什么不是 preexec_fn？
#:   subprocess 的 preexec_fn 会在 fork 出来的子进程里重新跑 Python 解释器代码，
#:   而 uvicorn 是多线程进程（同步接口跑在线程池里）——官方文档明确写了
#:   "not safe to use in the presence of threads"，撞上 malloc/import 锁就会死锁。
#:   改成「先 exec 一个极小的 python -c，设完 rlimit 再 exec 真正目标」：
#:   子进程里不跑任何 Python 逻辑之外的东西，也没有锁竞争，安全且可测。
_RLIMIT_BOOTSTRAP = "\n".join(
    [
        "import os, resource, sys",
        "spec = sys.argv[1]",
        "argv = sys.argv[2:]",
        "for it in spec.split(','):",
        "    if not it: continue",
        "    k, _, v = it.partition('=')",
        "    try:",
        "        n = int(v)",
        "        soft, hard = resource.getrlimit(int(k))",
        "        # 非 root 提不了硬限额，硬设会 ValueError；夹到硬限额以内即可",
        "        lim = n if hard < 0 or n < hard else hard",
        "        resource.setrlimit(int(k), (lim, lim))",
        "    except Exception:",
        "        pass",
        "os.execvp(argv[0], argv)",
    ]
)


def _nproc_applies() -> bool:
    """RLIMIT_NPROC 对当前身份是否真的生效。

    内核 fork.c 里 `p->real_cred->user != INIT_USER` 的判断让 **root 完全豁免**；
    本机实测 `prlimit --nproc=4` 仍能 fork 出 12 个进程。所以 root 下发了也是
    自我安慰，进程数防线只能靠服务单元的 TasksMax（cgroup pids 控制器）。
    """
    return bool(hasattr(os, "geteuid")) and os.geteuid() != 0


def rlimit_spec() -> List[Tuple[int, int]]:
    """本次运行要下发的资源限额 [(资源号, 上限), ...]。

    与 build_sandbox_argv 里的 prlimit 参数同源（读同一批 config），但这一份
    **不依赖任何外部命令**：prlimit 不存在、或 bwrap 被关掉时，限额依然生效。
    两者不是替代关系，而是同一道防线的两种下发方式，都留着。
    """
    if resource is None:
        return []
    out: List[Tuple[int, int]] = []

    def _add(name: str, value: int) -> None:
        rid = getattr(resource, name, None)
        if rid is not None and value and value > 0:
            out.append((int(rid), int(value)))

    # 地址空间（对 root 同样有效，是内存的主要闸门）
    _add("RLIMIT_AS", int(STUDIO_SANDBOX_MEM_MB) * 1024 * 1024)
    # CPU 秒：超了内核直接 SIGXCPU / SIGKILL，兜住死循环
    _add("RLIMIT_CPU", int(STUDIO_SANDBOX_CPU_SEC))
    # 单文件写入上限：挡住「写满磁盘」
    _add("RLIMIT_FSIZE", int(STUDIO_SANDBOX_FSIZE_MB) * 1024 * 1024)
    if _nproc_applies():
        _add("RLIMIT_NPROC", int(STUDIO_SANDBOX_NPROC))
    return out


def encode_rlimit_spec(spec: Sequence[Tuple[int, int]]) -> str:
    """把限额编成引导脚本认得的紧凑串（`资源号=值` 逗号分隔）。"""
    return ",".join(f"{int(k)}={int(v)}" for k, v in spec if int(v) > 0)


def describe_rlimits(spec: Sequence[Tuple[int, int]]) -> Dict[str, int]:
    """把资源号翻回人能看的名字，给运行结果的回执用。"""
    if resource is None:
        return {}
    names = {
        int(getattr(resource, n)): n
        for n in ("RLIMIT_AS", "RLIMIT_CPU", "RLIMIT_FSIZE", "RLIMIT_NPROC")
        if getattr(resource, n, None) is not None
    }
    return {names.get(int(k), str(k)): int(v) for k, v in spec}


def build_rlimit_argv(
    argv: Sequence[str],
    spec: Optional[Sequence[Tuple[int, int]]] = None,
    python: Optional[str] = None,
) -> List[str]:
    """把命令包一层「先设 rlimit 再 exec」的引导层。

    :param spec: rlimit_spec() 的结果；None 时现算
    :return: 新 argv；环境不支持（无 resource 模块 / 无解释器）时原样返回
    """
    if resource is None or not argv:
        return list(argv)
    pairs = list(spec) if spec is not None else rlimit_spec()
    encoded = encode_rlimit_spec(pairs)
    if not encoded:
        return list(argv)
    exe = python or sys.executable
    if not exe:
        return list(argv)
    # 引导层必须**最外层**：先设限额，再 exec 后面的 bwrap/unshare/目标程序，
    # 限额随 exec 一路继承下去，无论后面套几层都跑不掉。
    return [exe, "-c", _RLIMIT_BOOTSTRAP, encoded, *argv]


def _detect_sandbox(force: bool = False) -> Dict[str, Any]:
    """探测沙箱可用性（结果缓存，避免每次运行都 which 一遍）。"""
    global _sandbox_probe_cache
    if _sandbox_probe_cache is not None and not force:
        return _sandbox_probe_cache

    info: Dict[str, Any] = {
        "enabled": False,
        "engine": "none",
        "reason": "",
        "net": bool(STUDIO_SANDBOX_NET),
    }
    if not STUDIO_SANDBOX:
        info["reason"] = "STUDIO_SANDBOX=0，已强制关闭"
    elif os.name != "posix":
        info["reason"] = f"仅支持 Linux/POSIX，当前平台 {os.name}"
    else:
        bw = shutil.which("bwrap")
        if not bw:
            info["reason"] = "未找到 bwrap，降级为『环境变量白名单 + 资源限额』"
        else:
            info["enabled"] = True
            info["engine"] = "bwrap"
            info["bwrap"] = bw
    if info["enabled"] and shutil.which("prlimit"):
        info["prlimit"] = shutil.which("prlimit")
    # bwrap 缺失时的出网兜底：unshare -n 只隔离网络命名空间，
    # 需要 CAP_SYS_ADMIN（root 才有），所以非 root 下即便存在也不算可用。
    unshare = shutil.which("unshare") if os.name == "posix" else None
    if unshare and (os.geteuid() == 0 if hasattr(os, "geteuid") else False):
        info["unshare"] = unshare
    _sandbox_probe_cache = info
    return info


def parse_self_cgroup(lines: Sequence[str], subsystem: str) -> str:
    """从 /proc/self/cgroup 的文本里取出某个子系统对应的 cgroup 相对路径。

    文件格式形如：
        6:pids:/user.slice/user-0.slice/session-13.scope
        2:memory:/user.slice/...
        1:name=systemd:/...
    中间那列可能是逗号分隔的多子系统（`cpu,cpuacct`）。
    """
    for ln in lines or ():
        parts = str(ln).strip().split(":", 2)
        if len(parts) != 3:
            continue
        for name in parts[1].split(","):
            if name.replace("name=", "") == subsystem:
                return parts[2]
    return ""


def cgroup_limits(
    cgroup_lines: Optional[Sequence[str]] = None,
    cgroup_root: str = "/sys/fs/cgroup",
) -> Dict[str, Any]:
    """读取**当前进程所在 cgroup** 的内存与进程数上限。

    为什么要有这个函数：`prlimit --nproc` 对 **root 完全无效**（内核 fork.c 里
    `p->real_cred->user != INIT_USER` 直接跳过 root），本机实测
    `--nproc=4` 仍可 fork 出 12 个进程。真正能挡住 fork 炸弹的是 cgroup 的
    pids/memory 控制器，而它们恰恰是 systemd 给服务单元加的那一层
    （toolstack.service: TasksMax=1024 / MemoryMax=1400M）。

    所以这里把「实际生效的资源上限」如实报出来，别再把 nproc 当成防线。
    """
    out: Dict[str, Any] = {
        "available": False,
        "memory_limit_bytes": None,
        "tasks_max": None,
        "nproc_enforced_by": "none",
        "reason": "",
    }

    if cgroup_lines is None:
        try:
            cgroup_lines = Path("/proc/self/cgroup").read_text(
                encoding="utf-8", errors="replace"
            ).splitlines()
        except OSError:
            # Windows / 无 /proc 的环境：如实说「检测不到」，不要缺键
            out["reason"] = "读不到 /proc/self/cgroup（当前平台不支持）"
            return out

    def _read(subsystem: str, fname: str) -> Optional[int]:
        rel = parse_self_cgroup(cgroup_lines, subsystem)
        if not rel:
            return None
        p = Path(cgroup_root) / subsystem / rel.lstrip("/") / fname
        try:
            raw = p.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return None
        if raw in ("max", ""):
            return None
        try:
            v = int(raw)
        except ValueError:
            return None
        # cgroup v1 的「无限制」不是 RLIMIT_INFINITY，而是 **按页对齐**后的
        # 9223372036854771712（比 2**63-1 小）。只判 >= 2**63-1 会漏掉它，
        # 把「没有限额」报成「有 8EB 的限额」——防线看着存在其实是虚的。
        return None if v >= (1 << 62) else v

    mem = _read("memory", "memory.limit_in_bytes")
    pids = _read("pids", "pids.max")
    out["memory_limit_bytes"] = mem
    out["tasks_max"] = pids
    out["available"] = mem is not None or pids is not None
    # 进程数防线实际由谁提供：没有 pids 限额就等于没有防线
    out["nproc_enforced_by"] = "cgroup(pids)" if pids else "none"
    return out


def _isolation_tier(info: Dict[str, Any]) -> str:
    """对外可机读的隔离档位（安全计划二）。

    - strong：bwrap 启用且默认断网
    - weak：无 bwrap、仅 env 白名单+限额 / unshare 兜底（**不得宣传为强隔离**）
    - permissive：显式放行出网
    - off：总闸关闭
    """
    if not STUDIO_SANDBOX:
        return "off"
    if STUDIO_SANDBOX_NET:
        return "permissive"
    if info.get("enabled") and str(info.get("engine") or "") == "bwrap":
        return "strong"
    return "weak"


def sandbox_status(*, force: bool = False) -> Dict[str, Any]:
    """给运维/自检看的沙箱状态（不含任何敏感值）。"""
    info = dict(_detect_sandbox(force=force))
    cg = cgroup_limits()
    net_isolation = (
        "bwrap(--unshare-net)" if info.get("enabled") and not STUDIO_SANDBOX_NET
        else "unshare -n" if info.get("unshare") and not STUDIO_SANDBOX_NET
        else "none(放行)" if STUDIO_SANDBOX_NET else "unavailable"
    )
    info.update(
        {
            "mem_mb": int(STUDIO_SANDBOX_MEM_MB),
            "cpu_sec": int(STUDIO_SANDBOX_CPU_SEC),
            "nproc": int(STUDIO_SANDBOX_NPROC),
            "fsize_mb": int(STUDIO_SANDBOX_FSIZE_MB),
            "ro_bind": _ro_roots(),
            "interpreter_prefixes": _interpreter_prefixes(),
            "env_allow": sorted(set(_ENV_ALLOW_BASE) | set(STUDIO_SANDBOX_ENV_ALLOW)),
            # 如实标注：root 身份下 RLIMIT_NPROC 不生效
            "nproc_applies": _nproc_applies(),
            "rlimits": describe_rlimits(rlimit_spec()),
            "strict_net": bool(STUDIO_SANDBOX_STRICT_NET),
            "net_isolation": net_isolation,
            "isolation_tier": _isolation_tier(info),
            "cgroup": cg,
        }
    )
    return info


def _infer_uid_from_path(raw: str) -> Optional[int]:
    """从 ``.../users/<uid>/...`` 路径推断用户 ID（Actor 子线程常丢失 ContextVar）。"""
    import re

    text = (raw or "").replace("\\", "/")
    m = re.search(r"/users/(\d+)(?:/|$)", text)
    if not m:
        return None
    try:
        return int(m.group(1))
    except Exception:
        return None


def _user_data_bind_dirs() -> Tuple[List[str], List[str]]:
    """返回 (只读挂载, 可写挂载)：用户 uploads / downloads。

    Co-Sight 工作目录是 ``.../cosight/run_*``，与 ``users/<uid>/uploads`` 分离；
    不挂载时沙箱内读附件绝对路径会 FileNotFoundError，画框/解压任务直接 blocked。
    downloads 需可写，否则标注结果无法落到可下载目录。

    注意：Co-Sight Actor 往往在**未拷贝 ContextVar** 的子线程里跑工具，
    ``user_upload_dir()`` 会落到 legacy ``workspace/uploads``，挂错目录。
    因此必须同时从 ``WORKSPACE_PATH`` / 环境变量推断 ``users/<uid>``。
    """
    ro: List[str] = []
    rw: List[str] = []
    uids: set = set()
    try:
        from config import (
            WORKSPACE,
            current_request_user_id,
            user_download_dir,
            user_upload_dir,
        )

        try:
            uid = current_request_user_id()
            if uid is not None:
                uids.add(int(uid))
        except Exception:
            pass
        for envk in ("WORKSPACE_PATH", "COSIGHT_WORKSPACE", "AGENT_SANDBOX_USER_HOME"):
            inferred = _infer_uid_from_path(os.environ.get(envk) or "")
            if inferred is not None:
                uids.add(inferred)

        for uid in sorted(uids):
            try:
                up = WORKSPACE / "users" / str(uid) / "uploads"
                dl = WORKSPACE / "users" / str(uid) / "downloads"
                if up.is_dir():
                    ro.append(str(up.resolve()))
                if dl.is_dir():
                    rw.append(str(dl.resolve()))
            except Exception:
                pass

        # ContextVar 可用时再补一轮（与上式通常相同）
        try:
            p = user_upload_dir()
            if p is not None and Path(p).is_dir():
                ro.append(str(Path(p).resolve()))
        except Exception:
            pass
        try:
            p = user_download_dir()
            if p is not None and Path(p).is_dir():
                rw.append(str(Path(p).resolve()))
        except Exception:
            pass

        for name, bucket in (("uploads", ro), ("downloads", rw)):
            try:
                p = WORKSPACE / name
                if p.is_dir():
                    bucket.append(str(p.resolve()))
            except Exception:
                pass
    except Exception:
        pass
    for key, bucket in (
        ("AGENT_SANDBOX_RO_BIND", ro),
        ("AGENT_SANDBOX_RW_BIND", rw),
    ):
        raw = (os.environ.get(key) or "").strip()
        if not raw:
            continue
        for part in raw.replace(";", os.pathsep).split(os.pathsep):
            part = part.strip()
            if part and os.path.isdir(part):
                try:
                    bucket.append(str(Path(part).resolve()))
                except Exception:
                    bucket.append(part)

    def _uniq(items: List[str]) -> List[str]:
        seen: set = set()
        out: List[str] = []
        for d in items:
            if d and d not in seen:
                seen.add(d)
                out.append(d)
        return out

    return _uniq(ro), _uniq(rw)


def build_sandbox_argv(
    argv: Sequence[str],
    cwd: Path,
    *,
    net: Optional[bool] = None,
    bwrap: str = "bwrap",
    prlimit: Optional[str] = None,
    extra_ro: Optional[Sequence[str]] = None,
    extra_rw: Optional[Sequence[str]] = None,
) -> List[str]:
    """把一条命令包进沙箱，返回新的 argv。**纯函数**，便于跨平台单测。

    :param cwd: 主可写工作目录（Co-Sight run 目录 / 创作空间项目目录）
    :param net: 是否放行网络；None 时跟随 STUDIO_SANDBOX_NET
    :param extra_ro: 额外只读挂载（如用户 uploads）
    :param extra_rw: 额外可写挂载（如用户 downloads）
    """
    root = _posix(cwd)
    allow_net = bool(STUDIO_SANDBOX_NET if net is None else net)

    inner: List[str] = [
        bwrap,
        # 父进程死了子进程立刻跟着死，避免留下孤儿
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
    ]
    if not allow_net:
        inner.append("--unshare-net")

    for d in _ro_roots():
        inner += ["--ro-bind", d, d]
    for p in _interpreter_prefixes():
        inner += ["--ro-bind", p, p]

    root_normalized = root.rstrip("/")

    def _under_root(path: str) -> bool:
        pp = _posix(path).rstrip("/")
        return pp == root_normalized or pp.startswith(root_normalized + "/")

    for d in extra_ro or ():
        if not d or not os.path.isdir(d):
            continue
        dd = _posix(d)
        if _under_root(dd):
            continue
        inner += ["--ro-bind", dd, dd]

    # 临时目录用 tmpfs：可写但不落盘，跑完即焚。
    # 必须挂在 --bind 工作目录**之前**：bwrap 按参数顺序叠加挂载，
    # 后置挂载会遮蔽前面的——若把 tmpfs 放在后面且工作目录在 /tmp 下，
    # 工作目录会被 tmpfs 盖掉，表现为 "Can't chdir to ...: No such file or directory"。
    if root_normalized not in ("/tmp", "/var/tmp") and not root_normalized.startswith(("/tmp/", "/var/tmp/")):
        inner += ["--tmpfs", "/tmp"]
    inner += ["--proc", "/proc", "--dev", "/dev"]

    inner += [
        # 主可写工作目录
        "--bind", root, root,
        "--chdir", root,
    ]
    for d in extra_rw or ():
        if not d or not os.path.isdir(d):
            continue
        dd = _posix(d)
        if _under_root(dd) or dd == root_normalized:
            continue
        inner += ["--bind", dd, dd]
    inner += list(argv)

    if not prlimit:
        return inner

    limit_flags = [
        # 地址空间：对 root 同样有效（RLIMIT_AS 没有 root 豁免）
        f"--as={int(STUDIO_SANDBOX_MEM_MB) * 1024 * 1024}",
        f"--cpu={int(STUDIO_SANDBOX_CPU_SEC)}",
        f"--fsize={int(STUDIO_SANDBOX_FSIZE_MB) * 1024 * 1024}",
    ]
    # RLIMIT_NPROC 对 root **不生效**（内核 fork.c 对 INIT_USER 直接放行），
    # 本机实测 `prlimit --nproc=4` 仍可 fork 出 12 个进程。这里照发不误：
    # 一旦将来改成非 root 运行就立刻生效；当下的进程数防线由服务单元的
    # TasksMax（cgroup pids 控制器）提供，二者互补，不可互相替代。
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        limit_flags.append(f"--nproc={int(STUDIO_SANDBOX_NPROC)}")

    return [prlimit, *limit_flags, "--"] + inner


def _normalize_argv_interpreter(argv: Sequence[str]) -> List[str]:
    """把裸 ``python`` / ``python3`` / ``py`` 换成当前进程解释器路径。

    线上故障：Co-Sight ``execute_code`` 拼出 ``python script.py``，沙箱内 PATH
    只有 ``/usr/bin`` 等系统目录（无 ``python`` 软链、venv 也不在 PATH），
    bwrap 报 ``execvp python: No such file or directory``，画框等任务被标 blocked。

    注意：**不要** ``Path(sys.executable).resolve()`` 跟随软链——venv 的
    ``.venv/bin/python`` 常链到 ``/usr/bin/python3.x``，resolve 后会丢掉
    venv 的 site-packages（Pillow 等），沙箱里变成 ``No module named 'PIL'``。
    """
    out = [str(x) for x in argv]
    if not out:
        return out
    bin0 = Path(out[0]).name.lower()
    if bin0 in ("python", "python3", "py") and sys.executable:
        # abspath 保留 venv 路径；不 follow symlink
        out[0] = str(Path(sys.executable).absolute())
    return out


def exec_sandboxed(
    argv: List[str],
    cwd: Path,
    timeout: float,
    *,
    require_feature_flag: bool = True,
) -> dict:
    """在沙箱内执行命令（bwrap / 断网 / 环境变量白名单 / rlimit）。

    :param require_feature_flag: True 时遵循 STUDIO_CODE_RUN_ENABLED（创作空间入口）；
        False 供多智能体 execute_code 使用——产品上已允许跑代码，但仍必须隔离。
    """
    argv = _normalize_argv_interpreter(argv)
    if require_feature_flag and not STUDIO_CODE_RUN_ENABLED:
        res = _code_run_disabled_result()
        res.update({"cwd": str(cwd), "command": " ".join(argv)})
        return res

    # 环境变量白名单：无论有没有沙箱都必须做——这是密钥泄露的那一刀
    env = build_child_env()
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    # 把当前解释器目录前置进 PATH，防止其它相对调用仍找不到
    path_parts = ["/usr/local/bin", "/usr/bin", "/bin"]
    try:
        # 同样不要 resolve()，否则 PATH 指到 /usr/bin 而非 .venv/bin
        py_dir = str(Path(sys.executable).absolute().parent)
        if py_dir and py_dir not in path_parts:
            path_parts.insert(0, py_dir)
    except Exception:
        pass
    env["PATH"] = os.pathsep.join(path_parts)
    # 显式带上 VIRTUAL_ENV，便于标准库定位 venv site-packages
    try:
        venv = os.environ.get("VIRTUAL_ENV") or ""
        if not venv and sys.prefix and sys.prefix != getattr(sys, "base_prefix", sys.prefix):
            venv = sys.prefix
        if venv:
            env["VIRTUAL_ENV"] = venv
    except Exception:
        pass
    env["HOME"] = str(cwd)
    env["PWD"] = str(cwd)

    sandbox = _detect_sandbox()
    runner = list(argv)
    net_isolated = False
    extra_ro, extra_rw = _user_data_bind_dirs()

    if sandbox["enabled"]:
        # bwrap：系统只读 + 用户 uploads 只读 + cwd/downloads 可写 + 默认断网
        runner = build_sandbox_argv(
            argv,
            cwd,
            bwrap=sandbox["bwrap"],
            prlimit=sandbox.get("prlimit"),
            extra_ro=extra_ro,
            extra_rw=extra_rw,
        )
        net_isolated = not bool(STUDIO_SANDBOX_NET)
    elif not STUDIO_SANDBOX_NET and STUDIO_SANDBOX:
        # 降级路径：没有 bwrap 也必须断网，否则「禁出网」就成了空话。
        unshare = sandbox.get("unshare")
        if unshare:
            runner = [unshare, "-n"] + runner
            net_isolated = True
        elif STUDIO_SANDBOX_STRICT_NET:
            # 既没有 bwrap 也没有可用的 unshare：宁可不跑，也不放一个能出网的子进程出去
            return {
                "ok": False,
                "error": (
                    "已禁止出网，但当前环境既没有 bwrap 也没有可用的 unshare，"
                    "无法落实网络隔离，已拒绝执行（如需放行请显式设置 STUDIO_SANDBOX_NET=1）"
                ),
                "cwd": str(cwd),
                "command": " ".join(argv),
                "sandbox": sandbox.get("engine", "none"),
                "net_isolated": False,
                "net_allowed": False,
            }

    # 资源限额（CPU/内存/进程数/文件大小）：在**子进程内部**用 resource.setrlimit 下发。
    # 它和 prlimit 是同一道防线的两种下发方式——prlimit 依赖外部命令，setrlimit 不依赖；
    # 都留着，任何一个生效就够。
    spec = rlimit_spec()
    runner = build_rlimit_argv(runner, spec)

    try:
        proc = subprocess.run(
            runner,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            shell=False,
        )
    except FileNotFoundError:
        return {
            "ok": False,
            "error": f"找不到可执行文件：{argv[0]}",
            "cwd": str(cwd),
            "command": " ".join(argv),
            "sandbox": sandbox.get("engine", "none"),
            "rlimits": describe_rlimits(spec),
            "net_isolated": net_isolated,
        }
    except subprocess.TimeoutExpired as e:
        out = _clip_out((e.stdout or "") if isinstance(e.stdout, str) else "")
        err = _clip_out((e.stderr or "") if isinstance(e.stderr, str) else "")
        return {
            "ok": False,
            "error": f"运行超时（>{int(timeout)}s）",
            "cwd": str(cwd),
            "command": " ".join(argv),
            "stdout": out,
            "stderr": err,
            "timed_out": True,
            "sandbox": sandbox.get("engine", "none"),
            "rlimits": describe_rlimits(spec),
            "net_isolated": net_isolated,
        }
    stdout = _clip_out(proc.stdout or "")
    stderr = _clip_out(proc.stderr or "")
    return {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "cwd": str(cwd),
        "command": " ".join(argv),
        "stdout": stdout,
        "stderr": stderr,
        "sandbox": sandbox.get("engine", "none"),
        "net_allowed": bool(STUDIO_SANDBOX_NET),
        "net_isolated": net_isolated,
        "rlimits": describe_rlimits(spec),
        "message": (
            f"退出码 {proc.returncode}"
            + ("" if proc.returncode == 0 else "（失败）")
        ),
    }


def _exec_in_workspace(argv: List[str], cwd: Path, timeout: float) -> dict:
    """创作空间入口：必须打开 STUDIO_CODE_RUN_ENABLED 才会真正执行。"""
    return exec_sandboxed(argv, cwd, timeout, require_feature_flag=True)


def _code_run_disabled_result(reason: str = "") -> dict:
    """运行能力未开放时的统一返回体（不启动任何子进程）。"""
    return {
        "ok": False,
        "disabled": True,
        "error": (
            "「创作空间运行代码」功能尚未开放"
            + (f"（{reason}）" if reason else "")
            + "。请把代码与预期输出写清楚，由用户自行在本地运行验证。"
        ),
    }


def run_workspace_command(
    command: str = "",
    file: str = "",
    args: Optional[Any] = None,
    timeout: float = _RUN_TIMEOUT_DEFAULT,
) -> dict:
    """
    在当前创作空间工作区目录下运行程序并返回 stdout/stderr，用于验证效果。
    - file: 相对路径（如 main.py），按扩展名选解释器
    - command: 简单命令（如 `python main.py` / `node app.js`），禁止管道与链式
    - args: 额外参数列表或空格分隔字符串

    注意：本能力受 config.STUDIO_CODE_RUN_ENABLED 总闸控制，默认关闭。
    """
    # 总闸必须在最前面：功能未开放时直接返回，既不解析参数、也不要求工作区上下文、
    # 更不会落到底层 subprocess（避免抛出「请先进入创作空间」这类无关错误）。
    if not STUDIO_CODE_RUN_ENABLED:
        out = _code_run_disabled_result()
        try:
            out["project_id"] = current_request_project_id()
        except Exception:
            pass
        return out

    uid, pid, meta = _ctx()
    _ = uid
    try:
        t = float(timeout or _RUN_TIMEOUT_DEFAULT)
    except (TypeError, ValueError):
        t = float(_RUN_TIMEOUT_DEFAULT)
    t = max(1.0, min(t, float(_RUN_TIMEOUT_MAX)))

    arg_list: List[str] = []
    if isinstance(args, (list, tuple)):
        arg_list = [str(a) for a in args]
    elif isinstance(args, str) and args.strip():
        try:
            arg_list = shlex.split(args, posix=(sys.platform != "win32"))
        except ValueError:
            arg_list = args.split()

    try:
        argv, cwd, display = _build_run_argv(
            meta=meta, command=command, file=file, args=arg_list
        )
    except ValueError as e:
        return {"ok": False, "error": str(e), "project_id": pid}

    result = _exec_in_workspace(argv, cwd, t)
    result["project_id"] = pid
    result["display_command"] = display
    return result
