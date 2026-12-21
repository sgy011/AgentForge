# -*- coding: utf-8 -*-
"""无 sibling 目录时的冒烟：模拟服务器只部署 agent/ 的导入与鉴权。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

# 确保即使 cwd 在别处也能找到包
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def main() -> int:
    print("ROOT", ROOT)
    # 故意不把 parent 加入 path
    parent = str(ROOT.parent)
    sys.path = [p for p in sys.path if Path(p).resolve() != Path(parent).resolve()]

    import config
    from config import TRANSVSVERTER_ROOT

    assert Path(TRANSVSVERTER_ROOT).resolve() == ROOT.resolve(), TRANSVSVERTER_ROOT
    print("config ok, TRANSVSVERTER_ROOT=self")

    import app  # noqa: F401
    from core.registry import registry
    from services import auth_bridge

    auth_bridge.bootstrap_auth_db()
    specs = registry.list_specs()
    print("tools", len(specs), [s.name for s in specs[:8]], "...")

    ok, uid, err = auth_bridge.verify_login("demo@qq.com", "Demo1234")
    assert ok and uid, f"demo login fail: {err}"
    print("login demo", ok, uid)

    ok2, uid2, err2 = auth_bridge.verify_login("2139424961@qq.com", "123456SS")
    assert ok2 and uid2, f"qq login fail: {err2}"
    print("login qq", ok2, uid2)

    import time as _time

    from services import register_code

    mail = f"smoke_{int(_time.time())}@qq.com"
    # 单元：直接写入校验表，不依赖外发邮件（落盘 SQLite，模拟多 worker）
    code = register_code.generate_code()
    register_code._store_code(mail, code)
    register_code._CODES.clear()
    vok, verr = register_code.verify_code(mail, code)
    assert vok, f"verify-code fail: {verr}"
    rok, ruid, rerr = auth_bridge.register_user("smoke_user", mail, "Smoke1234")
    assert rok and ruid, f"register fail: {rerr}"
    print("register ok", ruid, mail)

    # vendor 关键模块
    import vendor.dataset_tools  # noqa: F401
    import vendor.model_converter  # noqa: F401

    print("vendor ok")
    print("SMOKE_PASS" if ok and ok2 and rok and len(specs) >= 10 else "SMOKE_WARN")
    return 0 if ok and ok2 and rok and len(specs) >= 10 else 1


if __name__ == "__main__":
    raise SystemExit(main())
