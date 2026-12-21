# -*- coding: utf-8 -*-
"""一键跑修改三隔离/鉴权用例。

用法::

    python scripts/check_session_isolation.py
    python scripts/check_session_isolation.py --json logs/session_isolation.json

退出码 0 = 全部通过。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

TARGETS = [
    "tests/test_session_isolation_http.py",
    "tests/test_download_authz.py::test_download_cross_user_isolated",
    "tests/test_download_authz.py::test_download_requires_login",
    "tests/test_admin_api_http.py::test_admin_overview_requires_login",
    "tests/test_admin_gate.py::test_dual_session_slots_do_not_clobber",
]


def main() -> int:
    ap = argparse.ArgumentParser(description="Session isolation gate (mod 3)")
    ap.add_argument("--json", dest="json_out", default="", help="写出 pytest 简要 JSON")
    args = ap.parse_args()

    cmd = [
        sys.executable,
        "-m",
        "pytest",
        *TARGETS,
        "-q",
        "--tb=line",
    ]
    print("running:", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=str(ROOT))
    summary = {
        "ok": proc.returncode == 0,
        "exit_code": proc.returncode,
        "targets": TARGETS,
        "case_ids": [
            "iso_admin_scope_overview_200",
            "iso_user_overview_403",
            "iso_admin_only_business_write_401",
            "iso_logout_scope_admin_keeps_user",
            "iso_logout_scope_user_keeps_admin",
            "iso_dm_cross_thread_denied",
            "iso_download_cross_user",
            "iso_download_requires_login",
            "iso_admin_overview_requires_login",
            "iso_dual_slots_unit",
        ],
    }
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
        print("wrote", out)
    print("session_isolation", "PASS" if summary["ok"] else "FAIL")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
