# -*- coding: utf-8 -*-
"""批量写入社区测试账号 + 帖子 + 评论 + 浏览/点赞/关注/私信（批量写库，避免逐条过慢）。"""
from __future__ import annotations

import argparse
import os
import random
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

if "--workspace" in sys.argv:
    i = sys.argv.index("--workspace")
    if i + 1 < len(sys.argv):
        os.environ["AGENT_WORKSPACE"] = sys.argv[i + 1]
        os.environ.setdefault("AGENT_AUTH_DB", str(Path(sys.argv[i + 1]) / "auth.db"))

from services import local_auth, local_community  # noqa: E402

CATEGORIES = [c for c in local_community.CATEGORIES if c != "全部"]

POST_TEMPLATES = [
    ("question", "求推荐：{topic} 入门路径？", "最近在学 {topic}，想请教大家从哪几篇资料/项目开始比较合适？欢迎分享踩坑经验。"),
    ("question", "{topic} 训练不收敛怎么办？", "用的是常见开源实现，loss 抖得很厉害。有人遇到过类似情况吗？环境是 PyTorch + 单卡。"),
    ("project", "开源小项目：{topic} 练习仓库", "整理了一个 {topic} 练习仓库，含 README、最小可运行脚本与评测说明。欢迎试用提 issue。"),
    ("project", "{topic} 复现笔记合集", "把最近复现的 {topic} 相关论文做成笔记合集，含关键步骤与常见报错。希望对新人有帮助。"),
    ("question", "如何向简历写 {topic} 相关项目？", "项目做过但不会写亮点。想听听面试官视角：量化指标、难点、个人贡献怎么写更清楚？"),
    ("question", "{topic} 部署到生产要注意什么？", "本地能跑，上线后延迟和稳定性是问题。求部署清单（监控、回滚、资源预估）。"),
    ("question", "{topic} 和传统方案怎么选型？", "业务侧在纠结要不要上 {topic}。有没有从成本/效果/维护角度对比过的同学？"),
    ("project", "{topic} 课程作业示例", "期末作业做了个 {topic} 小 demo，附数据集说明与评测脚本，欢迎一起改。"),
]

REPLY_TEMPLATES = [
    "同感，我也卡在这一步，后来换了更小的 batch 才稳住。",
    "可以先看官方 tutorial，再对照一篇综述，效率会高很多。",
    "建议把复现环境（CUDA / 依赖版本）写进 README，否则别人很难跑通。",
    "我这边试过，学习率调到原来的 0.3~0.5 会好一些。",
    "如果是简历场景，记得写清数据规模、指标提升和你负责的模块。",
    "欢迎把报错栈贴出来，方便定位是数据还是模型结构问题。",
    "这个方向最近更新很快，关注 arXiv + 社区讨论会更有感觉。",
    "可以加一个最小 demo（几十行），比长文档更有说服力。",
    "赞同楼上，量化结果比形容词更有说服力。",
    "我整理过一份 checklist，需要的话可以继续追问细节。",
    "有同类问题，关注一下，希望楼主更新后续结果。",
    "部署时记得把超时和重试策略设好，不然高峰会抖。",
]

DM_TEMPLATES = [
    "你好，看到你发的帖子很有帮助，方便交流一下吗？",
    "在吗？想请教一下你上次提到的复现环境。",
    "谢谢回复！我按你的建议试了，效果好多了。",
    "周末有空一起看看这个开源仓库吗？",
]

TOPICS = [
    "Transformer", "LoRA 微调", "RAG", "多模态", "扩散模型", "强化学习",
    "知识图谱", "目标检测", "语音识别", "推荐系统", "大模型评测", "提示工程",
]

USER_PROFILES = [
    ("alice_ai", "alice_ai@qq.com", "Demo1234", "Alice"),
    ("bob_ml", "bob_ml@qq.com", "Demo1234", "Bob"),
    ("carol_nlp", "carol_nlp@qq.com", "Demo1234", "Carol"),
    ("dave_cv", "dave_cv@qq.com", "Demo1234", "Dave"),
    ("erin_rl", "erin_rl@qq.com", "Demo1234", "Erin"),
    ("frank_kg", "frank_kg@qq.com", "Demo1234", "Frank"),
    ("grace_llm", "grace_llm@qq.com", "Demo1234", "Grace"),
    ("henry_rec", "henry_rec@qq.com", "Demo1234", "Henry"),
    ("ivy_speech", "ivy_speech@qq.com", "Demo1234", "Ivy"),
    ("jack_data", "jack_data@qq.com", "Demo1234", "Jack"),
]


def ensure_user(username: str, email: str, password: str, display: str) -> tuple[int, str]:
    row = local_auth.get_user_by_email(email)
    if row:
        return int(row["id"]), (row["username"] or display or username)
    return int(local_auth.create_user(username=username, email=email, password=password)), display or username


def ensure_demo() -> tuple[int, str]:
    row = local_auth.get_user_by_email("demo@qq.com")
    if row:
        return int(row["id"]), row["username"] or "demo"
    return int(local_auth.create_user("demo", "demo@qq.com", "Demo1234")), "demo"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workspace", default="")
    ap.add_argument("--users", type=int, default=10)
    ap.add_argument("--posts", type=int, default=40)
    ap.add_argument("--replies", type=int, default=220)
    ap.add_argument("--likes", type=int, default=360)
    ap.add_argument("--reply-likes", type=int, default=160)
    ap.add_argument("--views", type=int, default=900)
    ap.add_argument("--dms", type=int, default=24)
    ap.add_argument("--seed", type=int, default=43)
    args = ap.parse_args()

    if args.workspace:
        os.environ["AGENT_WORKSPACE"] = args.workspace
        os.environ["AGENT_AUTH_DB"] = str(Path(args.workspace) / "auth.db")

    rnd = random.Random(args.seed)
    local_community.init_db()
    now = int(time.time())

    accounts: list[tuple[int, str]] = [ensure_demo()]
    for username, email, password, display in USER_PROFILES[: max(1, min(args.users, len(USER_PROFILES)))]:
        accounts.append(ensure_user(username, email, password, display))
    uniq, seen = [], set()
    for uid, name in accounts:
        if uid in seen:
            continue
        seen.add(uid)
        uniq.append((uid, name))
    accounts = uniq
    account_ids = [u for u, _ in accounts]

    # ---- posts ----
    post_ids: list[int] = []
    with local_community._conn() as con:
        for i in range(max(0, args.posts)):
            uid, author = rnd.choice(accounts)
            ptype, title_t, body_t = rnd.choice(POST_TEMPLATES)
            topic = rnd.choice(TOPICS)
            cat = rnd.choice(CATEGORIES)
            link = (
                f"https://github.com/example/{topic.lower().replace(' ', '-')}-demo-{i+1}"
                if ptype == "project"
                else None
            )
            views0 = rnd.randint(12, 160)
            created = now - rnd.randint(300, 18 * 86400)
            # is_seed=1：演示种子帖，不计入互评教学成效
            try:
                cur = con.execute(
                    """
                    INSERT INTO posts
                      (user_id, author, title, body, category, post_type, project_link,
                       like_count, view_count, hot_score, hidden, created_at, is_seed)
                    VALUES (?,?,?,?,?,?,?,0,?,0,0,?,1)
                    """,
                    (
                        uid,
                        author,
                        title_t.format(topic=topic)[:120],
                        body_t.format(topic=topic),
                        cat,
                        ptype,
                        link,
                        views0,
                        created,
                    ),
                )
            except Exception:
                cur = con.execute(
                    """
                    INSERT INTO posts
                      (user_id, author, title, body, category, post_type, project_link,
                       like_count, view_count, hot_score, hidden, created_at)
                    VALUES (?,?,?,?,?,?,?,0,?,0,0,?)
                    """,
                    (
                        uid,
                        author,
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
            local_community._fts_upsert(con, pid)
            con.execute(
                "UPDATE post_stats SET view_count=?, updated_at=? WHERE post_id=?",
                (views0, now, pid),
            )

    with local_community._conn() as con:
        all_posts = [
            int(r[0])
            for r in con.execute(
                "SELECT id FROM posts WHERE COALESCE(hidden,0)=0 ORDER BY id DESC LIMIT 300"
            )
        ]

    # ---- replies (batch insert, skip notify) ----
    new_replies = 0
    reply_ids: list[int] = []
    reply_by_post: dict[int, list[int]] = {}
    with local_community._conn() as con:
        for _ in range(max(0, args.replies)):
            if not all_posts:
                break
            pid = rnd.choice(all_posts)
            uid, author = rnd.choice(accounts)
            parent = None
            kids = reply_by_post.get(pid) or []
            if kids and rnd.random() < 0.3:
                parent = rnd.choice(kids)
            cur = con.execute(
                """
                INSERT INTO replies
                  (post_id, user_id, author, body, created_at, parent_id, like_count)
                VALUES (?,?,?,?,?,?,0)
                """,
                (
                    pid,
                    uid,
                    author,
                    rnd.choice(REPLY_TEMPLATES),
                    now - rnd.randint(60, 14 * 86400),
                    parent,
                ),
            )
            rid = int(cur.lastrowid)
            reply_ids.append(rid)
            reply_by_post.setdefault(pid, []).append(rid)
            new_replies += 1
            local_community._ensure_stats(con, pid)
            con.execute(
                "UPDATE post_stats SET reply_count = reply_count + 1, updated_at=? WHERE post_id=?",
                (now, pid),
            )

    # ---- follows ----
    follow_n = 0
    with local_community._conn() as con:
        for uid in account_ids:
            peers = [x for x in account_ids if x != uid]
            for peer in rnd.sample(peers, k=min(5, len(peers))):
                cur = con.execute(
                    "INSERT OR IGNORE INTO follows (follower_id, followee_id, created_at) VALUES (?,?,?)",
                    (uid, peer, now - rnd.randint(0, 10 * 86400)),
                )
                follow_n += int(cur.rowcount or 0)

    # ---- post likes (unique pairs) ----
    like_n = 0
    like_pairs = set()
    attempts = max(0, args.likes) * 3
    with local_community._conn() as con:
        for _ in range(attempts):
            if like_n >= args.likes or not all_posts:
                break
            uid = rnd.choice(account_ids)
            pid = rnd.choice(all_posts)
            key = (uid, pid)
            if key in like_pairs:
                continue
            cur = con.execute(
                "INSERT OR IGNORE INTO post_likes (user_id, post_id, created_at) VALUES (?,?,?)",
                (uid, pid, now - rnd.randint(0, 12 * 86400)),
            )
            if cur.rowcount:
                like_pairs.add(key)
                like_n += 1
                con.execute(
                    "UPDATE posts SET like_count = COALESCE(like_count,0) + 1 WHERE id=?",
                    (pid,),
                )
                local_community._ensure_stats(con, pid)
                con.execute(
                    "UPDATE post_stats SET like_count = like_count + 1, updated_at=? WHERE post_id=?",
                    (now, pid),
                )

    # ---- reply likes ----
    reply_like_n = 0
    with local_community._conn() as con:
        if not reply_ids:
            reply_ids = [
                int(r[0])
                for r in con.execute("SELECT id FROM replies ORDER BY id DESC LIMIT 500")
            ]
        seen_rl = set()
        for _ in range(max(0, args.reply_likes) * 3):
            if reply_like_n >= args.reply_likes or not reply_ids:
                break
            uid = rnd.choice(account_ids)
            rid = rnd.choice(reply_ids)
            key = (uid, rid)
            if key in seen_rl:
                continue
            cur = con.execute(
                "INSERT OR IGNORE INTO reply_likes (user_id, reply_id, created_at) VALUES (?,?,?)",
                (uid, rid, now - rnd.randint(0, 10 * 86400)),
            )
            if cur.rowcount:
                seen_rl.add(key)
                reply_like_n += 1
                con.execute(
                    "UPDATE replies SET like_count = COALESCE(like_count,0) + 1 WHERE id=?",
                    (rid,),
                )

    # ---- views / impressions / events (batched) ----
    view_n = 0
    view_bump: dict[int, int] = {}
    impress_rows = []
    event_rows = []
    for _ in range(max(0, args.views)):
        if not all_posts:
            break
        uid = rnd.choice(account_ids)
        pid = rnd.choice(all_posts)
        tab = rnd.choice(["recommend", "following", "detail"])
        ts = now - rnd.randint(0, 7 * 86400)
        impress_rows.append((uid, pid, tab, ts))
        event_rows.append((uid, pid, rnd.choice(["impress", "click", "view"]), tab, "", ts))
        view_bump[pid] = view_bump.get(pid, 0) + 1
        view_n += 1
    with local_community._conn() as con:
        con.executemany(
            "INSERT INTO impressions (user_id, post_id, tab, created_at) VALUES (?,?,?,?)",
            impress_rows,
        )
        con.executemany(
            "INSERT INTO events (user_id, post_id, event_type, tab, extra, created_at) VALUES (?,?,?,?,?,?)",
            event_rows,
        )
        for pid, add in view_bump.items():
            con.execute(
                "UPDATE posts SET view_count = COALESCE(view_count,0) + ? WHERE id=?",
                (add, pid),
            )
            local_community._ensure_stats(con, pid)
            con.execute(
                "UPDATE post_stats SET view_count = view_count + ?, updated_at=? WHERE post_id=?",
                (add, now, pid),
            )

    # ---- DMs ----
    dm_n = 0
    for _ in range(max(0, args.dms)):
        a, b = rnd.sample(accounts, 2)
        try:
            th = local_community.get_or_create_dm_thread(a[0], b[0])
            tid = int(th.get("id") or 0)
            if not tid:
                continue
            local_community.send_dm_message(tid, a[0], rnd.choice(DM_TEMPLATES))
            if rnd.random() < 0.7:
                local_community.send_dm_message(tid, b[0], rnd.choice(DM_TEMPLATES))
            dm_n += 1
        except Exception:
            continue

    # ---- refresh hot ----
    with local_community._conn() as con:
        for pid in all_posts[:120]:
            try:
                local_community._refresh_hot(con, pid)
            except Exception:
                pass
        n_posts = con.execute("SELECT COUNT(*) FROM posts").fetchone()[0]
        n_replies = con.execute("SELECT COUNT(*) FROM replies").fetchone()[0]
        n_follows = con.execute("SELECT COUNT(*) FROM follows").fetchone()[0]
        n_post_likes = con.execute("SELECT COUNT(*) FROM post_likes").fetchone()[0]
        n_reply_likes = con.execute("SELECT COUNT(*) FROM reply_likes").fetchone()[0]
        n_impress = con.execute("SELECT COUNT(*) FROM impressions").fetchone()[0]
        avg_views = con.execute(
            "SELECT ROUND(AVG(COALESCE(view_count,0)),1) FROM posts WHERE COALESCE(hidden,0)=0"
        ).fetchone()[0]
        avg_likes = con.execute(
            "SELECT ROUND(AVG(COALESCE(like_count,0)),1) FROM posts WHERE COALESCE(hidden,0)=0"
        ).fetchone()[0]

    print("OK seeded community demo data")
    print(f"  accounts: {len(accounts)}  (password Demo1234)")
    for uid, name in accounts:
        u = local_auth.get_user_by_id(uid)
        print(f"    - {name} <{(u['email'] if u else '')}> id={uid}")
    print(
        f"  added: posts={len(post_ids)} replies={new_replies} follows={follow_n} "
        f"likes={like_n} reply_likes={reply_like_n} views={view_n} dms={dm_n}"
    )
    print(
        f"  totals: posts={n_posts} replies={n_replies} follows={n_follows} "
        f"post_likes={n_post_likes} reply_likes={n_reply_likes} impressions={n_impress}"
    )
    print(f"  avg: views={avg_views} likes={avg_likes}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
