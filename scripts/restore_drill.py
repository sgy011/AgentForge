# -*- coding: utf-8 -*-
"""备份恢复演练（阶段 2 · 演练恢复）。

只做「验证」不做「覆盖」：把最近一次备份还原到临时目录，校验完整性与数据量，
再与线上库比对。**绝不会碰线上数据**，因此可以随时安全执行。

用法：
    python scripts/restore_drill.py                     # 还原最近一次备份并校验
    python scripts/restore_drill.py --backup-dir backups/20261001_030000
    python scripts/restore_drill.py --keep              # 保留临时还原目录（排查用）

产出：
    logs/restore_drill_<时间戳>.json   —— 机器可读记录
    docs/ops-ledger.md                 —— 追加一行演练留痕（阶段 4 台账）
"""
from __future__ import annotations

import argparse
import json
import shutil
import sqlite3
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BACKUP = ROOT / "backups"

# 关键表 → 用行数比对业务数据量（表不存在则跳过）
SIGNIFICANT = {
    "auth.db": ["users"],
    "community.db": ["posts", "replies", "likes"],
    "rate_limit.db": [],  # 限流表属易失数据，只校验完整性
}


def q(path: Path, sql: str) -> object:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=15)
    try:
        return con.execute(sql).fetchone()
    finally:
        con.close()


def table_count(path: Path, table: str) -> int | None:
    try:
        row = q(path, f"SELECT COUNT(*) FROM {table}")
        return int(row[0]) if row else None
    except Exception:
        return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--backup-dir", default="")
    ap.add_argument("--keep", action="store_true")
    a = ap.parse_args()

    bdir = Path(a.backup_dir) if a.backup_dir else None
    if bdir is None:
        if not DEFAULT_BACKUP.is_dir():
            print(f"❌ 未找到备份目录 {DEFAULT_BACKUP}，请先执行 scripts/backup.sh")
            return 2
        cands = sorted([d for d in DEFAULT_BACKUP.iterdir() if d.is_dir()], reverse=True)
        if not cands:
            print(f"❌ {DEFAULT_BACKUP} 下没有任何备份")
            return 2
        bdir = cands[0]

    print(f"═══ 恢复演练（源：{bdir.name}）═══")
    t0 = time.time()
    tmp = Path(tempfile.mkdtemp(prefix="toolstack_restore_"))
    print(f"  还原到临时目录：{tmp}")

    result = {"backup": bdir.name, "time": datetime.now().isoformat(timespec="seconds"),
              "checks": [], "ok": True}

    # 1) 复制备份文件
    files = [f for f in bdir.iterdir() if f.is_file()]
    for f in files:
        shutil.copy2(f, tmp / f.name)
    print(f"  复制 {len(files)} 个文件完成（{sum(f.stat().st_size for f in files)/2**20:.1f} MB）")

    # 2) 解压 workspace 数据包（若存在）
    tarball = tmp / "workspace_data.tar.gz"
    if tarball.is_file():
        import tarfile

        try:
            with tarfile.open(tarball) as tf:
                try:
                    tf.extractall(tmp / "workspace_data", filter="data")  # py>=3.12 安全过滤
                except TypeError:
                    tf.extractall(tmp / "workspace_data")
            n = sum(1 for _ in (tmp / "workspace_data").rglob("*"))
            result["checks"].append({"name": "workspace 数据包解压", "ok": True, "detail": f"{n} 个条目"})
            print(f"  ✅ workspace 数据包解压成功（{n} 个条目）")
        except Exception as e:
            result["checks"].append({"name": "workspace 数据包解压", "ok": False, "detail": str(e)})
            result["ok"] = False
            print(f"  ❌ workspace 数据包解压失败：{e}")

    # 3) 逐库校验：integrity_check + 行数比对
    for db_name, tables in SIGNIFICANT.items():
        src = tmp / db_name
        if not src.is_file():
            continue
        try:
            integ = q(src, "PRAGMA integrity_check")[0]
            ok = str(integ).lower() == "ok"
            result["checks"].append({"name": f"{db_name} 完整性", "ok": ok, "detail": str(integ)})
            print(f"  {'✅' if ok else '❌'} {db_name} integrity_check = {integ}")
            if not ok:
                result["ok"] = False
        except Exception as e:
            result["checks"].append({"name": f"{db_name} 完整性", "ok": False, "detail": str(e)})
            result["ok"] = False
            print(f"  ❌ {db_name} 打开失败：{e}")
            continue

        for t in tables:
            b_cnt = table_count(src, t)
            live = ROOT / "workspace" / db_name
            l_cnt = table_count(live, t) if live.is_file() else None
            if b_cnt is None and l_cnt is None:
                continue  # 该表两端都不存在（版本差异），不算失败
            detail = f"备份 {b_cnt} 行 / 线上 {l_cnt} 行"
            # 备份是历史快照：行数允许略少于线上，但不允许备份为 0 而线上非 0
            ok = (b_cnt is not None) and (b_cnt > 0 or not l_cnt)
            result["checks"].append({"name": f"{db_name}.{t} 行数", "ok": ok, "detail": detail})
            if not ok:
                result["ok"] = False
            print(f"  {'✅' if ok else '❌'} {db_name}.{t}：{detail}")

    rto = time.time() - t0
    result["rto_seconds"] = round(rto, 2)
    print(f"\n  演练耗时（RTO 参考）：{rto:.2f} 秒")
    print(f"  结论：{'✅ 备份可完整还原，数据未丢失' if result['ok'] else '❌ 存在失败项，请检查上方 ❌'}")

    # 4) 留痕
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    rec = logs / f"restore_drill_{datetime.now():%Y%m%d_%H%M%S}.json"
    rec.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  记录已写入：{rec}")

    ledger = ROOT / "docs" / "ops-ledger.md"
    if ledger.is_file():
        line = (f"| {datetime.now():%Y-%m-%d} | 恢复演练 | {bdir.name} | "
                f"{'通过' if result['ok'] else '失败'} | RTO {rto:.1f}s，{len(result['checks'])} 项检查 | 自动 |\n")
        with ledger.open("a", encoding="utf-8") as f:
            f.write(line)
        print(f"  已追加到运维台账：{ledger}")

    if not a.keep:
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        print(f"  临时目录保留：{tmp}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
