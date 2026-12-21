# -*- coding: utf-8 -*-
"""GitHub AI 精选项目 → AI 社区帖子种子。

两个子命令（同一脚本，本地/服务器各跑一半）：

  1) fetch（本地执行）：调用 GitHub Search API 抓取高星 AI 项目，
     生成 dist/github_ai_posts.json（含标题/正文/分类/链接/时间偏移）

     python scripts/seed_community_github.py fetch --total 100

  2) insert（服务器执行）：读取 JSON，去重后写入 community.db
     （作者用 demo 账号，post_type=project，跳过已存在的 project_link）

     python scripts/seed_community_github.py insert --input dist/github_ai_posts.json

幂等：以 project_link 为唯一键，重复执行不会产生重复帖。
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist" / "github_ai_posts.json"

# 主题 → 社区分类映射（覆盖社区 12 个正式分类中最贴切的一批）
TOPIC_QUERIES = [
    ("topic:llm", "大模型与AIGC"),
    ("topic:generative-ai", "大模型与AIGC"),
    ("topic:ai-agents", "大模型与AIGC"),
    ("topic:rag", "大模型与AIGC"),
    ("topic:diffusion", "大模型与AIGC"),
    ("topic:transformers", "深度学习"),
    ("topic:machine-learning", "机器学习"),
    ("topic:deep-learning", "深度学习"),
    ("topic:nlp", "自然语言处理"),
    ("topic:computer-vision", "计算机视觉"),
    ("topic:reinforcement-learning", "强化学习"),
    ("topic:recommendation-system", "推荐系统"),
    ("topic:speech-recognition", "语音识别"),
    ("topic:knowledge-graph", "知识图谱"),
]

BODY_TMPL = """**{name}** ⭐ {stars}（{lang}）

{description}

**亮点**：{note}

🔗 开源地址：{url}

欢迎大家 star 收藏，也欢迎在评论区交流使用心得～
"""


def _gh_api(url: str, retries: int = 3) -> dict:
    token = os.environ.get("GITHUB_TOKEN", "")
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "toolstack-seed",
        **({"Authorization": f"Bearer {token}"} if token else {}),
    })
    last_err = None
    for i in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:  # 网络抖动重试
            last_err = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"GitHub API 请求失败：{last_err}")


def _note_for(repo: dict, category: str) -> str:
    stars_k = repo["stargazers_count"] / 1000
    notes = {
        "大模型与AIGC": "大模型 / AIGC 方向的明星开源项目",
        "机器学习": "机器学习实战与工程化首选",
        "深度学习": "深度学习生态的核心组件",
        "自然语言处理": "NLP 任务 pipeline 的热门选择",
        "计算机视觉": "视觉方向的研究与落地利器",
        "强化学习": "强化学习环境的经典实现",
        "推荐系统": "推荐系统工业界参考实现",
        "语音识别": "语音方向的代表性开源成果",
        "知识图谱": "知识图谱构建与查询的实用工具",
    }
    return f"{notes.get(category, 'AI 社区高分开源项目')}，已获 {stars_k:.1f}k star"


def cmd_fetch(total: int) -> int:
    per_query = max(10, total // len(TOPIC_QUERIES) + 1)
    seen: dict[str, dict] = {}
    for topic, category in TOPIC_QUERIES:
        if len(seen) >= total:
            break
        url = ("https://api.github.com/search/repositories?q=" + topic
               + "+stars:>800&sort=stars&order=desc&per_page=" + str(per_query))
        try:
            items = _gh_api(url).get("items", [])
        except RuntimeError as e:
            print(f"⚠️ {topic} 抓取失败：{e}", file=sys.stderr)
            continue
        for r in items:
            if r["full_name"] in seen:
                continue
            # 过滤刷星/可疑仓库：星标异常（>150k 且无描述）或无描述
            if (r.get("stargazers_count", 0) > 150000 and not (r.get("description") or "").strip()):
                continue
            if not (r.get("description") or "").strip():
                continue
            seen[r["full_name"]] = {"repo": r, "category": category}
        time.sleep(3)  # 未认证 10 次/分钟限速
    if not seen:
        print("未抓到任何项目", file=sys.stderr)
        return 1

    picks = sorted(seen.values(), key=lambda x: -x["repo"]["stargazers_count"])[:total]
    rnd = random.Random(20261001)
    now = int(time.time())
    posts = []
    for p in picks:
        r = p["repo"]
        desc = (r.get("description") or "").strip() or "（暂无官方简介）"
        posts.append({
            "title": f"GitHub 精选｜{r['full_name']}（⭐{r['stargazers_count']}）",
            "body": BODY_TMPL.format(
                name=r["full_name"], stars=r["stargazers_count"],
                lang=r.get("language") or "多语言",
                description=desc, url=r["html_url"], note=_note_for(r, p["category"]),
            ),
            "category": p["category"],
            "project_link": r["html_url"],
            "created_at": now - rnd.randint(3600, 14 * 86400),
        })
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(posts, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"✅ 抓取 {len(posts)} 个项目 → {OUT}")
    return 0


def cmd_insert(input_path: str) -> int:
    posts = json.loads(Path(input_path).read_text(encoding="utf-8"))
    db = os.environ.get("AGENT_WORKSPACE", str(ROOT / "workspace")) + "/community.db"
    con = sqlite3.connect(db, timeout=30)
    con.row_factory = sqlite3.Row
    # 作者账号：优先 demo@qq.com
    u = con.execute("SELECT id, username FROM users WHERE email='demo@qq.com'").fetchone()
    if not u:
        u = con.execute("SELECT id, username FROM users ORDER BY id LIMIT 1").fetchone()
    if not u:
        print("社区库无用户，无法发帖", file=sys.stderr)
        return 1
    uid, author = u["id"], u["username"]
    inserted = skipped = 0
    for p in posts:
        exists = con.execute(
            "SELECT 1 FROM posts WHERE project_link=? OR title=?", 
            (p["project_link"], p["title"]),
        ).fetchone()
        if exists:
            skipped += 1
            continue
        con.execute(
            "INSERT INTO posts (user_id, author, title, body, category, post_type,"
            " project_link, created_at, like_count, view_count, hot_score, hidden)"
            " VALUES (?,?,?,?,?, 'project', ?, ?, ?, ?, ?, 0)",
            (uid, author, p["title"], p["body"], p["category"], p["project_link"],
             p["created_at"], 0, 0, 0.0),
        )
        inserted += 1
    con.commit()
    total = con.execute("SELECT COUNT(*) FROM posts WHERE post_type='project'").fetchone()[0]
    con.close()
    print(f"✅ 新增 {inserted} 帖，跳过重复 {skipped}；社区当前项目类帖子共 {total}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--total", type=int, default=100)
    i = sub.add_parser("insert")
    i.add_argument("--input", default=str(OUT))
    args = ap.parse_args()
    if args.cmd == "fetch":
        return cmd_fetch(args.total)
    return cmd_insert(args.input)


if __name__ == "__main__":
    sys.exit(main())
