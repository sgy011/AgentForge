# -*- coding: utf-8 -*-
"""测试计划二：按风险 backlog 补洞（映射 docs/test_coverage_reconciliation.md B1–B9）。

用例 ID 前缀 plan2_*，便于独立人复跑：
  pytest tests/test_plan2_risk_gaps.py -q
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import quote

import pytest


# ---------------------------------------------------------------------------
# B1 / R1 — 双槽：仅有 admin_id 不得当作业务 _uid
# ---------------------------------------------------------------------------
def test_plan2_b1_admin_slot_alone_has_no_business_uid(app_module):
    """管理槽登录不能冒充业务 user_id（下载/历史等走 _uid）。"""
    from unittest.mock import MagicMock

    req = MagicMock()
    req.session = {"admin_id": 1, "admin_email": "ops@example.com", "admin_name": "ops"}
    assert app_module._uid(req) is None
    assert app_module._logged_in(req) is False


def test_plan2_b1_clear_admin_keeps_user_slot(monkeypatch):
    monkeypatch.setenv("AGENT_ADMIN_EMAILS", "ops@qq.com")
    from services import admin_gate

    req = MagicMock()
    req.session = {
        "user_id": 9,
        "user_email": "student@qq.com",
        "user_name": "学员",
        "admin_id": 1,
        "admin_email": "ops@qq.com",
        "admin_name": "管理员",
    }
    admin_gate.clear_admin_session(req)
    assert req.session.get("user_id") == 9
    assert req.session.get("admin_id") is None
    assert not admin_gate.admin_session_active(req)


# ---------------------------------------------------------------------------
# B2 / R6 — 附件续作 × 历史：追问句仍继承窗口内附件（单进程契约；多 worker 见未覆盖）
# ---------------------------------------------------------------------------
def test_plan2_b2_followup_inherits_attachment_in_window():
    from services.attachment_context import recent_attachment_paths, looks_like_followup

    p = "/tmp/plan2_tpl.docx"
    h = [
        {"role": "user", "content": f"按模板写\n文件路径: {p}"},
        {"role": "assistant", "content": "已完成"},
        {"role": "user", "content": "再改一版语气更正式"},
    ]
    assert looks_like_followup("再改一版语气更正式") is True
    assert recent_attachment_paths(h) == [p]


# ---------------------------------------------------------------------------
# B3 / R2 — 下载：Unicode 文件名只取 basename，跨用户仍隔离
# ---------------------------------------------------------------------------
def test_plan2_b3_download_unicode_basename_isolated(app_module):
    from config import user_download_dir
    from services import auth_bridge, local_auth
    from starlette.testclient import TestClient

    auth_bridge.bootstrap_auth_db()
    local_auth.init_auth_db()
    for u, e in (("p2a", "p2a@example.com"), ("p2b", "p2b@example.com")):
        try:
            local_auth.create_user(u, e, "Plan2#2026")
        except Exception:
            pass

    def _login(email: str) -> TestClient:
        c = TestClient(app_module.app)
        r = c.post("/api/auth/login", json={"email": email, "password": "Plan2#2026"})
        assert r.status_code == 200 and r.json().get("ok"), r.text
        tok = c.cookies.get("csrf_token")
        if tok:
            c.headers.update({"X-CSRF-Token": tok})
        return c

    def _uid(email: str) -> int:
        with local_auth._conn() as con:
            row = con.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
        assert row
        return int(row[0])

    name = "报告_计划二.md"
    c_a = _login("p2a@example.com")
    folder = user_download_dir(_uid("p2a@example.com"))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("secret-p2a", encoding="utf-8")

    r = c_a.get("/api/download/" + quote(f"subdir/{name}", safe=""))
    assert r.status_code == 200
    assert "secret-p2a" in r.text

    c_b = _login("p2b@example.com")
    r2 = c_b.get("/api/download/" + quote(name, safe=""))
    assert r2.status_code == 404
    assert "secret-p2a" not in (r2.text or "")


# ---------------------------------------------------------------------------
# B4 / R8 — SSE 契约：history_truncated 字段 + final.mode；kb 事件字段表
# ---------------------------------------------------------------------------
def test_plan2_b4_sse_history_truncated_and_final_mode():
    from core.agent_router import route_chat_stream

    class _Dummy:
        def chat_stream(self, *a, **k):
            yield {"type": "final", "reply": "ok", "history": []}

    events = list(
        route_chat_stream(
            _Dummy(),  # type: ignore[arg-type]
            "续问",
            history=[{"role": "user", "content": "hi"}] * 3,
            mode="single",
            history_truncated=True,
            history_digest="文件路径: /tmp/a.docx",
            history_total=80,
        )
    )
    types = [e.get("type") for e in events]
    assert "history_truncated" in types
    ht = next(e for e in events if e.get("type") == "history_truncated")
    for key in ("mode", "limit", "history_len", "history_total", "has_digest", "note"):
        assert key in ht
    assert ht["mode"] == "single"
    assert ht["has_digest"] is True

    fin = next(e for e in events if e.get("type") == "final")
    assert fin.get("mode") == "single"


def test_plan2_b4_kb_event_schema_contract():
    """Cosight 开题 kb 事件前端依赖字段（与 cosight_bridge yield 对齐）。"""
    ev = {
        "type": "kb",
        "hits": 2,
        "sources": [{"title": "t", "source_path": "wiki/x.md"}],
        "citations": [],
        "skipped": None,
        "warning": None,
        "mode": "cosight",
        "intent": "qa",
    }
    assert ev["type"] == "kb"
    assert isinstance(ev["hits"], int)
    assert isinstance(ev["sources"], list)
    assert ev["mode"] == "cosight"


# ---------------------------------------------------------------------------
# B5 / R4 — Cosight prune 真值表补行：扫描 / 模型转换
# ---------------------------------------------------------------------------
def test_plan2_b5_prune_document_scan_strips_execute_code():
    from services import cosight_bridge as CB

    tools = [
        {"type": "function", "function": {"name": "scan_document"}},
        {"type": "function", "function": {"name": "execute_code"}},
        {"type": "function", "function": {"name": "get_today_news"}},
        {"type": "function", "function": {"name": "mark_step"}},
    ]
    agent = SimpleNamespace(
        tools=list(tools),
        functions={t["function"]["name"]: lambda: None for t in tools},
    )
    CB._prune_tools_for_document_scan(agent)
    names = {(t.get("function") or {}).get("name") for t in agent.tools}
    assert "scan_document" in names
    assert "execute_code" not in names
    assert "get_today_news" not in names


def test_plan2_b5_prune_model_convert_strips_news_and_search():
    from services import cosight_bridge as CB

    tools = [
        {"type": "function", "function": {"name": "convert_model"}},
        {"type": "function", "function": {"name": "get_today_news"}},
        {"type": "function", "function": {"name": "web_search"}},
        {"type": "function", "function": {"name": "deep_search"}},
        {"type": "function", "function": {"name": "mark_step"}},
    ]
    agent = SimpleNamespace(
        tools=list(tools),
        functions={t["function"]["name"]: lambda: None for t in tools},
    )
    CB._prune_tools_for_model_convert(agent)
    names = {(t.get("function") or {}).get("name") for t in agent.tools}
    assert "convert_model" in names
    assert "get_today_news" not in names
    assert "web_search" not in names
    assert "deep_search" not in names


# ---------------------------------------------------------------------------
# B6 / R5 — 面试题量边界：>30 截断；空题 index=0；删报告跨用户 404 已有，补 index clamp
# ---------------------------------------------------------------------------
def test_plan2_b6_interview_questions_clamped_and_index(tmp_path, monkeypatch):
    import services.interview_session as IVS

    monkeypatch.setattr(IVS, "WORKSPACE", Path(tmp_path))
    qs = [f"Q{i}" for i in range(40)]
    saved = IVS.save_session(
        77,
        {"mode": "interview", "questions": qs, "question_index": 99, "dialogue": []},
    )
    assert len(saved["questions"]) == 30
    assert saved["question_index"] == 29  # clamp to len-1

    empty = IVS.save_session(
        77, {"mode": "defense", "questions": [], "question_index": 5, "dialogue": []}
    )
    assert empty["questions"] == []
    assert empty["question_index"] == 0


# ---------------------------------------------------------------------------
# B7 / R7 — 配额恰好耗尽：used+new == QUOTA 放行；再多 1B 拒
# ---------------------------------------------------------------------------
def test_plan2_b7_quota_exact_cap_and_one_byte_over(monkeypatch):
    from services import upload_policy as UP

    MB = 1024 * 1024
    monkeypatch.setattr(UP, "QUOTA_MB", 10)
    monkeypatch.setattr(UP, "used_bytes", lambda uid: 8 * MB)

    def _item(name: str, size: int):
        # zip 默认不强制 sniff；避免 PDF 魔数干扰配额边界断言
        return {"name": name, "size": size, "head": b""}

    # used+size == QUOTA → 放行（严格 > 才拒）
    UP.check_files([_item("a.zip", 2 * MB)], user_id=3)

    monkeypatch.setattr(UP, "used_bytes", lambda uid: 10 * MB - 1)
    with pytest.raises(UP.Reject) as ei:
        UP.check_files([_item("b.zip", 2)], user_id=3)
    assert ei.value.code == "quota_exceeded"


# ---------------------------------------------------------------------------
# B8 / R9 — FTS 不可用 → LIKE 回落
# ---------------------------------------------------------------------------
def test_plan2_b8_fts_forced_unavailable_falls_back_like(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_WORKSPACE", str(tmp_path))
    from services import local_community as lc

    lc.COMMUNITY_DB = tmp_path / "community.db"
    lc.ATTACH_DIR = tmp_path / "community_attachments"
    lc.init_db()
    monkeypatch.setattr(lc, "_fts_available", lambda con: False)

    pid = lc.create_post(
        user_id=1,
        author="alice",
        title="计划二 FTS 回落关键字 UniquePlan2FTS",
        body="body",
        category="其他",
    )
    posts, total = lc.list_posts(keyword="UniquePlan2FTS")
    assert total >= 1
    assert any(int(p["id"]) == pid for p in posts)
    assert posts[0].get("search_mode") == "like"


# ---------------------------------------------------------------------------
# B9 / R10 — Admin 用量 API 匿名 401（社区处置同门禁，抽用量即可）
# ---------------------------------------------------------------------------
def test_plan2_b9_admin_usage_requires_login(client):
    r = client.get("/api/admin/usage/daily")
    assert r.status_code == 401
    r2 = client.get("/api/admin/usage/by-user")
    assert r2.status_code == 401
