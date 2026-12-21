# -*- coding: utf-8 -*-
"""双模式冒烟：登录 → meta → single 流式；cosight 验证可用性与首批事件。"""
from __future__ import annotations

import json
import sys

from fastapi.testclient import TestClient

import app as appmod


def main() -> int:
    c = TestClient(appmod.app)
    r = c.post("/api/auth/login", json={"email": "demo@qq.com", "password": "Demo1234"})
    if r.status_code != 200 or not r.json().get("ok"):
        print("FAIL login", r.status_code, r.text[:200])
        return 1

    r = c.get("/api/meta")
    if r.status_code != 200:
        print("FAIL meta", r.status_code, r.text[:200])
        return 1
    j = r.json()
    print("agent_modes:", j.get("agent_modes"))
    print("default_mode:", j.get("default_mode"))
    print("cosight_available:", j.get("cosight_available"))
    print("cosight_reason:", j.get("cosight_reason"))
    if "cosight" not in (j.get("agent_modes") or []):
        print("FAIL missing cosight in agent_modes")
        return 1

    # single：走 HTTP SSE，收到 final 即可
    types = []
    with c.stream(
        "POST",
        "/api/chat/stream",
        json={"message": "只回复一个字：好", "mode": "single"},
    ) as resp:
        if resp.status_code != 200:
            print("FAIL stream", resp.status_code)
            return 1
        for line in resp.iter_lines():
            if not line.startswith("data: "):
                continue
            try:
                ev = json.loads(line[6:])
            except Exception:
                continue
            types.append(ev.get("type"))
            if ev.get("type") in ("final", "error", "done"):
                break
    print("single_events:", types)
    if "final" not in types:
        print("FAIL single mode no final")
        return 1

    # cosight：直接迭代 router，只取首批事件（避免 TestClient 线程卡死 / 全量执行过久）
    from core.agent_router import route_chat_stream

    types2 = []
    for ev in route_chat_stream(
        appmod._agent(),
        "用一句话说明你是谁",
        mode="cosight",
        user_id=1,
    ):
        t = ev.get("type")
        types2.append(t)
        if t in ("error", "session", "plan", "meta"):
            print("cosight_ev:", t, (ev.get("error") or ev.get("agent") or ev.get("mode") or "")[:100])
        # 可用：拿到 session/meta 即通过；不可用：拿到 error 即通过
        if j.get("cosight_available"):
            if t in ("session", "meta", "plan", "final") and len(types2) >= 1:
                if t == "session" or (t == "meta" and ev.get("mode") == "cosight"):
                    break
                if t in ("plan", "final"):
                    break
        else:
            if t == "error":
                break
        if len(types2) >= 8:
            break

    print("cosight_events:", types2)
    if j.get("cosight_available"):
        if not any(t in types2 for t in ("session", "plan", "final", "meta", "heartbeat", "error")):
            print("FAIL cosight available but no useful events")
            return 1
    else:
        if "error" not in types2:
            print("FAIL cosight unavailable but no error event")
            return 1

    from config import AGENT_NAME

    print("config_ok:", bool(AGENT_NAME))
    print("OK dual-mode smoke")
    return 0


if __name__ == "__main__":
    sys.exit(main())
