# -*- coding: utf-8 -*-
"""破坏性操作确认闸门：未确认不得删/覆盖；确认后才落盘。"""
from __future__ import annotations

from pathlib import Path

import pytest

from services import destructive_confirm as DC
from tools import workspace_files as WF


@pytest.fixture(autouse=True)
def _enable_confirm(monkeypatch):
    monkeypatch.setenv("AGENT_DESTRUCTIVE_CONFIRM", "1")
    # 清空 pending
    with DC._lock:
        DC._PENDING.clear()


def test_delete_requires_confirm_then_executes(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    f = root / "a.txt"
    f.write_text("keep", encoding="utf-8")

    monkeypatch.setattr(WF, "current_request_user_id", lambda: 7)
    monkeypatch.setattr(WF, "current_request_project_id", lambda: "p1")
    monkeypatch.setattr(
        WF,
        "load_meta",
        lambda uid, pid: {"path": str(root), "id": pid},
    )

    def _del(uid, pid, rel):
        p = root / rel
        if not p.is_file():
            return False
        p.unlink()
        return True

    monkeypatch.setattr(WF, "delete_project_file", _del)

    r1 = WF.delete_workspace_file("a.txt")
    assert r1.get("need_confirm") is True
    assert f.is_file(), "未确认不得删除"
    cid = r1["confirm_id"]

    # 无 token 的 confirmed 无效
    r_bad = WF.delete_workspace_file("a.txt", confirmed=True, confirm_id="nope")
    assert r_bad.get("ok") is False
    assert f.is_file()

    # 工具二次确认路径
    r2 = WF.delete_workspace_file("a.txt", confirmed=True, confirm_id=cid)
    assert r2.get("ok") is True
    assert not f.exists()

    # API execute_pending 路径（直接落盘）
    f.write_text("again", encoding="utf-8")
    r3 = WF.delete_workspace_file("a.txt")
    monkeypatch.setattr(
        "services.user_project.delete_project_file",
        _del,
    )
    out = DC.execute_pending(r3["confirm_id"], 7)
    assert out.get("ok") is True
    assert not f.exists()


def test_overwrite_requires_confirm(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    f = root / "b.txt"
    f.write_text("old", encoding="utf-8")

    monkeypatch.setattr(WF, "current_request_user_id", lambda: 3)
    monkeypatch.setattr(WF, "current_request_project_id", lambda: "p2")
    monkeypatch.setattr(
        WF,
        "load_meta",
        lambda uid, pid: {"path": str(root), "id": pid},
    )

    def _write(uid, pid, rel, body):
        (root / rel).write_text(body, encoding="utf-8")
        return True

    monkeypatch.setattr(WF, "write_project_file", _write)

    r1 = WF.write_workspace_file("b.txt", "new", mode="overwrite")
    assert r1.get("need_confirm") is True
    assert f.read_text(encoding="utf-8") == "old"
    cid = r1["confirm_id"]

    r2 = WF.write_workspace_file(
        "b.txt", "ignored", mode="overwrite", confirmed=True, confirm_id=cid
    )
    assert r2.get("ok") is True
    # pending 冻结的是首次 "new"
    assert f.read_text(encoding="utf-8") == "new"


def test_new_file_write_no_confirm(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()

    monkeypatch.setattr(WF, "current_request_user_id", lambda: 1)
    monkeypatch.setattr(WF, "current_request_project_id", lambda: "p3")
    monkeypatch.setattr(
        WF,
        "load_meta",
        lambda uid, pid: {"path": str(root), "id": pid},
    )
    def _write(uid, pid, rel, body):
        (root / rel).write_text(body, encoding="utf-8")
        return True

    monkeypatch.setattr(WF, "write_project_file", _write)

    r = WF.write_workspace_file("fresh.txt", "hello", mode="overwrite")
    assert r.get("ok") is True
    assert not r.get("need_confirm")
    assert (root / "fresh.txt").read_text(encoding="utf-8") == "hello"


def test_reject_pending_keeps_file(tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    f = root / "c.txt"
    f.write_text("x", encoding="utf-8")

    monkeypatch.setattr(WF, "current_request_user_id", lambda: 9)
    monkeypatch.setattr(WF, "current_request_project_id", lambda: "p9")
    monkeypatch.setattr(
        WF,
        "load_meta",
        lambda uid, pid: {"path": str(root), "id": pid},
    )
    monkeypatch.setattr(
        WF,
        "delete_project_file",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not delete")),
    )

    r1 = WF.delete_workspace_file("c.txt")
    assert DC.reject_pending(r1["confirm_id"], 9) is True
    assert f.is_file()


def test_extract_confirm_payload():
    ev = DC.extract_confirm_payload(
        {
            "ok": False,
            "need_confirm": True,
            "confirm_id": "abc",
            "op": "delete",
            "path": "x.txt",
            "message": "待确认",
        }
    )
    assert ev and ev["type"] == "confirm"
    assert ev["confirm_id"] == "abc"
    assert DC.extract_confirm_payload({"ok": True}) is None


def test_sandbox_no_plain_fallback(monkeypatch):
    """沙箱失败不得降级到 plain Popen + 全环境。"""
    from vendor.cosight.cosight_app.cosight.tool.interpreters import (
        subprocess_interpreter as SI,
    )

    class Boom:
        def __call__(self, *a, **k):
            raise RuntimeError("bwrap missing")

    monkeypatch.setattr(
        "tools.workspace_files.exec_sandboxed",
        Boom(),
    )
    interp = SI.SubprocessInterpreter(require_confirm=False)
    monkeypatch.setattr(interp, "_workspace_dir", lambda: Path("."))
    out, err, code = interp._run_cmd(["python", "-c", "print(1)"], Path("x.py"))
    assert code == 1
    assert "sandbox" in (err or "").lower() or "failed" in (err or "").lower()
    assert out == ""
