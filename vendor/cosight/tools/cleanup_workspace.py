#!/usr/bin/env python
# coding=utf-8
"""
智城通 / Co-Sight 工作区与日志清理脚本。

用法（在 Co-Sight-master 目录下）::

    python tools/cleanup_workspace.py                  # 预览（不删除）
    python tools/cleanup_workspace.py --yes            # 执行默认清理
    python tools/cleanup_workspace.py --yes --all      # 工作区 + 日志 + 审计 + 回放
    python tools/cleanup_workspace.py --yes --keep-days 3 --keep-latest 5

默认策略：
- 保留最近 10 个 farmer_chat_* 目录，且保留 7 天内的工作区
- 删除 Step* / 检索结果* 等中间 md（在保留目录内可选）
- 轮转超过 10MB 的 co-sight.log / websocket.log
- 清理 30 天前的 opinion_audit、14 天前的 replay_history
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKSPACE = ROOT / "work_space"
LOG_DIRS = [
    ROOT / "logs",
    ROOT / "cosight_server" / "deep_research" / "logs",
]
MEMORY_DIR = ROOT / "data" / "memory"

INTERMEDIATE_MD_RE = re.compile(
    r"^(Step\d+|步骤\d+|检索结果|搜索结果|扫描结果|step\d+)",
    re.IGNORECASE,
)

FARMER_CHAT_PREFIX = "farmer_chat_"


def _fmt_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}" if unit != "B" else f"{n}B"
        n /= 1024
    return f"{n:.1f}TB"


def _dir_size(path: Path) -> int:
    total = 0
    try:
        for p in path.rglob("*"):
            if p.is_file():
                total += p.stat().st_size
    except OSError:
        pass
    return total


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def list_farmer_chats() -> list[Path]:
    if not WORKSPACE.is_dir():
        return []
    dirs = [
        p for p in WORKSPACE.iterdir()
        if p.is_dir() and p.name.startswith(FARMER_CHAT_PREFIX)
    ]
    dirs.sort(key=_mtime, reverse=True)
    return dirs


def select_old_farmer_chats(keep_days: int, keep_latest: int) -> list[Path]:
    chats = list_farmer_chats()
    cutoff = time.time() - keep_days * 86400
    protected = {p.resolve() for p in chats[:keep_latest]}
    out: list[Path] = []
    for p in chats[keep_latest:]:
        if p.resolve() in protected:
            continue
        # 优先用目录名日期 farmer_chat_YYYYMMDD_*（mtime 常被重转报告刷新）
        m = re.match(rf"{FARMER_CHAT_PREFIX}(\d{{8}})_", p.name)
        if m:
            try:
                day = datetime.strptime(m.group(1), "%Y%m%d")
                if day.date() < (datetime.now() - timedelta(days=keep_days)).date():
                    out.append(p)
                    continue
            except ValueError:
                pass
        if _mtime(p) < cutoff:
            out.append(p)
    return out


def clean_intermediate_md(chat_dir: Path) -> list[Path]:
    removed: list[Path] = []
    if not chat_dir.is_dir():
        return removed
    for f in chat_dir.iterdir():
        if not f.is_file() or f.suffix.lower() != ".md":
            continue
        stem = f.stem
        if INTERMEDIATE_MD_RE.match(stem) or (
            "扫描结果" in stem and "简报" not in stem
        ):
            removed.append(f)
    return removed


def clean_by_age(directory: Path, pattern: str, keep_days: int) -> list[Path]:
    if not directory.is_dir():
        return []
    cutoff = time.time() - keep_days * 86400
    out: list[Path] = []
    for p in directory.glob(pattern):
        if p.is_file() and _mtime(p) < cutoff:
            out.append(p)
        elif p.is_dir() and _mtime(p) < cutoff:
            out.append(p)
    return out


def rotate_large_logs(max_mb: float) -> list[tuple[Path, str]]:
    actions: list[tuple[Path, str]] = []
    limit = int(max_mb * 1024 * 1024)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    for log_dir in LOG_DIRS:
        if not log_dir.is_dir():
            continue
        for name in ("co-sight.log", "websocket.log"):
            log_path = log_dir / name
            if not log_path.is_file():
                continue
            try:
                size = log_path.stat().st_size
            except OSError:
                continue
            if size <= limit:
                continue
            bak = log_dir / "bak" / f"{name}.{stamp}.bak"
            actions.append((log_path, f"rotate -> {bak.name} ({_fmt_size(size)})"))
    return actions


def do_rotate_log(log_path: Path) -> None:
    log_dir = log_path.parent
    bak_dir = log_dir / "bak"
    bak_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    dest = bak_dir / f"{log_path.name}.{stamp}.bak"
    shutil.move(str(log_path), str(dest))
    log_path.touch()


def clean_pycache() -> list[Path]:
    out: list[Path] = []
    for p in ROOT.rglob("__pycache__"):
        if p.is_dir():
            out.append(p)
    return out


def run_cleanup(args: argparse.Namespace) -> int:
    dry = not args.yes
    actions: list[str] = []
    to_delete_dirs: list[Path] = []
    to_delete_files: list[Path] = []
    log_rotations: list[Path] = []

    # 1. farmer_chat 旧目录
    old_chats = select_old_farmer_chats(args.keep_days, args.keep_latest)
    for d in old_chats:
        to_delete_dirs.append(d)
        actions.append(f"[dir]  {d.relative_to(ROOT)}  ({_fmt_size(_dir_size(d))})")

    # 2. 保留目录内的中间 md
    if args.strip_intermediate:
        for d in list_farmer_chats()[: args.keep_latest]:
            for f in clean_intermediate_md(d):
                to_delete_files.append(f)
                actions.append(f"[file] {f.relative_to(ROOT)}")

    # 3. opinion_audit
    if args.clean_audit:
        audit_dir = WORKSPACE / "opinion_audit"
        for f in clean_by_age(audit_dir, "audit_*.jsonl", args.audit_days):
            to_delete_files.append(f)
            actions.append(f"[audit] {f.relative_to(ROOT)}")

    # 4. replay_history
    if args.clean_replay:
        replay_dir = WORKSPACE / "replay_history"
        for d in clean_by_age(replay_dir, "*", args.replay_days):
            to_delete_dirs.append(d)
            actions.append(f"[replay] {d.relative_to(ROOT)}")

    # 5. plans
    if args.clean_plans:
        plans_dir = WORKSPACE / "plans"
        for p in clean_by_age(plans_dir, "*", args.plans_days):
            if p.is_dir():
                to_delete_dirs.append(p)
            else:
                to_delete_files.append(p)
            actions.append(f"[plan] {p.relative_to(ROOT)}")

    # 6. memory conv（可选）
    if args.clean_memory:
        for f in clean_by_age(MEMORY_DIR, "conv_*.json", args.memory_days):
            if f.name == "conv_default.json":
                continue
            to_delete_files.append(f)
            actions.append(f"[memory] {f.relative_to(ROOT)}")

    # 7. 日志轮转
    if args.clean_logs:
        for log_path, desc in rotate_large_logs(args.log_max_mb):
            log_rotations.append(log_path)
            actions.append(f"[log] {log_path.relative_to(ROOT)}  {desc}")

    # 8. __pycache__
    if args.clean_pycache:
        for d in clean_pycache():
            to_delete_dirs.append(d)
            actions.append(f"[pycache] {d.relative_to(ROOT)}")

    print("=" * 60)
    print("智城通 Co-Sight 清理脚本")
    print(f"根目录: {ROOT}")
    print(f"模式: {'预览 (加 --yes 执行)' if dry else '执行删除'}")
    print(f"farmer_chat: 保留最近 {args.keep_latest} 个 + {args.keep_days} 天内")
    print("=" * 60)

    if not actions:
        print("无需清理。")
        return 0

    total_dir_bytes = sum(_dir_size(d) for d in to_delete_dirs)
    total_file_bytes = sum(
        f.stat().st_size for f in to_delete_files if f.is_file()
    )
    print(f"待处理 {len(actions)} 项，约释放 {_fmt_size(total_dir_bytes + total_file_bytes)}\n")
    for line in actions:
        print(line)

    if dry:
        print("\n预览完成。执行: python tools/cleanup_workspace.py --yes")
        return 0

    for f in to_delete_files:
        try:
            f.unlink(missing_ok=True)
        except OSError as exc:
            print(f"删除失败 {f}: {exc}", file=sys.stderr)

    for d in to_delete_dirs:
        try:
            shutil.rmtree(d, ignore_errors=True)
        except OSError as exc:
            print(f"删除失败 {d}: {exc}", file=sys.stderr)

    for log_path in log_rotations:
        try:
            do_rotate_log(log_path)
        except OSError as exc:
            print(f"日志轮转失败 {log_path}: {exc}", file=sys.stderr)

    print("\n清理完成。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="智城通 Co-Sight 工作区与日志清理")
    p.add_argument("--yes", "-y", action="store_true", help="确认执行删除（默认仅预览）")
    p.add_argument("--all", action="store_true", help="启用审计/回放/计划/日志/中间文件清理")

    p.add_argument("--keep-days", type=int, default=7, help="保留 N 天内的 farmer_chat（默认 7）")
    p.add_argument("--keep-latest", type=int, default=10, help="始终保留最近 N 个 farmer_chat（默认 10）")
    p.add_argument("--strip-intermediate", action="store_true", help="删除保留目录内 Step*/检索结果* 中间 md")

    p.add_argument("--clean-audit", action="store_true", help="清理 opinion_audit 旧文件")
    p.add_argument("--audit-days", type=int, default=30, help="审计日志保留天数（默认 30）")

    p.add_argument("--clean-replay", action="store_true", help="清理 replay_history 旧目录")
    p.add_argument("--replay-days", type=int, default=14, help="回放保留天数（默认 14）")

    p.add_argument("--clean-plans", action="store_true", help="清理 work_space/plans 旧文件")
    p.add_argument("--plans-days", type=int, default=14, help="plans 保留天数（默认 14）")

    p.add_argument("--clean-memory", action="store_true", help="清理 data/memory 旧会话 json")
    p.add_argument("--memory-days", type=int, default=30, help="会话记忆保留天数（默认 30）")

    p.add_argument("--clean-logs", action="store_true", help="轮转超大日志到 logs/bak/")
    p.add_argument("--log-max-mb", type=float, default=10.0, help="日志超过此大小则轮转（默认 10MB）")

    p.add_argument("--clean-pycache", action="store_true", help="删除 __pycache__ 目录")
    return p


def main() -> int:
    os.chdir(ROOT)
    args = build_parser().parse_args()

    if args.all:
        args.strip_intermediate = True
        args.clean_audit = True
        args.clean_replay = True
        args.clean_plans = True
        args.clean_logs = True

    return run_cleanup(args)


if __name__ == "__main__":
    sys.exit(main())
