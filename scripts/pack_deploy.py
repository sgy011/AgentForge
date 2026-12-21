# -*- coding: utf-8 -*-
"""打包「可上服务器的代码包」——刻意排除密钥与用户数据。

刻意排除密钥与用户数据（勿把 .env / workspace 打进包）：

  排除  .env                 → 真实 API Key / 会话密钥，绝不进包
  排除  workspace/           → 用户上传、项目、社区附件等数据（本机数据不迁移）
  排除  logs/ test-results/  → 运行产物与内部报告
  排除  __pycache__ *.pyc    → 编译缓存
  排除  .git .venv node_modules .workbuddy
  排除  *.zip *.tar.gz       → 历史打包产物

用法：
    python scripts/pack_deploy.py                # 产出 dist/agent_deploy_<时间戳>.tar.gz
    python scripts/pack_deploy.py --verify-only  # 只做安全自查（校验包内不含敏感文件）
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"

EXCLUDE_DIRS = {
    "workspace", "logs", "test-results", "backups", "__pycache__", ".git", ".venv", "venv",
    "node_modules", ".pytest_cache", ".workbuddy", ".idea", ".vscode", "dist",
    "htmlcov", ".mypy_cache", ".ruff_cache",
}
EXCLUDE_SUFFIXES = {".pyc", ".pyo", ".log", ".zip", ".tar", ".gz", ".7z", ".rar"}
EXCLUDE_FILES = {".env", ".env.local", ".env.production", ".DS_Store", "Thumbs.db"}
# 名字像备份/密钥的文件一律排除
EXCLUDE_GLOBS = ["*.pem", "*.key", "*_rsa", "*_dsa", "*_ed25519", "*.pfx", "*.p12",
                 ".env.*", "*.bak", "*.sqlite3"]

# 这些虽然匹配 *.bak 之类的通配，但确实是代码需要的，显式放行
ALLOW_GLOBS = ["*.env.example"]


def _excluded(rel: Path) -> bool:
    parts = set(rel.parts)
    if parts & EXCLUDE_DIRS:
        return True
    name = rel.name
    if name in EXCLUDE_FILES:
        return True
    for g in ALLOW_GLOBS:
        if fnmatch.fnmatch(name, g):
            return False
    for g in EXCLUDE_GLOBS:
        if fnmatch.fnmatch(name, g):
            # .env.example 要保留
            if name.endswith(".example"):
                return False
            return True
    if rel.suffix.lower() in EXCLUDE_SUFFIXES:
        return True
    return False


def collect() -> list[Path]:
    out = []
    for p in ROOT.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(ROOT)
        if _excluded(rel):
            continue
        out.append(p)
    return sorted(out)


def build() -> Path:
    DIST.mkdir(exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    tar_path = DIST / f"agent_deploy_{stamp}.tar.gz"
    files = collect()
    with tarfile.open(tar_path, "w:gz", compresslevel=6) as tf:
        for f in files:
            rel = f.relative_to(ROOT)
            tf.add(f, arcname=str(Path("agent") / rel).replace("\\", "/"))
    mb = tar_path.stat().st_size / 1024 / 1024
    print(f"文件数 : {len(files)}")
    print(f"压缩包 : {tar_path}  ({mb:.2f} MB)")
    # 校验和，便于上传后比对
    h = hashlib.sha256()
    with open(tar_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    print(f"sha256 : {h.hexdigest()}")
    (DIST / f"{tar_path.name}.sha256").write_text(h.hexdigest() + "\n", encoding="utf-8")
    return tar_path


def verify(tar_path: Path) -> bool:
    """自查：包内不得含密钥/数据文件。"""
    print(f"\n=== 安全自查：{tar_path.name} ===")
    bad = []
    data_dirs = []
    total = 0
    with tarfile.open(tar_path, "r:gz") as tf:
        for m in tf.getmembers():
            total += 1
            name = m.name
            base = name.rsplit("/", 1)[-1]
            # 真正的密钥文件：.env / .env.local …（.env.example 是模板，允许入包）
            if base == ".env" or (base.startswith(".env.") and not base.endswith(".example")):
                bad.append(name)
            if base.endswith((".pem", ".key", ".p12", ".pfx")):
                bad.append(name)
            if any(f"agent/{d}/" in name + "/" for d in ("workspace", "logs", "test-results")):
                data_dirs.append(name)
            if name.endswith(".pyc"):
                bad.append(name)
    print(f"条目总数            : {total}")
    print(f"含 .env / 密钥      : {len(bad)}  -> {'✅ 无' if not bad else '❌ ' + str(bad[:5])}")
    print(f"含 workspace/logs   : {len(data_dirs)}  -> {'✅ 无' if not data_dirs else '❌ ' + str(data_dirs[:5])}")
    print(f"（.env.example 模板保留，不含真实密钥）")
    ok = not bad and not data_dirs
    print(f"结论                : {'✅ 可以上传' if ok else '❌ 包不合格，禁止上传'}")
    return ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--verify-only", action="store_true")
    a = ap.parse_args()
    if a.verify_only:
        cands = sorted(DIST.glob("agent_deploy_*.tar.gz"))
        if not cands:
            print("dist/ 下没有找到打包产物")
            raise SystemExit(2)
        raise SystemExit(0 if verify(cands[-1]) else 1)
    tp = build()
    raise SystemExit(0 if verify(tp) else 1)
