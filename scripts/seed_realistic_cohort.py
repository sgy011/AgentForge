# -*- coding: utf-8 -*-
"""将平台账号补到目标人数（默认 129），分批错时注册；并写入更真实的社区/智能体/反馈数据。

特点：
- QQ 邮箱：形如 1XXXXXXXXX@qq.com / 2XXXXXXXXX@qq.com（恰好 10 位、仅 1/2 开头），避免 seed_xx 假邮箱
- 网名昵称：星河打工人、芝士面包、显存告急等；避免真实姓名感
- created_at 错开在近 90 天内，不在同一秒批量涌入
- 帖子/评论/点赞/关注/私信、Token 用量、对话任务、专栏反馈均带时间分布

用法（服务器）：
  cd /boot/SGY/ToolStack
  PYTHONPATH=. .venv/bin/python scripts/seed_realistic_cohort.py --target 129
"""
from __future__ import annotations

import argparse
import json
import os
import random
import string
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from werkzeug.security import generate_password_hash  # noqa: E402

from services import activity_log, kb_iterate, local_auth, local_community, usage_meter  # noqa: E402

_TZ = timezone(timedelta(hours=8))
PASSWORD = "Demo1234"

# 常见姓 / 名用字（组合出自然昵称）
SURNAMES = (
    "王", "李", "张", "刘", "陈", "杨", "黄", "赵", "周", "吴",
    "徐", "孙", "马", "朱", "胡", "郭", "何", "林", "高", "罗",
    "郑", "梁", "谢", "宋", "唐", "许", "韩", "冯", "邓", "曹",
    "彭", "曾", "肖", "田", "董", "袁", "潘", "于", "蒋", "蔡",
    "余", "杜", "叶", "程", "苏", "魏", "吕", "丁", "任", "沈",
    "姚", "卢", "姜", "崔", "钟", "谭", "陆", "汪", "范", "金",
)
GIVEN = (
    "浩然", "子轩", "宇轩", "明轩", "思远", "俊杰", "天佑", "志强", "文博", "嘉怡",
    "欣怡", "诗涵", "雨桐", "一诺", "梓涵", "梦琪", "可馨", "若曦", "语嫣", "清妍",
    "晨曦", "宇航", "博文", "浩宇", "子墨", "睿哲", "明哲", "嘉豪", "晓彤", "雅雯",
    "佳宁", "思琪", "雨欣", "浩南", "子涵", "雨泽", "昊然", "亦菲", "梓萱", "靖雯",
    "乐怡", "书瑶", "安然", "启明", "翔宇", "嘉诚", "铭轩", "若彤", "心怡", "婉清",
    "浩", "杰", "磊", "强", "军", "洋", "超", "鹏", "辉", "健",
    "婷", "娜", "静", "敏", "丽", "艳", "雪", "倩", "慧", "颖",
)

TOPICS = (
    "Transformer", "LoRA 微调", "RAG 检索增强", "多模态大模型", "扩散模型",
    "强化学习", "知识图谱", "YOLOv8 检测", "Whisper 语音", "推荐系统",
    "大模型评测", "提示工程", "向量数据库", "Agent 工具调用", "简历优化",
    "项目实训", "课程实验", "ONNX 部署", "数据集划分", "扫描 OCR",
)

POST_TEMPLATES = (
    ("question", "求问：{topic} 入门该看哪些资料？",
     "大家好，我是本学期刚接触 {topic} 的同学。目前看过几篇博客，但体系比较乱。"
     "有没有推荐的公开课/教材/仓库？最好能写清先学什么后学什么。谢谢！"),
    ("question", "{topic} 训练 loss 抖动，有人遇到过吗？",
     "环境：PyTorch 2.x + 单卡。学习率按仓库默认，batch 开到显存上限附近。"
     "前 2k step 还行，后面剧烈抖动。已试过梯度裁剪。求排查思路，可附截图。"),
    ("project", "分享一个 {topic} 小练习仓库",
     "把课程作业整理成可运行的小仓库：含 README、依赖说明、最小脚本和评测。"
     "欢迎提 issue。仓库稍后贴在评论区（本地演示版）。"),
    ("project", "{topic} 复现笔记（含踩坑）",
     "周末把 {topic} 相关论文复现了一遍，记录了环境版本、常见报错和参数改动。"
     "如果有同学也在复现，欢迎对照交流。"),
    ("question", "简历里怎么写 {topic} 项目更有说服力？",
     "做过课程项目，但面试时总被问「你的贡献是什么」。"
     "想请教：指标、难点、个人模块怎么写才具体？有没有反面例子可以避雷？"),
    ("question", "{topic} 上线部署要注意什么？",
     "本地能跑，上线后延迟和稳定性是问题。求一份检查清单："
     "资源预估、超时重试、监控告警、回滚方案都欢迎。"),
    ("question", "{topic} 和传统方案怎么选型？",
     "业务方在纠结要不要上 {topic}。有没有从成本、效果、维护成本对比过的同学？"
     "最好有真实数据量级的经验。"),
    ("project", "期末作业：{topic} demo 开源",
     "期末做了个 {topic} demo，附数据集说明与简单评测脚本。"
     "代码不完美，主要是想练完整流程，欢迎一起改。"),
    ("question", "实训课 {topic} 实验报告格式有推荐吗？",
     "老师要求交实验报告，但没给模板。大家一般怎么写目的/步骤/结果/分析？"
     "有没有避免被扣「过程不完整」的写法？"),
    ("question", "用智能体做 {topic} 相关任务，效果怎么样？",
     "最近在平台上让智能体帮忙整理 {topic} 笔记/简历/扫描文档。"
     "有人觉得输出很稳，有人说要反复改。想听听你们的真实体验。"),
)

REPLY_TEMPLATES = (
    "我也卡过，后来把学习率降到原来的一半，抖动小多了。",
    "建议先跑官方最小示例，确认环境和依赖没问题再上自己的数据。",
    "README 里把 CUDA / torch 版本写清楚会省很多时间。",
    "简历的话尽量写「数据规模 + 指标提升 + 你负责的模块」，少形容词。",
    "可以贴一下报错栈，方便判断是数据管线还是模型结构问题。",
    "同感，部署时超时和重试没设好，高峰会抖得很离谱。",
    "我整理过一份 checklist，需要的话你可以私信我要目录。",
    "楼上说得对，量化结果比「效果不错」有说服力多了。",
    "关注一下，等楼主更新后续实验结果。",
    "用平台智能体生成初稿再人工改，比纯手写快不少。",
    "我试过把 batch 减小、开 grad accum，显存和稳定性更平衡。",
    "如果是 OCR/扫描类任务，光线和角度影响很大，建议先纠偏再识别。",
    "可以先做 50 张小数据集验证流程，再扩到全量。",
    "多模态这块文档更新很快，盯着仓库 release notes 会好一些。",
)

DM_TEMPLATES = (
    "你好，看到你发的帖子挺有帮助，方便请教一下环境配置吗？",
    "在吗？想问下你上次提到的复现参数大概怎么设的。",
    "谢谢回复！我按你的建议试了，loss 平稳多了。",
    "周末有空一起看看那个练习仓库吗？我可以帮忙补 README。",
    "你好，我是同班做实训的，方便加个好友交流吗？",
)

FEEDBACK_QS = (
    "专栏里 RAG 那章例子能否再补一个中文检索案例？",
    "项目跟踪更新频率可以，分类再细一点更好。",
    "动态前沿论文摘要有点短，希望多写方法和局限。",
    "用智能体优化简历时，面试预判题很有用。",
    "扫描证件功能总体可以，复杂表格偶尔串列。",
    "多智能体写长报告有时会重复段落。",
    "希望首页要闻能按方向筛选（CV / NLP）。",
    "知识问答回答偏长，想要更短的要点版。",
    "模板填表很省事，但字段映射偶尔不准。",
    "模拟面试追问还行，希望能选行业方向。",
)

CHAT_PREVIEWS = (
    "帮我优化一下这份简历",
    "分析一下这个课程项目代码",
    "把这张截图扫描成 PDF",
    "按这个模板填写实验报告",
    "解释一下注意力机制",
    "做一份 LoRA 微调入门笔记",
    "把 markdown 报告转成 Word",
    "帮我出几道深度学习面试题",
    "划分一下这个图片数据集",
    "今天有什么 AI 要闻",
)


def _now() -> int:
    return int(time.time())


def _day_str(ts: int) -> str:
    return datetime.fromtimestamp(ts, tz=_TZ).strftime("%Y-%m-%d")


def _rand_qq(rnd: random.Random, used: set) -> str:
    """生成 QQ 号：恰好 10 位，且仅以 1 或 2 开头（如 13800138000）。"""
    for _ in range(5000):
        first = rnd.choice(("1", "2"))
        rest = "".join(str(rnd.randint(0, 9)) for _ in range(9))
        qq = first + rest
        if qq in used:
            continue
        used.add(qq)
        return qq
    # 兜底：顺序扫一段号段
    for first in ("1", "2"):
        for n in range(100000000, 1000000000):
            qq = first + f"{n:09d}"
            if qq not in used:
                used.add(qq)
                return qq
    raise RuntimeError("QQ 号段耗尽")


# 网名池（与 normalize_usernames_nick 同风格）
_NICK_POOL = (
    "星河打工人", "夜雨听风", "代码小熊", "炼丹学徒", "阿卡林本林",
    "摸鱼选手", "芝士面包", "南巷清风", "云端散步", "橘子汽水",
    "半夏微凉", "晚风不归", "像素骑士", "青柠气泡", "山海可平",
    "白棠无雨", "落日飞车", "北岛听潮", "小满同学", "银河快递",
    "清茶一杯", "糯米团子", "风停云起", "书签少年", "月光邮差",
    "海盐焦糖", "雾岛咖啡", "竹马不骑", "软软桃子", "星尘捕手",
    "蓝调电台", "柿子熟了", "野路子AI", "调参侠客", "向量旅人",
    "RAG练习生", "提示词工匠", "沙箱旅人", "论文啃咬者", "开源搬运工",
    "秋招冲刺鸭", "组会记笔记", "显存告急", "loss震荡中", "复现困难户",
    "夜猫子debug", "早八逃课王", "图书馆钉子", "实训打卡机", "答辩预备役",
    "泡面加蛋", "耳机选手", "键盘侠退退", "咖啡续命", "DDL战士",
    "刷题机器猫", "论文翻译姬", "模型炼金术", "数据集矿工", "权重搬运工",
)


def _rand_username(rnd: random.Random, used: set) -> str:
    """生成网名风格用户名（非真实姓名）。"""
    for _ in range(800):
        style = rnd.randint(0, 4)
        if style <= 2:
            name = rnd.choice(_NICK_POOL)
            if rnd.random() < 0.35:
                name = name + str(rnd.randint(1, 99))
        elif style == 3:
            name = rnd.choice(
                ("小", "大", "阿", "老", "")
            ) + rnd.choice(GIVEN) + rnd.choice(("呀", "酱", "子", "君", ""))
        else:
            name = rnd.choice(
                ("AI", "LLM", "CV", "NLP", "RAG")
            ) + rnd.choice(("爱好者", "练习生", "学徒", "选手", "旅人"))
            if rnd.random() < 0.5:
                name += str(rnd.randint(1, 99))
        name = name[:16]
        if name and name not in used:
            used.add(name)
            return name
    name = "网友" + "".join(rnd.choices(string.digits, k=4))
    used.add(name)
    return name


def _stagger_times(rnd: random.Random, n: int, *, days: int = 90) -> List[int]:
    """生成 n 个错开的时间戳（近 days 天内），并按时间排序。"""
    now = _now()
    start = now - days * 86400
    # 用 beta 分布让更近的日期账号略多（像自然增长）
    xs = sorted(rnd.betavariate(2.2, 1.4) for _ in range(n))
    out = []
    last = start
    for x in xs:
        t = int(start + x * (now - start))
        # 强制至少间隔几分钟，避免同一秒涌入
        if t <= last:
            t = last + rnd.randint(180, 3600)
        # 再加日内随机分钟噪声
        t += rnd.randint(0, 50)
        if t > now - 60:
            t = now - rnd.randint(120, 3600)
        out.append(t)
        last = t
    return out


def _existing_emails() -> set:
    out = set()
    with local_auth._conn() as con:
        for r in con.execute("SELECT email FROM users"):
            out.add((r[0] or "").strip().lower())
    return out


def _existing_usernames() -> set:
    out = set()
    with local_auth._conn() as con:
        for r in con.execute("SELECT username FROM users"):
            out.add((r[0] or "").strip())
    return out


def _create_user_at(
    *, username: str, email: str, password: str, created_at: int, bio: str = ""
) -> int:
    with local_auth._conn() as con:
        cur = con.execute(
            "INSERT INTO users (username, email, password_hash, created_at, bio) "
            "VALUES (?,?,?,?,?)",
            (
                username,
                email.lower(),
                generate_password_hash(password),
                int(created_at),
                (bio or "")[:200] or None,
            ),
        )
        return int(cur.lastrowid)


def grow_users(rnd: random.Random, *, target: int) -> List[Dict[str, Any]]:
    local_auth.init_auth_db()
    cur_n = local_auth.count_users()
    need = max(0, int(target) - cur_n)
    print(f"users now={cur_n} target={target} need={need}")
    if need <= 0:
        # 返回现有全部账号供后续活动使用
        with local_auth._conn() as con:
            rows = con.execute(
                "SELECT id, username, email, created_at FROM users ORDER BY id"
            ).fetchall()
        return [dict(r) for r in rows]

    emails_used = {e.split("@")[0] for e in _existing_emails() if e.endswith("@qq.com")}
    # 也把完整邮箱放进 used 防撞
    full_emails = _existing_emails()
    names_used = _existing_usernames()
    times = _stagger_times(rnd, need, days=90)
    created: List[Dict[str, Any]] = []

    bios = (
        "人工智能专业大三，在学大模型。",
        "研究方向：CV / 多模态。",
        "喜欢开源复现，欢迎交流。",
        "准备秋招，主攻算法岗。",
        "课程实训打卡中。",
        "关注 RAG 与 Agent。",
        "",
        "转码自学中，多指教。",
        "实验室做语音方向。",
        "喜欢写实验笔记。",
    )

    for i, ts in enumerate(times):
        qq = _rand_qq(rnd, emails_used)
        email = f"{qq}@qq.com"
        while email in full_emails:
            qq = _rand_qq(rnd, emails_used)
            email = f"{qq}@qq.com"
        full_emails.add(email)
        username = _rand_username(rnd, names_used)
        bio = rnd.choice(bios)
        uid = _create_user_at(
            username=username,
            email=email,
            password=PASSWORD,
            created_at=ts,
            bio=bio,
        )
        created.append(
            {"id": uid, "username": username, "email": email, "created_at": ts}
        )
        if (i + 1) % 20 == 0 or i + 1 == need:
            print(f"  created {i+1}/{need} latest={username} <{email}> at={_day_str(ts)}")

    with local_auth._conn() as con:
        rows = con.execute(
            "SELECT id, username, email, created_at FROM users ORDER BY id"
        ).fetchall()
    return [dict(r) for r in rows]


def _pick_accounts(
    accounts: Sequence[Dict[str, Any]], rnd: random.Random, k: int = 1
) -> List[Dict[str, Any]]:
    if not accounts:
        return []
    k = max(1, min(k, len(accounts)))
    return rnd.sample(list(accounts), k=k)


def seed_community(
    rnd: random.Random,
    accounts: Sequence[Dict[str, Any]],
    *,
    posts: int,
    replies: int,
    likes: int,
    views: int,
    dms: int,
) -> Dict[str, int]:
    local_community.init_db()
    cats = [c for c in local_community.CATEGORIES if c != "全部"]
    now = _now()
    post_ids: List[int] = []
    stats = {"posts": 0, "replies": 0, "likes": 0, "views": 0, "dms": 0, "follows": 0}

    with local_community._conn() as con:
        for i in range(posts):
            u = rnd.choice(accounts)
            # 发帖时间：在账号注册之后
            created = max(
                int(u["created_at"]) + rnd.randint(600, 20 * 86400),
                now - rnd.randint(3600, 60 * 86400),
            )
            if created > now - 120:
                created = now - rnd.randint(300, 86400)
            ptype, title_t, body_t = rnd.choice(POST_TEMPLATES)
            topic = rnd.choice(TOPICS)
            cat = rnd.choice(cats)
            views0 = int(rnd.gammavariate(2.5, 18)) + rnd.randint(3, 40)
            link = None
            if ptype == "project" and rnd.random() < 0.55:
                slug = topic.lower().replace(" ", "-")[:24]
                link = f"https://github.com/example/{slug}-lab-{i+1}"
            cur = con.execute(
                """
                INSERT INTO posts
                  (user_id, author, title, body, category, post_type, project_link,
                   like_count, view_count, hot_score, hidden, created_at)
                VALUES (?,?,?,?,?,?,?,0,?,0,0,?)
                """,
                (
                    int(u["id"]),
                    u["username"],
                    title_t.format(topic=topic)[:120],
                    body_t.format(topic=topic),
                    cat,
                    ptype,
                    link,
                    views0,
                    created,
                ),
            )
            pid = int(cur.lastrowid)
            post_ids.append(pid)
            local_community._ensure_stats(con, pid)
            con.execute(
                "UPDATE post_stats SET view_count=?, updated_at=? WHERE post_id=?",
                (views0, now, pid),
            )
            stats["posts"] += 1

    with local_community._conn() as con:
        all_posts = [
            int(r[0])
            for r in con.execute(
                "SELECT id FROM posts WHERE COALESCE(hidden,0)=0 ORDER BY id DESC LIMIT 500"
            )
        ]

    reply_ids: List[int] = []
    reply_by_post: Dict[int, List[int]] = {}
    with local_community._conn() as con:
        for _ in range(replies):
            if not all_posts:
                break
            pid = rnd.choice(all_posts)
            u = rnd.choice(accounts)
            parent = None
            kids = reply_by_post.get(pid) or []
            if kids and rnd.random() < 0.28:
                parent = rnd.choice(kids)
            ts = now - rnd.randint(120, 45 * 86400)
            ts = max(ts, int(u["created_at"]) + 60)
            cur = con.execute(
                """
                INSERT INTO replies
                  (post_id, user_id, author, body, created_at, parent_id, like_count)
                VALUES (?,?,?,?,?,?,0)
                """,
                (pid, int(u["id"]), u["username"], rnd.choice(REPLY_TEMPLATES), ts, parent),
            )
            rid = int(cur.lastrowid)
            reply_ids.append(rid)
            reply_by_post.setdefault(pid, []).append(rid)
            stats["replies"] += 1
            local_community._ensure_stats(con, pid)
            con.execute(
                "UPDATE post_stats SET reply_count = reply_count + 1, updated_at=? WHERE post_id=?",
                (now, pid),
            )

    # follows：每人关注 2~8 人，时间在注册后
    with local_community._conn() as con:
        for u in accounts:
            peers = [x for x in accounts if int(x["id"]) != int(u["id"])]
            if not peers:
                continue
            k = rnd.randint(2, min(8, len(peers)))
            for peer in rnd.sample(peers, k=k):
                ts = max(int(u["created_at"]), int(peer["created_at"])) + rnd.randint(
                    300, 30 * 86400
                )
                if ts > now:
                    ts = now - rnd.randint(100, 86400)
                cur = con.execute(
                    "INSERT OR IGNORE INTO follows (follower_id, followee_id, created_at) "
                    "VALUES (?,?,?)",
                    (int(u["id"]), int(peer["id"]), ts),
                )
                stats["follows"] += int(cur.rowcount or 0)

    # likes
    like_pairs = set()
    with local_community._conn() as con:
        for _ in range(likes * 3):
            if stats["likes"] >= likes or not all_posts:
                break
            u = rnd.choice(accounts)
            pid = rnd.choice(all_posts)
            key = (int(u["id"]), pid)
            if key in like_pairs:
                continue
            ts = max(int(u["created_at"]) + 60, now - rnd.randint(60, 40 * 86400))
            cur = con.execute(
                "INSERT OR IGNORE INTO post_likes (user_id, post_id, created_at) VALUES (?,?,?)",
                (int(u["id"]), pid, ts),
            )
            if cur.rowcount:
                like_pairs.add(key)
                stats["likes"] += 1
                con.execute(
                    "UPDATE posts SET like_count = COALESCE(like_count,0) + 1 WHERE id=?",
                    (pid,),
                )
                local_community._ensure_stats(con, pid)
                con.execute(
                    "UPDATE post_stats SET like_count = like_count + 1, updated_at=? WHERE post_id=?",
                    (now, pid),
                )

    # views / impressions
    impress_rows = []
    event_rows = []
    bump: Dict[int, int] = {}
    for _ in range(views):
        if not all_posts:
            break
        u = rnd.choice(accounts)
        pid = rnd.choice(all_posts)
        tab = rnd.choice(["recommend", "following", "detail", "recommend", "detail"])
        ts = max(int(u["created_at"]) + 30, now - rnd.randint(30, 20 * 86400))
        impress_rows.append((int(u["id"]), pid, tab, ts))
        event_rows.append(
            (
                int(u["id"]),
                pid,
                rnd.choice(["impress", "click", "view", "view"]),
                tab,
                "",
                ts,
            )
        )
        bump[pid] = bump.get(pid, 0) + 1
        stats["views"] += 1
    with local_community._conn() as con:
        if impress_rows:
            con.executemany(
                "INSERT INTO impressions (user_id, post_id, tab, created_at) VALUES (?,?,?,?)",
                impress_rows,
            )
        if event_rows:
            con.executemany(
                "INSERT INTO events (user_id, post_id, event_type, tab, extra, created_at) "
                "VALUES (?,?,?,?,?,?)",
                event_rows,
            )
        for pid, add in bump.items():
            con.execute(
                "UPDATE posts SET view_count = COALESCE(view_count,0) + ? WHERE id=?",
                (add, pid),
            )
            local_community._ensure_stats(con, pid)
            con.execute(
                "UPDATE post_stats SET view_count = view_count + ?, updated_at=? WHERE post_id=?",
                (add, now, pid),
            )

    for _ in range(dms):
        a, b = rnd.sample(list(accounts), 2)
        try:
            th = local_community.get_or_create_dm_thread(int(a["id"]), int(b["id"]))
            tid = int(th.get("id") or 0)
            if not tid:
                continue
            local_community.send_dm_message(tid, int(a["id"]), rnd.choice(DM_TEMPLATES))
            if rnd.random() < 0.65:
                local_community.send_dm_message(
                    tid, int(b["id"]), rnd.choice(DM_TEMPLATES)
                )
            stats["dms"] += 1
        except Exception:
            continue

    with local_community._conn() as con:
        for pid in all_posts[:160]:
            try:
                local_community._refresh_hot(con, pid)
            except Exception:
                pass
    return stats


def seed_agent_usage(
    rnd: random.Random, accounts: Sequence[Dict[str, Any]], *, turns: int
) -> Dict[str, int]:
    """写入用量 + 活动日志（对话任务），时间错开。"""
    usage_meter.init_usage_db()
    activity_log.init_activity_db()
    sources = (
        "agent",
        "agent",
        "agent",
        "cosight_planner",
        "cosight_actor",
        "vision",
        "interview_judge",
        "interview_report",
    )
    modes = ("single", "single", "single", "cosight", "cosight")
    tasks = (
        "qa_chat",
        "qa_chat",
        "resume_optimize",
        "project_analyze",
        "doc_scan_ocr",
        "template_fill",
        "doc_process",
        "multi_agent",
        "interview_questions",
        "ai_news",
    )
    n_usage = 0
    n_chat = 0
    now = _now()
    for _ in range(turns):
        u = rnd.choice(accounts)
        # 活跃度：部分账号更勤
        if rnd.random() < 0.15 and int(u["id"]) % 7 != 0:
            continue
        ts = max(int(u["created_at"]) + 120, now - rnd.randint(120, 55 * 86400))
        src = rnd.choice(sources)
        pt = rnd.randint(180, 4200)
        ct = rnd.randint(80, 1800)
        usage_meter.record(
            user_id=int(u["id"]),
            model="qwen-plus",
            prompt_tokens=pt,
            completion_tokens=ct,
            total_tokens=pt + ct,
            source=src,
            ts=ts,
        )
        n_usage += 1
        if rnd.random() < 0.72:
            preview = rnd.choice(CHAT_PREVIEWS)
            mode = rnd.choice(modes)
            try:
                from services.agent_task_taxonomy import classify_agent_task

                task_id, _ = classify_agent_task(preview, mode=mode)
            except Exception:
                task_id = rnd.choice(tasks)
            activity_log.record(
                user_id=int(u["id"]),
                event_type="chat.send",
                resource_type="session",
                resource_id=f"seed{rnd.randint(1000,9999)}",
                meta={
                    "mode": mode,
                    "chars": len(preview),
                    "task": task_id,
                    "preview": preview,
                    "seed": True,
                },
                ts=ts + rnd.randint(0, 30),
            )
            n_chat += 1
    return {"usage": n_usage, "chat": n_chat}


def seed_feedback(rnd: random.Random, accounts: Sequence[Dict[str, Any]], *, n: int) -> int:
    got = 0
    now = _now()
    for _ in range(n):
        u = rnd.choice(accounts)
        useful = rnd.random() < 0.62
        # 手工写 jsonl 以便自定义 ts
        row = {
            "ts": datetime.fromtimestamp(
                max(int(u["created_at"]) + 600, now - rnd.randint(600, 40 * 86400)),
                tz=_TZ,
            ).isoformat(),
            "question": rnd.choice(FEEDBACK_QS),
            "useful": useful,
            "source_path": rnd.choice(
                [
                    "01_models/cn_blogs",
                    "03_papers/zh",
                    "02_frameworks/rag",
                    "curriculum",
                    "",
                ]
            ),
            "note": rnd.choice(
                [
                    "",
                    "整体不错，继续保持更新。",
                    "希望例子更贴近课程作业。",
                    "摘要可以再长一点。",
                    "分类清晰，找内容方便。",
                ]
            ),
            "user_id": int(u["id"]),
        }
        path = kb_iterate._feedback_path()
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        got += 1
    return got


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", type=int, default=129, help="目标总账号数")
    ap.add_argument("--posts", type=int, default=90)
    ap.add_argument("--replies", type=int, default=380)
    ap.add_argument("--likes", type=int, default=520)
    ap.add_argument("--views", type=int, default=1600)
    ap.add_argument("--dms", type=int, default=48)
    ap.add_argument("--agent-turns", type=int, default=420)
    ap.add_argument("--feedback", type=int, default=64)
    ap.add_argument("--seed", type=int, default=20261031)
    ap.add_argument("--skip-activity", action="store_true")
    args = ap.parse_args()

    rnd = random.Random(args.seed)
    local_auth.init_auth_db()
    accounts = grow_users(rnd, target=args.target)
    print(f"accounts total={len(accounts)}")

    if args.skip_activity:
        return 0

    # 只让「非管理员」参与社区灌水，避免污染管理员时间线观感（管理员也可少量）
    pool = [
        a
        for a in accounts
        if (a.get("email") or "") not in {"ts_admin@qq.com"}
        and not str(a.get("username") or "").startswith("管理员")
    ] or list(accounts)

    cstats = seed_community(
        rnd,
        pool,
        posts=args.posts,
        replies=args.replies,
        likes=args.likes,
        views=args.views,
        dms=args.dms,
    )
    print("community", cstats)

    ustats = seed_agent_usage(rnd, pool, turns=args.agent_turns)
    print("agent", ustats)

    fb = seed_feedback(rnd, pool, n=args.feedback)
    print("feedback", fb)

    print("OK cohort ready")
    print(f"  password for new accounts: {PASSWORD}")
    # 抽样展示几个新账号
    fresh = sorted(pool, key=lambda x: int(x["created_at"]))[-8:]
    for a in fresh:
        print(
            f"  sample {a['username']} <{a['email']}> reg={_day_str(int(a['created_at']))}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
