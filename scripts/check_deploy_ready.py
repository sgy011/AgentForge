# -*- coding: utf-8 -*-
"""部署前自检：仅 agent/ 即可独立运行，不依赖 sibling transvsverter / nw_znt。"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

REQUIRED = [
    "app.py",
    "asgi.py",
    "wsgi.py",
    "config.py",
    "vendor/__init__.py",
    "static/index.html",
    "static/login.html",
    "core/agent.py",
    "tools/__init__.py",
    "services/local_auth.py",
]

DATA_HINTS = [
    ("workspace/auth.db", "账号库"),
    ("workspace/uploads", "上传目录"),
    ("workspace/downloads", "下载目录"),
    ("workspace/profile/radar_history.json", "能力雷达历史"),
    ("workspace/kb_chroma", "知识库向量目录"),
    ("workspace/zsk", "知识库文档源"),
    (".env", "环境变量（含大模型 Key）"),
]


def main() -> int:
    print("=== Agent 独立部署自检 ===")
    print("ROOT:", ROOT)
    ok = True
    for rel in REQUIRED:
        p = ROOT / rel
        status = "OK" if p.exists() else "MISSING"
        if status != "OK":
            ok = False
        print(f"[{status}] {rel}")

    print("\n=== 现有数据（部署时可一并拷贝 workspace）===")
    for rel, label in DATA_HINTS:
        p = ROOT / rel
        if p.is_file():
            print(f"[DATA] {label}: {rel} ({p.stat().st_size} bytes)")
        elif p.is_dir():
            n = sum(1 for _ in p.rglob("*") if _.is_file())
            print(f"[DATA] {label}: {rel}/ 文件约 {n} 个")
        else:
            print(f"[----] {label}: {rel} （尚无，可空目录启动）")

    print("\n=== 运行时导入（禁止依赖 sibling）===")
    try:
        import config  # noqa: F401
        from config import TRANSVSVERTER_ROOT, AUTH_DB_PATH, KB_DOCS_DIR, KB_CHROMA_DIR

        if Path(TRANSVSVERTER_ROOT).resolve() != ROOT.resolve():
            ok = False
            print(f"[FAIL] TRANSVSVERTER_ROOT 应等于 agent 根目录，当前={TRANSVSVERTER_ROOT}")
        else:
            print("[OK] TRANSVSVERTER_ROOT -> agent 自身")

        print(f"[OK] AUTH_DB_PATH={AUTH_DB_PATH}")
        print(f"[OK] KB_DOCS_DIR={KB_DOCS_DIR}")
        print(f"[OK] KB_CHROMA_DIR={KB_CHROMA_DIR}")

        import app  # noqa: F401
        from core.registry import registry
        from services import auth_bridge

        auth_bridge.bootstrap_auth_db()
        n = len(registry.list_specs())
        print(f"[OK] app 可导入，工具数={n}")

        # 抽查 vendor
        from vendor import dataset_tools  # noqa: F401
        from vendor import docx_template_fill  # noqa: F401

        print("[OK] vendor.dataset_tools / vendor.docx_template_fill")
    except Exception as e:
        ok = False
        print(f"[FAIL] 导入失败: {e}")

    print("\n=== 独立性说明 ===")
    print("本仓库为独立 FastAPI 服务，不依赖同级原站或女娲插件目录。")
    print(
        "结论: 服务器只需部署完整 agent/ + .env +（可选）workspace"
        if ok
        else "结论: 有缺失项，请先补齐"
    )
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
