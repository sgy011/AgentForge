# -*- coding: utf-8 -*-
"""Cosight run 目录索引：续作可复用上一轮工作区，并落盘 manifest。

每轮默认仍新建 ``run_<时间戳>_<pid>/``；当判定为文档续作且
``COSIGHT_REUSE_RUN`` 未关闭时，复用 ``last_run.json`` 指向的目录
（默认 24h 内有效），使「再改一遍」能看到上一轮中间文件。
"""
from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _env_flag(name: str, default: str = "1") -> bool:
    return (os.environ.get(name) or default).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def reuse_enabled() -> bool:
    return _env_flag("COSIGHT_REUSE_RUN", "1")


def reuse_max_age_hours() -> float:
    try:
        return max(0.5, float(os.environ.get("COSIGHT_REUSE_MAX_HOURS") or "24"))
    except ValueError:
        return 24.0


def cosight_root(user_id: Optional[int]) -> Path:
    from config import WORKSPACE

    uid = int(user_id) if user_id is not None else 0
    p = Path(WORKSPACE) / "users" / str(uid) / "cosight"
    p.mkdir(parents=True, exist_ok=True)
    return p


def last_run_path(user_id: Optional[int]) -> Path:
    return cosight_root(user_id) / "last_run.json"


def read_last_run(user_id: Optional[int]) -> Optional[Dict[str, Any]]:
    path = last_run_path(user_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception as e:  # noqa: BLE001
        logger.debug("read last_run failed: %s", e)
        return None


def _age_hours(ts: float) -> float:
    return max(0.0, (time.time() - float(ts)) / 3600.0)


def new_run_dir(user_id: Optional[int]) -> Path:
    import uuid

    root = cosight_root(user_id)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    # 同秒同 pid 再开一轮时避免目录名撞车
    run = root / f"run_{stamp}_{os.getpid()}_{uuid.uuid4().hex[:6]}"
    run.mkdir(parents=True, exist_ok=True)
    return run


def resolve_run_dir(
    user_id: Optional[int],
    *,
    reuse: bool = False,
    work_space: Optional[str] = None,
) -> Dict[str, Any]:
    """解析本轮 Cosight 工作区。

    返回 ``{path, reused, run_id, from_last}``。
    """
    if work_space:
        p = Path(work_space)
        p.mkdir(parents=True, exist_ok=True)
        return {
            "path": p,
            "reused": False,
            "run_id": p.name,
            "from_last": False,
        }

    if reuse and reuse_enabled():
        last = read_last_run(user_id)
        if last:
            cand = Path(str(last.get("run_dir") or ""))
            created = float(last.get("created_at") or 0)
            if (
                cand.is_dir()
                and cand.name.startswith("run_")
                and _age_hours(created or cand.stat().st_mtime) <= reuse_max_age_hours()
            ):
                return {
                    "path": cand,
                    "reused": True,
                    "run_id": cand.name,
                    "from_last": True,
                }

    run = new_run_dir(user_id)
    return {
        "path": run,
        "reused": False,
        "run_id": run.name,
        "from_last": False,
    }


def write_run_manifest(
    run_dir: Path,
    *,
    user_id: Optional[int],
    question: str = "",
    reused: bool = False,
    deliverables: Optional[List[str]] = None,
    tool_ok: int = 0,
    tool_fail: int = 0,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """写入 run 内 manifest.json，并更新 last_run.json。"""
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    created = time.time()
    # 保留首次创建时间
    man_path = run_dir / "manifest.json"
    prev: Dict[str, Any] = {}
    if man_path.is_file():
        try:
            prev = json.loads(man_path.read_text(encoding="utf-8")) or {}
            created = float(prev.get("created_at") or created)
        except Exception:
            prev = {}
    payload: Dict[str, Any] = {
        "run_id": run_dir.name,
        "run_dir": str(run_dir.resolve()),
        "user_id": int(user_id) if user_id is not None else 0,
        "created_at": created,
        "updated_at": time.time(),
        "reused": bool(reused or prev.get("reused")),
        "turns": int(prev.get("turns") or 0) + 1,
        "last_question": (question or "")[:500],
        "deliverables": list(deliverables or prev.get("deliverables") or [])[:40],
        "tool_ok": int(tool_ok),
        "tool_fail": int(tool_fail),
    }
    if extra:
        payload["extra"] = extra
    try:
        man_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("write manifest failed: %s", e)
    try:
        last_run_path(user_id).write_text(
            json.dumps(
                {
                    "run_id": payload["run_id"],
                    "run_dir": payload["run_dir"],
                    "created_at": payload["created_at"],
                    "updated_at": payload["updated_at"],
                    "turns": payload["turns"],
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("write last_run failed: %s", e)
    return payload


def summarize_tool_trace(tool_trace: Optional[List[Dict[str, Any]]]) -> Dict[str, int]:
    ok = fail = 0
    for item in tool_trace or []:
        if not isinstance(item, dict):
            continue
        if "ok" not in item:
            continue
        if item.get("ok"):
            ok += 1
        else:
            fail += 1
    return {"tool_ok": ok, "tool_fail": fail}
