# -*- coding: utf-8 -*-
"""把本地知识库（workspace/zsk/wiki）同步上传到服务器。

用途：为线上 /ai-wiki 的「项目跟踪」（GitHub AI 开源项目，02_frameworks）
和「动态前沿」（论文/研究博客，03_papers + 01_models + 04_industry）补数据，
并可定期执行保持线上与本地一致。

同步策略（安全第一）：
- 只覆盖脚本管理的 4 个内容目录 + 00_index.md，不碰服务器上的
  05_open_csai / logs / curriculum / 07_repo_wikis（在线按需生成）。
- 上传前在服务器做一次时间戳备份，可回滚。
- 幂等：重复执行只更新有变化的文件（tar 覆盖解压）。

用法：
  python scripts/sync_kb_to_server.py                # 同步 01/02/03/04 + index
  python scripts/sync_kb_to_server.py --all          # 连 05_open_csai 一起同步
  python scripts/sync_kb_to_server.py --dry-run      # 只打包不上传

凭据（按顺序尝试）：
  1. SSH 密钥 ~/.ssh/id_ed25519（推荐，已安装到服务器 authorized_keys）
  2. 环境变量 DEPLOY_SSH_PASS
"""
from __future__ import annotations

import argparse
import io
import os
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WIKI_LOCAL = ROOT / "workspace" / "zsk" / "wiki"
REMOTE_APP = os.environ.get("APP_DIR_REMOTE", "/boot/SGY/ToolStack")
REMOTE_WIKI = f"{REMOTE_APP}/workspace/zsk/wiki"
HOST = os.environ.get("DEPLOY_SSH_HOST", "47.250.90.197")

DEFAULT_SECTIONS = ["00_index.md", "01_models", "02_frameworks", "03_papers", "04_industry"]


def _connect():
    import paramiko

    cli = paramiko.SSHClient()
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    key = os.path.expanduser("~/.ssh/id_ed25519")
    if Path(key).exists():
        cli.connect(HOST, 22, "root", key_filename=key, timeout=20,
                    look_for_keys=False, allow_agent=False)
        return cli
    pw = os.environ.get("DEPLOY_SSH_PASS", "")
    if not pw:
        print("无 SSH 密钥且未设置 DEPLOY_SSH_PASS", file=sys.stderr)
        sys.exit(2)
    cli.connect(HOST, 22, "root", password=pw, timeout=20, look_for_keys=False, allow_agent=False)
    return cli


def _run(cli, cmd: str, timeout: int = 120) -> tuple[int, str]:
    _, out, err = cli.exec_command(cmd, timeout=timeout)
    rc = out.channel.recv_exit_status()
    text = (out.read().decode("utf-8", "replace") + err.read().decode("utf-8", "replace")).strip()
    return rc, text


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--all", action="store_true", help="连 05_open_csai 一起同步")
    ap.add_argument("--dry-run", action="store_true", help="只打包统计，不上传")
    args = ap.parse_args()

    sections = list(DEFAULT_SECTIONS)
    if args.all:
        sections.append("05_open_csai")

    if not WIKI_LOCAL.is_dir():
        print(f"本地知识库不存在：{WIKI_LOCAL}", file=sys.stderr)
        return 2

    # —— 打包（只收存在的条目）——
    buf = io.BytesIO()
    packed = []
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for sec in sections:
            src = WIKI_LOCAL / sec
            if not src.exists():
                print(f"⚠️ 跳过（本地不存在）：{sec}")
                continue
            tf.add(str(src), arcname=sec)
            n = sum(1 for p in src.rglob("*.md")) if src.is_dir() else 1
            packed.append((sec, n))
    if not packed:
        print("没有可同步的内容", file=sys.stderr)
        return 2
    data = buf.getvalue()
    print(f"打包完成：{', '.join(f'{s}({n} md)' for s, n in packed)} → {len(data)/1e6:.1f} MB")

    if args.dry_run:
        print("dry-run：已停在打包")
        return 0

    cli = _connect()
    try:
        # 服务器侧：时间戳备份现有条目 → 解压覆盖 → 汇报数量
        stamp = __import__("time").strftime("%Y%m%d_%H%M%S")
        sec_names = " ".join(s for s, _ in packed)
        script = (
            f"set -e; mkdir -p {REMOTE_WIKI} {REMOTE_APP}/backups/kb_sync;"
            f"for s in {sec_names}; do"
            f"  if [ -e {REMOTE_WIKI}/$s ]; then cp -a {REMOTE_WIKI}/$s {REMOTE_APP}/backups/kb_sync/$s.{stamp}; fi; done;"
            f"tar -xzf /tmp/kb_sync.tgz -C {REMOTE_WIKI};"
            f"rm -f /tmp/kb_sync.tgz;"
            f"echo REMOTE_STATE;"
            f"for s in {sec_names}; do n=$(find {REMOTE_WIKI}/$s -name '*.md' 2>/dev/null | wc -l); echo \"$s: $n\"; done"
        )
        sftp = cli.open_sftp()
        sftp.putfo(io.BytesIO(data), "/tmp/kb_sync.tgz", len(data))
        sftp.close()
        rc, text = _run(cli, script, timeout=600)
        if rc != 0:
            print(f"远端同步失败：\n{text}", file=sys.stderr)
            return 1
        print("✅ 同步完成，服务器现状：")
        state = text.split("REMOTE_STATE", 1)[1].strip() if "REMOTE_STATE" in text else text
        print(state)
        return 0
    finally:
        cli.close()


if __name__ == "__main__":
    sys.exit(main())
