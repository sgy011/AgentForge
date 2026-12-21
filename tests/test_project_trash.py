# -*- coding: utf-8 -*-
"""创作空间软删回收站：移入 .trash、TTL 清理、可恢复。"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from services import user_project as UP


def _make_project(tmp_path, monkeypatch, uid=1, pid="proj1"):
    root = tmp_path / "users" / str(uid) / "projects" / pid
    root.mkdir(parents=True)
    meta = {
        "id": pid,
        "path": str(root),
        "rel_path": f"users/{uid}/projects/{pid}",
        "name": "t",
    }
    (root / ".agentforge_project.json").write_text(
        json.dumps(meta), encoding="utf-8"
    )
    monkeypatch.setattr(UP, "WORKSPACE", tmp_path)
    monkeypatch.setattr(UP, "load_meta", lambda user_id, project_id: meta)
    return root, meta


def test_soft_delete_moves_to_trash_and_restore(tmp_path, monkeypatch):
    root, _ = _make_project(tmp_path, monkeypatch)
    f = root / "notes" / "a.txt"
    f.parent.mkdir(parents=True)
    f.write_text("hello", encoding="utf-8")

    assert UP.delete_project_file(1, "proj1", "notes/a.txt") is True
    assert not f.exists()
    trash_files = list((root / ".trash").glob("*"))
    assert len(trash_files) == 1
    assert trash_files[0].read_text(encoding="utf-8") == "hello"

    # 列表应跳过 .trash
    files = UP.list_project_files(1, "proj1")
    assert all(not str(x.get("name", "")).startswith(".trash") for x in files)

    out = UP.restore_project_file(1, "proj1", trash_files[0].name)
    assert out.get("ok") is True
    assert (root / "notes" / "a.txt").read_text(encoding="utf-8") == "hello"


def test_purge_expired_trash(tmp_path, monkeypatch):
    root, _ = _make_project(tmp_path, monkeypatch)
    trash = root / ".trash"
    trash.mkdir()
    old = trash / "20200101-000000__old.txt"
    old.write_text("x", encoding="utf-8")
    # 改 mtime 为很久以前
    old_ts = time.time() - 10 * 24 * 3600
    import os

    os.utime(old, (old_ts, old_ts))
    n = UP.purge_project_trash(1, "proj1", max_age_sec=7 * 24 * 3600)
    assert n >= 1
    assert not old.exists()


def test_batch_delete_needs_confirm(tmp_path, monkeypatch):
    from services import destructive_confirm as DC
    from tools import workspace_files as WF

    monkeypatch.setenv("AGENT_DESTRUCTIVE_CONFIRM", "1")
    with DC._lock:
        DC._PENDING.clear()

    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.txt").write_text("a", encoding="utf-8")
    (root / "b.txt").write_text("b", encoding="utf-8")

    monkeypatch.setattr(WF, "current_request_user_id", lambda: 2)
    monkeypatch.setattr(WF, "current_request_project_id", lambda: "p")
    monkeypatch.setattr(
        WF, "load_meta", lambda uid, pid: {"path": str(root), "id": pid}
    )
    monkeypatch.setattr(WF, "delete_project_file", UP.delete_project_file)
    monkeypatch.setattr(UP, "load_meta", lambda uid, pid: {"path": str(root), "id": pid})

    r1 = WF.delete_workspace_files(paths=["a.txt", "b.txt"])
    assert r1.get("need_confirm") is True
    assert r1.get("op") == "delete_batch"
    assert set(r1.get("paths") or []) == {"a.txt", "b.txt"}
    assert (root / "a.txt").is_file()

    ev = DC.extract_confirm_payload(r1)
    assert ev and "a.txt" in ev["message"] and "b.txt" in ev["message"]

    out = DC.execute_pending(r1["confirm_id"], 2)
    assert out.get("ok") is True
    assert not (root / "a.txt").exists()
    assert not (root / "b.txt").exists()
    assert list((root / ".trash").glob("*"))
