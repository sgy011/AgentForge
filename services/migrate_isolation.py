# -*- coding: utf-8 -*-
"""一次性：把隔离前的历史/文件归属到原账号，避免改隔离后旧账号看不到记录。"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

from config import AUTH_DB_PATH, WORKSPACE

_MARKER = WORKSPACE / "profile" / ".isolation_migrated_v1"
_RADAR = WORKSPACE / "profile" / "radar_history.json"
_REPORTS = WORKSPACE / "profile" / "analysis_reports.json"
_LEGACY_UP = WORKSPACE / "uploads"
_LEGACY_DL = WORKSPACE / "downloads"

# 无法匹配到具体用户时，归到最早种子账号（demo）
_DEFAULT_LEGACY_UID = 1


def _load_json(path: Path) -> List[Dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_json(path: Path, items: List[Dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")


def _existing_user_ids() -> Set[int]:
    out: Set[int] = set()
    try:
        con = sqlite3.connect(str(AUTH_DB_PATH), timeout=10)
        try:
            for (uid,) in con.execute("SELECT id FROM users"):
                out.add(int(uid))
        finally:
            con.close()
    except Exception:
        pass
    return out


def _resolve_owner(
    *,
    ts: Optional[int],
    report_path: str,
    source_file: str,
    title: str,
    reports: List[Dict[str, Any]],
    users: Set[int],
) -> int:
    """用分析报告里的同时间/同文件名反查归属。"""
    rp = (report_path or "").strip()
    sf = (source_file or "").strip()
    title_s = (title or "").strip()
    best: Optional[int] = None
    best_score = -1
    for it in reports:
        uid = it.get("user_id")
        if uid is None:
            continue
        try:
            uid_i = int(uid)
        except (TypeError, ValueError):
            continue
        if users and uid_i not in users:
            continue
        score = 0
        it_title = (it.get("title") or "").strip()
        it_ts = it.get("created_at")
        try:
            it_ts_i = int(it_ts) if it_ts is not None else None
        except (TypeError, ValueError):
            it_ts_i = None
        if ts and it_ts_i and abs(it_ts_i - int(ts)) <= 5:
            score += 100
        if rp and (rp in it_title or it_title in rp or rp.replace(".docx", "") in it_title):
            score += 40
        if sf and sf in (it.get("input_excerpt") or ""):
            score += 30
        if title_s and title_s[:40] and title_s[:40] in (it.get("input_excerpt") or it_title):
            score += 20
        if it.get("kind") == "project":
            score += 5
        if score > best_score:
            best_score = score
            best = uid_i
    if best is not None and best_score >= 40:
        return best
    if _DEFAULT_LEGACY_UID in users or not users:
        return _DEFAULT_LEGACY_UID
    return min(users) if users else _DEFAULT_LEGACY_UID


def _move_if_present(src: Path, dest_dir: Path) -> None:
    if not src.is_file():
        return
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.resolve() == src.resolve():
        return
    if dest.is_file():
        # 目标已有同名：保留用户目录内的，删掉全局副本以免串号可读
        try:
            src.unlink()
        except OSError:
            pass
        return
    try:
        shutil.move(str(src), str(dest))
    except OSError:
        try:
            shutil.copy2(str(src), str(dest))
            src.unlink()
        except OSError:
            pass


def _claim_named_files(uid: int, names: Set[str]) -> None:
    up = WORKSPACE / "users" / str(uid) / "uploads"
    dl = WORKSPACE / "users" / str(uid) / "downloads"
    for name in names:
        n = Path(name).name
        if not n or n.startswith("."):
            continue
        _move_if_present(_LEGACY_UP / n, up)
        _move_if_present(_LEGACY_DL / n, dl)


def run_isolation_migration(*, force: bool = False) -> Dict[str, Any]:
    """回填雷达 user_id，并把历史引用过的上传/下载文件迁入对应用户目录。"""
    if _MARKER.is_file() and not force:
        return {"ok": True, "skipped": True, "reason": "already migrated"}

    users = _existing_user_ids()
    reports = _load_json(_REPORTS)
    radar = _load_json(_RADAR)

    radar_fixed = 0
    owned_files: Dict[int, Set[str]] = {}

    for it in radar:
        uid_raw = it.get("user_id")
        try:
            uid = int(uid_raw) if uid_raw is not None else None
        except (TypeError, ValueError):
            uid = None
        if uid is None:
            uid = _resolve_owner(
                ts=it.get("ts"),
                report_path=str(it.get("report_path") or ""),
                source_file=str(it.get("source_file") or ""),
                title=str(it.get("title") or ""),
                reports=reports,
                users=users,
            )
            it["user_id"] = uid
            radar_fixed += 1
        names = owned_files.setdefault(uid, set())
        for key in ("report_path", "source_file"):
            v = (it.get(key) or "").strip()
            if v:
                names.add(Path(v).name)

    # 分析报告里可能带下载文件名（title 常为报告文件 stem）
    for it in reports:
        try:
            uid = int(it["user_id"]) if it.get("user_id") is not None else None
        except (TypeError, ValueError):
            uid = None
        if uid is None:
            continue
        names = owned_files.setdefault(uid, set())
        title = (it.get("title") or "").strip()
        meta = it.get("meta") if isinstance(it.get("meta"), dict) else {}
        for cand in (
            title,
            f"{title}.docx",
            f"{title}.md",
            meta.get("filename"),
            meta.get("output_filename"),
            meta.get("download_name"),
            meta.get("report_path"),
        ):
            if cand:
                names.add(Path(str(cand)).name)

    if radar:
        _save_json(_RADAR, radar)

    moved_users = 0
    for uid, names in owned_files.items():
        if not names:
            continue
        _claim_named_files(uid, names)
        moved_users += 1

    # 未在历史中引用的全局文件：保留在 legacy 目录，下载接口不再对任意用户开放
    leftover_up = (
        sum(1 for p in _LEGACY_UP.iterdir() if p.is_file() and p.name != ".gitkeep")
        if _LEGACY_UP.is_dir()
        else 0
    )
    leftover_dl = (
        sum(1 for p in _LEGACY_DL.iterdir() if p.is_file() and p.name != ".gitkeep")
        if _LEGACY_DL.is_dir()
        else 0
    )

    _MARKER.parent.mkdir(parents=True, exist_ok=True)
    _MARKER.write_text(
        json.dumps(
            {
                "radar_fixed": radar_fixed,
                "owners": {str(k): sorted(v) for k, v in owned_files.items()},
                "leftover_uploads": leftover_up,
                "leftover_downloads": leftover_dl,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return {
        "ok": True,
        "skipped": False,
        "radar_fixed": radar_fixed,
        "owners": len(owned_files),
        "leftover_uploads": leftover_up,
        "leftover_downloads": leftover_dl,
    }


def ensure_migrated() -> None:
    if os.getenv("AGENT_SKIP_ISOLATION_MIGRATE", "").strip() in ("1", "true", "yes"):
        return
    try:
        run_isolation_migration()
    except Exception:
        # 迁移失败不阻塞启动
        pass
