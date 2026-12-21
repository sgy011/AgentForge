# -*- coding: utf-8 -*-
"""用户「打开文件夹」项目工作区：上传、列表、删除。"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from config import WORKSPACE

_SKIP_DIR = {".git", "node_modules", "__pycache__", ".venv", "venv", ".idea", ".vs", ".trash"}
_MAX_FILES = 800
_MAX_FILE_BYTES = 25 * 1024 * 1024
_TRASH_DIR = ".trash"
_TRASH_TTL_SEC = 7 * 24 * 3600  # 软删保留约 7 天


def projects_root(user_id: int) -> Path:
    p = WORKSPACE / "users" / str(int(user_id)) / "projects"
    p.mkdir(parents=True, exist_ok=True)
    return p


def project_dir(user_id: int, project_id: str) -> Path:
    pid = re.sub(r"[^A-Za-z0-9_\-]", "", (project_id or "").strip())[:40]
    if not pid:
        raise ValueError("无效项目 id")
    return projects_root(user_id) / pid


def _safe_rel(rel: str) -> Optional[Path]:
    raw = (rel or "").replace("\\", "/").strip().lstrip("/")
    if not raw or ".." in raw.split("/"):
        return None
    parts = [p for p in raw.split("/") if p and p not in (".",)]
    if any(p in _SKIP_DIR for p in parts[:-1]):
        return None
    if not parts:
        return None
    return Path(*parts)


def save_folder_upload(
    user_id: int,
    items: List[Tuple[str, bytes]],
    *,
    folder_name: str = "",
) -> Dict[str, Any]:
    """
    items: [(relative_path, content_bytes), ...]
    返回 project 元数据。
    """
    if not items:
        raise ValueError("未选择文件夹或文件夹为空")
    if len(items) > _MAX_FILES:
        raise ValueError(f"文件过多（最多 {_MAX_FILES} 个），请缩小范围后重试")

    # 顶层文件夹名
    top = (folder_name or "").strip()
    if not top:
        for rel, _ in items:
            first = rel.replace("\\", "/").split("/")[0].strip()
            if first:
                top = first
                break
    if not top:
        top = "project"
    top = re.sub(r'[<>:"|?*\\/]+', "_", top)[:80] or "project"

    pid = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
    root = project_dir(user_id, pid)
    root.mkdir(parents=True, exist_ok=True)

    saved = 0
    skipped = 0
    for rel, data in items:
        rp = _safe_rel(rel)
        if rp is None:
            skipped += 1
            continue
        # 去掉顶层重复名：folder/a.txt → a.txt 存到 root；或保留结构 folder/a.txt
        parts = list(rp.parts)
        if parts and parts[0] == top and len(parts) > 1:
            rp = Path(*parts[1:])
        if not rp.parts:
            skipped += 1
            continue
        if len(data) > _MAX_FILE_BYTES:
            skipped += 1
            continue
        dest = (root / rp).resolve()
        try:
            dest.relative_to(root.resolve())
        except ValueError:
            skipped += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        saved += 1

    if saved <= 0:
        try:
            root.rmdir()
        except Exception:
            pass
        raise ValueError("没有成功写入任何文件")

    meta = {
        "id": pid,
        "name": top,
        "path": str(root.resolve()),
        "rel_path": f"workspace/users/{int(user_id)}/projects/{pid}",
        "file_count": saved,
        "skipped": skipped,
        "created_at": int(time.time()),
    }
    (root / ".agentforge_project.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return meta


def load_meta(user_id: int, project_id: str) -> Optional[Dict[str, Any]]:
    try:
        root = project_dir(user_id, project_id)
    except ValueError:
        return None
    meta_p = root / ".agentforge_project.json"
    if meta_p.is_file():
        try:
            return json.loads(meta_p.read_text(encoding="utf-8"))
        except Exception:
            pass
    if root.is_dir():
        return {
            "id": project_id,
            "name": root.name,
            "path": str(root.resolve()),
            "rel_path": f"workspace/users/{int(user_id)}/projects/{project_id}",
            "file_count": sum(1 for _ in root.rglob("*") if _.is_file()),
        }
    return None


def list_projects(user_id: int, limit: int = 50) -> List[Dict[str, Any]]:
    """列出用户历史创作空间（按创建/修改时间倒序）。"""
    root = projects_root(user_id)
    items: List[Dict[str, Any]] = []
    try:
        dirs = [p for p in root.iterdir() if p.is_dir()]
    except Exception:
        dirs = []
    for p in dirs:
        meta = load_meta(user_id, p.name)
        if not meta:
            continue
        # 用目录 mtime 兜底排序
        try:
            mtime = int(p.stat().st_mtime)
        except Exception:
            mtime = 0
        row = dict(meta)
        row.setdefault("id", p.name)
        row["updated_at"] = int(row.get("updated_at") or row.get("created_at") or mtime)
        items.append(row)
    items.sort(key=lambda x: int(x.get("updated_at") or 0), reverse=True)
    return items[: max(1, min(int(limit or 50), 100))]


def list_project_files(user_id: int, project_id: str, limit: int = 300) -> List[Dict[str, Any]]:
    meta = load_meta(user_id, project_id)
    if not meta:
        return []
    root = Path(meta["path"])
    if not root.is_dir():
        return []
    try:
        purge_project_trash(user_id, project_id)
    except Exception:
        pass
    files: List[Dict[str, Any]] = []
    for p in sorted(root.rglob("*"), key=lambda x: str(x).lower()):
        if not p.is_file():
            continue
        if p.name == ".agentforge_project.json":
            continue
        if any(part in _SKIP_DIR for part in p.parts):
            continue
        rel = p.relative_to(root).as_posix()
        st = p.stat()
        files.append(
            {
                "area": "project",
                "name": rel,
                "basename": p.name,
                "size": st.st_size,
                "mtime": int(st.st_mtime),
                "path": f"{meta.get('rel_path')}/{rel}",
                "abs_path": str(p.resolve()),
                "url": f"/api/studio/project/file?project_id={project_id}&path={rel}",
            }
        )
        if len(files) >= limit:
            break
    return files


def add_files_to_project(
    user_id: int,
    project_id: str,
    items: List[Tuple[str, bytes]],
    *,
    folder_name: str = "",
) -> Dict[str, Any]:
    """向已有项目追加文件/子文件夹；保留相对路径。"""
    meta = load_meta(user_id, project_id)
    if not meta:
        raise ValueError("项目不存在")
    if not items:
        raise ValueError("未选择文件")
    if len(items) > _MAX_FILES:
        raise ValueError(f"文件过多（最多 {_MAX_FILES} 个）")

    root = Path(meta["path"]).resolve()
    root.mkdir(parents=True, exist_ok=True)
    top = (folder_name or "").strip()
    if not top:
        for rel, _ in items:
            first = rel.replace("\\", "/").split("/")[0].strip()
            if first and "/" in rel.replace("\\", "/"):
                top = first
                break

    saved = 0
    skipped = 0
    for rel, data in items:
        rp = _safe_rel(rel)
        if rp is None:
            skipped += 1
            continue
        parts = list(rp.parts)
        if top and parts and parts[0] == top and len(parts) > 1:
            # 若用户上传的是顶层文件夹，保留该文件夹名作为子目录
            pass
        if len(data) > _MAX_FILE_BYTES:
            skipped += 1
            continue
        dest = (root / rp).resolve()
        try:
            dest.relative_to(root)
        except ValueError:
            skipped += 1
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        saved += 1

    if saved <= 0:
        raise ValueError("没有成功写入任何文件")

    meta["file_count"] = sum(
        1 for p in root.rglob("*") if p.is_file() and p.name != ".agentforge_project.json"
    )
    meta["skipped"] = int(meta.get("skipped") or 0) + skipped
    meta["updated_at"] = int(time.time())
    (root / ".agentforge_project.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return meta


def write_project_file(user_id: int, project_id: str, rel: str, content: str) -> bool:
    """把文本写回工作区文件，供创作空间内编辑代码。"""
    meta = load_meta(user_id, project_id)
    if not meta:
        return False
    root = Path(meta["path"]).resolve()
    rp = _safe_rel(rel)
    if rp is None:
        return False
    target = (root / rp).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return False
    if target.is_dir():
        return False
    raw = content if isinstance(content, str) else str(content or "")
    if len(raw.encode("utf-8")) > _MAX_FILE_BYTES:
        raise ValueError("文件过大")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(raw, encoding="utf-8")
    return True


def _trash_root(project_root: Path) -> Path:
    p = project_root / _TRASH_DIR
    p.mkdir(parents=True, exist_ok=True)
    return p


def purge_project_trash(
    user_id: int,
    project_id: str,
    *,
    max_age_sec: int = _TRASH_TTL_SEC,
) -> int:
    """清理过期软删文件，返回删除件数。"""
    meta = load_meta(user_id, project_id)
    if not meta:
        return 0
    root = Path(meta["path"]).resolve()
    trash = root / _TRASH_DIR
    if not trash.is_dir():
        return 0
    now = time.time()
    n = 0
    for p in trash.rglob("*"):
        if not p.is_file():
            continue
        try:
            age = now - p.stat().st_mtime
        except OSError:
            continue
        if age >= max(60, int(max_age_sec)):
            try:
                p.unlink()
                n += 1
            except OSError:
                pass
    # 清空目录
    for p in sorted(trash.rglob("*"), reverse=True):
        if p.is_dir():
            try:
                p.rmdir()
            except OSError:
                pass
    return n


def delete_project_file(user_id: int, project_id: str, rel: str) -> bool:
    """软删：移入项目 ``.trash/``，保留相对路径便于排查；过期由 purge 清理。"""
    meta = load_meta(user_id, project_id)
    if not meta:
        return False
    root = Path(meta["path"]).resolve()
    rp = _safe_rel(rel)
    if rp is None:
        return False
    # 禁止直接操作回收站内路径
    if rp.parts and rp.parts[0] == _TRASH_DIR:
        return False
    target = (root / rp).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        return False
    if not target.is_file():
        return False
    trash = _trash_root(root)
    # 时间戳 + 扁平化相对路径，避免冲突
    stamp = time.strftime("%Y%m%d-%H%M%S")
    flat = "__".join(rp.parts)
    dest = trash / f"{stamp}__{flat}"
    n = 1
    while dest.exists():
        dest = trash / f"{stamp}__{flat}__{n}"
        n += 1
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        target.replace(dest)
    except OSError:
        try:
            dest.write_bytes(target.read_bytes())
            target.unlink()
        except OSError:
            return False
    # 旁路清理过期垃圾
    try:
        purge_project_trash(user_id, project_id)
    except Exception:
        pass
    return True


def restore_project_file(user_id: int, project_id: str, trash_name: str) -> Dict[str, Any]:
    """从回收站恢复：trash_name 为 .trash 下文件名。"""
    meta = load_meta(user_id, project_id)
    if not meta:
        return {"ok": False, "error": "项目不存在"}
    root = Path(meta["path"]).resolve()
    name = Path(str(trash_name or "")).name
    if not name or ".." in name:
        return {"ok": False, "error": "无效回收站条目"}
    src = (root / _TRASH_DIR / name).resolve()
    try:
        src.relative_to((root / _TRASH_DIR).resolve())
    except ValueError:
        return {"ok": False, "error": "越权路径"}
    if not src.is_file():
        return {"ok": False, "error": "回收站中不存在该文件"}
    # 从 stamp__a__b.txt 还原相对路径
    body = name
    if "__" in body:
        parts = body.split("__")
        # 去掉前缀时间戳；若末尾是冲突序号（纯数字）也去掉
        if parts and re.match(r"^\d{8}-\d{6}$", parts[0] or ""):
            parts = parts[1:]
        if parts and parts[-1].isdigit() and len(parts) > 1:
            parts = parts[:-1]
        rel = "/".join(parts) if parts else name
    else:
        rel = name
    rp = _safe_rel(rel)
    if rp is None:
        return {"ok": False, "error": "无法还原路径"}
    dest = (root / rp).resolve()
    try:
        dest.relative_to(root)
    except ValueError:
        return {"ok": False, "error": "越权路径"}
    if dest.exists():
        return {"ok": False, "error": f"目标已存在：{rp.as_posix()}，请先处理冲突"}
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        src.replace(dest)
    except OSError as e:
        return {"ok": False, "error": str(e)[:160]}
    return {"ok": True, "path": rp.as_posix(), "message": f"已恢复：{rp.as_posix()}"}


def project_system_hint(meta: Dict[str, Any]) -> str:
    from config import STUDIO_CODE_RUN_ENABLED

    path = meta.get("path") or ""
    rel = meta.get("rel_path") or ""
    name = meta.get("name") or "项目"
    if STUDIO_CODE_RUN_ENABLED:
        run_tool_line = (
            "5) run_workspace_command(file=… 或 command='python main.py') — 在工作区运行并验证输出\n"
        )
        run_rule_line = (
            "- 写完可运行代码后必须 run_workspace_command 验证，把退出码与关键输出写入回复\n"
        )
    else:
        # 运行能力尚未开放：不下发该工具说明，避免模型承诺无法执行的动作
        run_tool_line = ""
        run_rule_line = (
            "- 当前**没有代码运行能力**（功能未开放）：禁止声称「已运行/已验证输出」，"
            "写完代码后用 read_workspace_file 复查内容并提示用户本地运行\n"
        )
    return (
        f"【当前打开的文件夹工作区：{name}】\n"
        f"- 绝对路径：`{path}`\n"
        f"- 相对路径：`{rel}`\n"
        "你必须像 Cursor 一样直接在此文件夹内操作文件，不要用联网搜索代替本地读写。\n"
        "可用工具（优先）：\n"
        "1) list_workspace_files(kind=project) — 列出工作区文件\n"
        "2) read_workspace_file(path=相对路径) — 读取文件\n"
        "3) write_workspace_file(path, content, mode=overwrite|append) — 创建或修改文件\n"
        "4) delete_workspace_file(path) — 删除文件\n"
        f"{run_tool_line}"
        "也可使用 file_read / file_saver / file_str_replace（路径相对工作区）。\n"
        "规则：\n"
        "- 先 list/read 再改；path 用相对路径，如 `SKILL.md` 或 `src/app.py`\n"
        f"{run_rule_line}"
        "- 所有新建/修改/删除/运行都必须落在当前工作区，禁止改到无关目录\n"
        "- 完成任务后在回复中列出改动过的路径\n"
        "- 禁止只口述方案而不调用写文件工具（除非用户明确只要文字说明）"
    )
