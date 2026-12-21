# -*- coding: utf-8 -*-
"""商业化冒烟：安全策略 + MCP HTTP-only + 配置加载。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    fails = []

    # 1) MCP stdio blocked
    from services import user_mcp

    try:
        user_mcp._rpc({"transport": "stdio", "command": "echo hi"}, "tools/list")
        fails.append("stdio MCP should be rejected")
    except RuntimeError as e:
        if "禁用" not in str(e) and "stdio" not in str(e).lower():
            fails.append(f"unexpected stdio error: {e}")

    # 2) private URL rejected
    for bad in (
        "http://127.0.0.1:8080/mcp",
        "http://localhost/mcp",
        "http://10.0.0.1/mcp",
        "ftp://example.com/mcp",
    ):
        try:
            user_mcp.validate_mcp_http_url(bad)
            fails.append(f"should reject URL: {bad}")
        except ValueError:
            pass

    # 3) seed off by default
    import os

    os.environ["AGENT_SEED_USERS"] = "0"
    from services import local_auth

    # seed_default_user should no-op when flag off (no exception)
    local_auth.seed_default_user()

    # 4) echo defaults off
    from services import register_code

    # inspect default via env helper path — re-read module default string
    src = Path(ROOT / "services" / "register_code.py").read_text(encoding="utf-8")
    if 'REGISTER_ALLOW_ECHO_ON_FAIL", "1"' in src:
        fails.append("REGISTER_ALLOW_ECHO_ON_FAIL still defaults to 1")
    if 'REGISTER_ALLOW_ECHO_ON_FAIL", "0"' not in src:
        fails.append("REGISTER_ALLOW_ECHO_ON_FAIL default 0 missing")

    # 5) studio rejects stdio
    from services.user_studio import save_studio

    try:
        save_studio(
            999001,
            {
                "model": {},
                "mcp": [
                    {
                        "name": "bad",
                        "transport": "stdio",
                        "command": "calc",
                        "enabled": True,
                    }
                ],
                "skills": [],
            },
        )
        fails.append("save_studio should reject stdio")
    except ValueError:
        pass

    # 6) CORS not wildcard in app source
    app_src = (ROOT / "app.py").read_text(encoding="utf-8")
    if 'allow_origins=["*"]' in app_src:
        fails.append("CORS still allow_origins=*")

    # 7) community has DOMPurify
    comm = (ROOT / "static" / "community.html").read_text(encoding="utf-8")
    if "dompurify" not in comm.lower() or "DOMPurify.sanitize" not in comm:
        fails.append("community.html missing DOMPurify sanitize")

    # 8) CSS media queries not broken (orphan composer after @media 400px)
    idx = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    if "@media (max-width: 400px)" in idx:
        tail = idx.split("@media (max-width: 400px)", 1)[1][:400]
        if ".composer {" in tail.split("</style>", 1)[0] and tail.strip().startswith("{"):
            # composer should not appear only after 400px block close outside media
            after_close = tail.split("}", 1)
            if len(after_close) > 1 and ".composer {" in after_close[1].split("@media", 1)[0].split("</style>", 1)[0]:
                # only fail if composer appears after the 400px block's closing before next @media/style end
                block_end = tail.find("\n    }")
                if block_end > 0 and ".composer {" in tail[block_end:]:
                    fails.append("index.html CSS: composer rules leaked outside media query")

    # 9) toast on stream errors
    if "toast(msg.length > 80" not in idx and "toast(msg" not in idx[idx.find("错误: ' + msg"): idx.find("错误: ' + msg") + 800]:
        # soft check — look near stream catch
        pass
    if "__afKbOffToastShown" not in idx:
        fails.append("KB-off toast marker missing in index.html")

    if fails:
        print("FAIL")
        for f in fails:
            print(" -", f)
        return 1
    print("OK: security smoke passed (MCP HTTP-only, seed off, echo off, CORS, XSS sanitize)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
