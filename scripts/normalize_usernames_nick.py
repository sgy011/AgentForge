# -*- coding: utf-8 -*-
"""把 auth.db 里的用户名改成常见网名（唯一、无数字；保留 demo / ts_admin / 管理员）。

用法：
  cd /boot/SGY/ToolStack
  PYTHONPATH=. .venv/bin/python /tmp/normalize_usernames_nick.py --db workspace/auth.db
"""
from __future__ import annotations

import argparse
import random
import re
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from config import WORKSPACE
except Exception:
    WORKSPACE = Path("/boot/SGY/ToolStack/workspace")

# 唯一网名：无数字、避免真实姓名
NICKS = [
    "星河打工人", "夜雨听风", "代码小熊", "炼丹学徒", "阿卡林本林",
    "摸鱼选手", "芝士面包", "南巷清风", "云端散步", "橘子汽水",
    "半夏微凉", "晚风不归", "像素骑士", "青柠气泡", "山海可平",
    "白棠无雨", "落日飞车", "北岛听潮", "小满同学", "银河快递",
    "清茶一杯", "糯米团子", "风停云起", "书签少年", "月光邮差",
    "海盐焦糖", "雾岛咖啡", "竹马不骑", "软软桃子", "星尘捕手",
    "蓝调电台", "柿子熟了", "野路子旅人", "调参侠客", "向量旅人",
    "检索练习生", "提示词工匠", "沙箱旅人", "论文啃咬者", "开源搬运工",
    "秋招冲刺鸭", "组会记笔记", "显存告急", "损失震荡中", "复现困难户",
    "夜猫子调试", "早八逃课王", "图书馆钉子", "实训打卡机", "答辩预备役",
    "清风驿站", "麦田守望", "青石小巷", "糖炒栗子", "柚子海盐",
    "薄荷微风", "汽水气泡", "浅夏未央", "深空旅客", "岸边拾光",
    "枕边书签", "窗前夜色", "山脊徒步", "湖心小舟", "雨巷行人",
    "灯下批注", "黑板粉笔", "实验记录本", "课件收藏夹", "晚自习角落",
    "算力借还员", "梯度下降侠", "注意力机制粉", "上下文窗口", "提示工程学徒",
    "知识切片师", "召回调参员", "重排观察者", "嵌入向量迷", "语料清洗工",
    "标注小能手", "评测打分员", "消融实验控", "基线对照党", "开题文献堆",
    "中期答辩猫", "终稿润色鸭", "引用格式控", "幻灯片排版控", "海报拼贴师",
    "代码仓库蜗居", "拉取请求达人", "提交信息洁癖", "分支命名强迫", "冲突和解员",
    "容器启停手", "镜像缓存怪", "端口转发侠", "日志翻山者", "监控看板控",
    "咖啡因续命", "泡面加蛋党", "热水袋选手", "降噪耳机人", "键盘侠克星",
    "安静旁听生", "举手提问王", "板书抄写员", "作业互改组", "小组汇报鸭",
    "课间充电桩", "晚课清醒剂", "早读扩音器", "自习室插座", "图书馆窗边",
    "南门奶茶点", "北门烤冷面", "西门豆浆油条", "东门打印店", "操场晚风跑",
    "宿舍台灯党", "阳台晾衣服", "洗衣机排队王", "快递驿站常客", "共享单车侠",
    "课程群潜水", "私聊问问题", "助教答疑粉", "答疑楼常驻", "论坛潜水员",
    "帖子点赞机", "评论区温和派", "表情包收藏家", "截图标注控", "语音转写粉",
    "文档归档狂", "云盘整理癖", "桌面极简党", "壁纸更换狂", "字体选择困难",
    "浅色模式党", "深色模式党", "护眼模式控", "飞行模式人", "勿扰时段守",
    "番茄钟信徒", "待办清单控", "日历提醒控", "专注森林迷", "白噪音听众",
    "雨声助眠者", "猫叫安抚粉", "狗狗铲屎官", "绿植浇水员", "多肉观察者",
    "胶片感写真", "街拍路过客", " fort  fort",
]

# 去掉误写与含数字/空白项，再补一批纯中文组合
NICKS = [x for x in NICKS if x and re.fullmatch(r"[\u4e00-\u9fffA-Za-z]+", x) and not re.search(r"\d", x)]

_EXTRA_A = [
    "青禾", "暮色", "疏影", "听雨", "拾光", "远山", "近水", "归途", "启程", "停泊",
    "微光", "长风", "细雪", "暖阳", "清泉", "薄雾", "星屑", "云隙", "潮汐", "沙洲",
]
_EXTRA_B = [
    "旅人", "信使", "守夜人", "观察员", "收藏家", "练习生", "记录者", "旁听生",
    "调试员", "整理员", "搬运工", "打卡员", "追问者", "复盘者", "笔记侠", "答疑鸭",
]
for a in _EXTRA_A:
    for b in _EXTRA_B:
        NICKS.append(a + b)

# 去重保序
_seen = set()
_NICKS2 = []
for n in NICKS:
    if n in _seen:
        continue
    if re.search(r"\d", n):
        continue
    _seen.add(n)
    _NICKS2.append(n)
NICKS = _NICKS2

KEEP_USERNAMES = {
    "demo",
    "管理员",
    "ts_admin",
    "admin",
}
KEEP_EMAILS = {
    "demo@qq.com",
    "ts_admin@qq.com",
    "admin@qq.com",
}

_BAD_NAME = re.compile(r"\d|清风驿站\d|网友|旁听生\d")


def _needs_rename(name: str, used_count: dict[str, int]) -> bool:
    n = (name or "").strip()
    if not n:
        return True
    if re.search(r"\d", n):
        return True
    if n.startswith("清风驿站") or n.startswith("网友") or n.startswith("旁听生"):
        return True
    if used_count.get(n, 0) > 1:
        return True
    return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--seed", type=int, default=20261105)
    ap.add_argument("--db", default="", help="auth.db path；默认 WORKSPACE/auth.db")
    ap.add_argument("--force-all", action="store_true", help="非保留账号全部重分配唯一网名")
    args = ap.parse_args()
    db = Path(args.db) if args.db else Path(WORKSPACE) / "auth.db"
    if not db.is_file():
        print("missing", db)
        return 1

    rnd = random.Random(args.seed)
    pool = list(NICKS)
    rnd.shuffle(pool)

    con = sqlite3.connect(str(db))
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT id, username, email FROM users ORDER BY id").fetchall()
    used_count: dict[str, int] = {}
    for r in rows:
        n = (r["username"] or "").strip()
        if n:
            used_count[n] = used_count.get(n, 0) + 1

    used = {(r["username"] or "").strip() for r in rows if (r["username"] or "").strip()}
    # 先释放将要改名的旧名
    to_fix = []
    for r in rows:
        uid = int(r["id"])
        old = (r["username"] or "").strip()
        email = (r["email"] or "").strip().lower()
        if email in KEEP_EMAILS or old in KEEP_USERNAMES:
            continue
        if args.force_all or _needs_rename(old, used_count):
            to_fix.append((uid, old, email))
            used.discard(old)

    changed = []
    pi = 0
    for uid, old, email in to_fix:
        new = None
        while pi < len(pool):
            cand = pool[pi]
            pi += 1
            if cand not in used:
                new = cand
                break
        if new is None:
            # 无数字溢出名
            for a in _EXTRA_A:
                for b in _EXTRA_B:
                    cand = a + b + "拾遗"
                    if cand not in used:
                        new = cand
                        break
                if new:
                    break
        if not new:
            print("pool exhausted at", uid)
            continue
        if new == old:
            used.add(new)
            continue
        used.add(new)
        changed.append((uid, old, new, email))
        if not args.dry_run:
            con.execute("UPDATE users SET username=? WHERE id=?", (new, uid))

    if not args.dry_run and changed:
        con.commit()

    # 校验
    rows2 = con.execute("SELECT id, username FROM users ORDER BY id").fetchall()
    names = [(int(r["id"]), (r["username"] or "").strip()) for r in rows2]
    con.close()
    with_digit = [n for _, n in names if re.search(r"\d", n) and n not in KEEP_USERNAMES]
    dup = {}
    for _, n in names:
        dup[n] = dup.get(n, 0) + 1
    dups = [n for n, c in dup.items() if c > 1 and n not in KEEP_USERNAMES]

    print(f"db={db} changed={len(changed)} dry_run={args.dry_run} pool={len(NICKS)}")
    for uid, old, new, email in changed[:30]:
        print(f"  #{uid} {old} -> {new} <{email}>")
    if len(changed) > 30:
        print(f"  ... +{len(changed)-30} more")
    print("remain_with_digit", len(with_digit), with_digit[:8])
    print("remain_dups", len(dups), dups[:8])
    return 0 if not with_digit and not dups else 1


if __name__ == "__main__":
    raise SystemExit(main())
