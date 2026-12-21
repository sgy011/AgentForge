# -*- coding: utf-8 -*-
"""本地社区（SQLite）：发帖/回帖 + 一期双 Tab Feed（关注时间序 / 推荐热度×偏好×多样性）。"""
from __future__ import annotations

import math
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from config import (
    COMMUNITY_AUTHOR_GAP,
    COMMUNITY_CATEGORY_STREAK,
    COMMUNITY_FEED_ALGO,
    COMMUNITY_HOT_G,
    COMMUNITY_HOT_REFRESH_MINUTES,
    COMMUNITY_HOT_W_LIKE,
    COMMUNITY_HOT_W_PROJECT,
    COMMUNITY_HOT_W_REPLY,
    COMMUNITY_HOT_W_VIEW,
    COMMUNITY_IMPRESSION_HOURS,
    COMMUNITY_PREF_WEIGHT,
    COMMUNITY_RECALL_POOL,
    COMMUNITY_REPORT_HIDE_THRESHOLD,
    WORKSPACE,
)

COMMUNITY_DB = Path(WORKSPACE) / "community.db"
ATTACH_DIR = Path(WORKSPACE) / "community_attachments"

CATEGORIES = [
    "全部",
    "机器学习",
    "深度学习",
    "自然语言处理",
    "计算机视觉",
    "强化学习",
    "数据挖掘",
    "知识图谱",
    "语音识别",
    "推荐系统",
    "大模型与AIGC",
    "实训交流",
    "其他",
]


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    COMMUNITY_DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(COMMUNITY_DB), timeout=30)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db() -> None:
    ATTACH_DIR.mkdir(parents=True, exist_ok=True)
    with _conn() as con:
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS posts (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER,
              author TEXT NOT NULL,
              title TEXT NOT NULL,
              body TEXT NOT NULL,
              category TEXT NOT NULL DEFAULT '其他',
              post_type TEXT NOT NULL DEFAULT 'question',
              project_link TEXT,
              attachment_name TEXT,
              attachment_path TEXT,
              like_count INTEGER NOT NULL DEFAULT 0,
              view_count INTEGER NOT NULL DEFAULT 0,
              hot_score REAL NOT NULL DEFAULT 0,
              hidden INTEGER NOT NULL DEFAULT 0,
              created_at INTEGER NOT NULL
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS replies (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              post_id INTEGER NOT NULL,
              user_id INTEGER,
              author TEXT NOT NULL,
              body TEXT NOT NULL,
              created_at INTEGER NOT NULL,
              FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE
            )
            """
        )
        rcols = {r[1] for r in con.execute("PRAGMA table_info(replies)").fetchall()}
        for col, decl in (
            ("parent_id", "INTEGER"),
            ("like_count", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in rcols:
                con.execute(f"ALTER TABLE replies ADD COLUMN {col} {decl}")
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_replies_post ON replies(post_id, id)"
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS reply_likes (
              user_id INTEGER NOT NULL,
              reply_id INTEGER NOT NULL,
              created_at INTEGER NOT NULL,
              PRIMARY KEY (user_id, reply_id)
            )
            """
        )
        cols = {r[1] for r in con.execute("PRAGMA table_info(posts)").fetchall()}
        for col, decl in (
            ("category", "TEXT NOT NULL DEFAULT '其他'"),
            ("post_type", "TEXT NOT NULL DEFAULT 'question'"),
            ("project_link", "TEXT"),
            ("attachment_name", "TEXT"),
            ("attachment_path", "TEXT"),
            ("like_count", "INTEGER NOT NULL DEFAULT 0"),
            ("view_count", "INTEGER NOT NULL DEFAULT 0"),
            ("hot_score", "REAL NOT NULL DEFAULT 0"),
            ("hidden", "INTEGER NOT NULL DEFAULT 0"),
        ):
            if col not in cols:
                con.execute(f"ALTER TABLE posts ADD COLUMN {col} {decl}")

        con.execute(
            """
            CREATE TABLE IF NOT EXISTS follows (
              follower_id INTEGER NOT NULL,
              followee_id INTEGER NOT NULL,
              created_at INTEGER NOT NULL,
              PRIMARY KEY (follower_id, followee_id)
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS post_likes (
              user_id INTEGER NOT NULL,
              post_id INTEGER NOT NULL,
              created_at INTEGER NOT NULL,
              PRIMARY KEY (user_id, post_id)
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS post_stats (
              post_id INTEGER PRIMARY KEY,
              view_count INTEGER NOT NULL DEFAULT 0,
              like_count INTEGER NOT NULL DEFAULT 0,
              reply_count INTEGER NOT NULL DEFAULT 0,
              collect_count INTEGER NOT NULL DEFAULT 0,
              hot_score REAL NOT NULL DEFAULT 0,
              updated_at INTEGER NOT NULL
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS user_category_pref (
              user_id INTEGER NOT NULL,
              category TEXT NOT NULL,
              score REAL NOT NULL DEFAULT 0,
              updated_at INTEGER NOT NULL,
              PRIMARY KEY (user_id, category)
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS impressions (
              user_id INTEGER NOT NULL,
              post_id INTEGER NOT NULL,
              tab TEXT NOT NULL,
              created_at INTEGER NOT NULL
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_impressions_user_time "
            "ON impressions(user_id, created_at)"
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_posts_created ON posts(created_at DESC)"
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS notifications (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER NOT NULL,
              kind TEXT NOT NULL,
              actor_id INTEGER,
              actor_name TEXT,
              post_id INTEGER,
              body TEXT NOT NULL,
              is_read INTEGER NOT NULL DEFAULT 0,
              created_at INTEGER NOT NULL
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_notif_user "
            "ON notifications(user_id, is_read, created_at DESC)"
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS reports (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              reporter_id INTEGER NOT NULL,
              post_id INTEGER NOT NULL,
              reason TEXT NOT NULL DEFAULT '',
              created_at INTEGER NOT NULL,
              UNIQUE(reporter_id, post_id)
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS community_meta (
              key TEXT PRIMARY KEY,
              value TEXT NOT NULL,
              updated_at INTEGER NOT NULL
            )
            """
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              user_id INTEGER,
              post_id INTEGER,
              event_type TEXT NOT NULL,
              tab TEXT,
              extra TEXT,
              created_at INTEGER NOT NULL
            )
            """
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_user_time "
            "ON events(user_id, created_at DESC)"
        )
        con.execute(
            "CREATE INDEX IF NOT EXISTS idx_events_post_type "
            "ON events(post_id, event_type, created_at DESC)"
        )
        con.execute(
            """
            CREATE TABLE IF NOT EXISTS user_not_interested (
              user_id INTEGER NOT NULL,
              post_id INTEGER NOT NULL,
              created_at INTEGER NOT NULL,
              PRIMARY KEY (user_id, post_id)
            )
            """
        )


def _now() -> int:
    return int(time.time())


def record_event(
    *,
    user_id: Optional[int],
    post_id: Optional[int],
    event_type: str,
    tab: str = "",
    extra: str = "",
) -> None:
    """行为埋点；失败静默。"""
    et = (event_type or "").strip()[:32]
    if not et:
        return
    try:
        with _conn() as con:
            con.execute(
                """
                INSERT INTO events (user_id, post_id, event_type, tab, extra, created_at)
                VALUES (?,?,?,?,?,?)
                """,
                (
                    int(user_id) if user_id is not None else None,
                    int(post_id) if post_id is not None else None,
                    et,
                    (tab or "")[:32],
                    (extra or "")[:200],
                    _now(),
                ),
            )
    except Exception:
        pass


def _ensure_stats(con: sqlite3.Connection, post_id: int) -> None:
    ts = _now()
    con.execute(
        """
        INSERT OR IGNORE INTO post_stats
          (post_id, view_count, like_count, reply_count, collect_count, hot_score, updated_at)
        VALUES (?, 0, 0, 0, 0, 0, ?)
        """,
        (int(post_id), ts),
    )


def _sync_reply_count(con: sqlite3.Connection, post_id: int) -> int:
    _ensure_stats(con, post_id)
    n = int(
        con.execute(
            "SELECT COUNT(*) FROM replies WHERE post_id=?", (int(post_id),)
        ).fetchone()[0]
    )
    con.execute(
        "UPDATE post_stats SET reply_count=?, updated_at=? WHERE post_id=?",
        (n, _now(), int(post_id)),
    )
    return n


def _compute_hot(
    *,
    like_count: int,
    reply_count: int,
    view_count: int,
    is_project: bool,
    created_at: int,
) -> float:
    age_h = max(0.0, (_now() - int(created_at or _now())) / 3600.0)
    numer = math.log1p(
        COMMUNITY_HOT_W_LIKE * max(0, like_count)
        + COMMUNITY_HOT_W_REPLY * max(0, reply_count)
        + COMMUNITY_HOT_W_VIEW * max(0, view_count)
        + COMMUNITY_HOT_W_PROJECT * (1.0 if is_project else 0.0)
    )
    return float(numer / ((age_h + 2.0) ** COMMUNITY_HOT_G))


def _refresh_hot(con: sqlite3.Connection, post_id: int) -> float:
    _ensure_stats(con, post_id)
    row = con.execute(
        """
        SELECT p.created_at, p.post_type, p.project_link, p.attachment_name,
               COALESCE(p.like_count, 0) AS like_count,
               COALESCE(p.view_count, 0) AS view_count,
               (SELECT COUNT(*) FROM replies r WHERE r.post_id=p.id) AS reply_count
        FROM posts p WHERE p.id=?
        """,
        (int(post_id),),
    ).fetchone()
    if not row:
        return 0.0
    is_project = (
        (row["post_type"] or "") == "project"
        or bool(row["project_link"])
        or bool(row["attachment_name"])
    )
    hot = _compute_hot(
        like_count=int(row["like_count"] or 0),
        reply_count=int(row["reply_count"] or 0),
        view_count=int(row["view_count"] or 0),
        is_project=is_project,
        created_at=int(row["created_at"] or _now()),
    )
    ts = _now()
    con.execute(
        "UPDATE posts SET hot_score=? WHERE id=?",
        (hot, int(post_id)),
    )
    con.execute(
        "UPDATE post_stats SET hot_score=?, reply_count=?, like_count=?, "
        "view_count=?, updated_at=? WHERE post_id=?",
        (
            hot,
            int(row["reply_count"] or 0),
            int(row["like_count"] or 0),
            int(row["view_count"] or 0),
            ts,
            int(post_id),
        ),
    )
    return hot


def bump_category_pref(user_id: Optional[int], category: str, delta: float) -> None:
    if not user_id or delta == 0:
        return
    cat = (category or "其他").strip() or "其他"
    if cat == "全部":
        return
    with _conn() as con:
        ts = _now()
        con.execute(
            """
            INSERT INTO user_category_pref (user_id, category, score, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, category) DO UPDATE SET
              score = user_category_pref.score + excluded.score,
              updated_at = excluded.updated_at
            """,
            (int(user_id), cat, float(delta), ts),
        )


def get_category_prefs(user_id: Optional[int]) -> Dict[str, float]:
    if not user_id:
        return {}
    with _conn() as con:
        rows = con.execute(
            "SELECT category, score FROM user_category_pref WHERE user_id=?",
            (int(user_id),),
        ).fetchall()
    raw = {str(r["category"]): float(r["score"] or 0) for r in rows}
    if not raw:
        return {}
    mx = max(raw.values()) or 1.0
    return {k: max(0.0, v / mx) for k, v in raw.items()}


def create_post(
    *,
    user_id: Optional[int],
    author: str,
    title: str,
    body: str,
    category: str = "其他",
    post_type: str = "question",
    project_link: str = "",
    attachment_name: str = "",
    attachment_path: str = "",
) -> int:
    title = (title or "").strip()
    body = (body or "").strip()
    author = (author or "").strip() or "匿名"
    category = (category or "其他").strip() or "其他"
    if category == "全部":
        category = "其他"
    post_type = (post_type or "question").strip().lower()
    if post_type not in ("question", "project"):
        post_type = "question"
    project_link = (project_link or "").strip()
    attachment_name = (attachment_name or "").strip()
    attachment_path = (attachment_path or "").strip()
    if not title:
        raise ValueError("请填写标题")
    if not body:
        raise ValueError("请填写正文")
    if len(title) > 120:
        raise ValueError("标题过长")
    if len(body) > 50000:
        raise ValueError("正文过长")
    ts = _now()
    with _conn() as con:
        cur = con.execute(
            """
            INSERT INTO posts (
              user_id, author, title, body, category, post_type, project_link,
              attachment_name, attachment_path, like_count, view_count, hot_score,
              hidden, created_at
            ) VALUES (?,?,?,?,?,?,?,?,?,0,0,0,0,?)
            """,
            (
                int(user_id) if user_id else None,
                author,
                title,
                body,
                category,
                post_type,
                project_link or None,
                attachment_name or None,
                attachment_path or None,
                ts,
            ),
        )
        pid = int(cur.lastrowid)
        _ensure_stats(con, pid)
        _refresh_hot(con, pid)
        return pid


def list_posts(
    *,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
    keyword: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
    viewer_id: Optional[int] = None,
) -> Tuple[List[Dict[str, Any]], int]:
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 20), 50))
    where: List[str] = ["COALESCE(p.hidden,0)=0"]
    params: List[Any] = []
    if category and category not in ("", "全部"):
        where.append("p.category=?")
        params.append(category)
    if post_type and post_type not in ("", "all", "全部"):
        where.append("p.post_type=?")
        params.append(post_type)
    if keyword and keyword.strip():
        where.append("(p.title LIKE ? OR p.body LIKE ?)")
        kw = f"%{keyword.strip()}%"
        params.extend([kw, kw])
    where_sql = " WHERE " + " AND ".join(where)
    with _conn() as con:
        total = int(
            con.execute(f"SELECT COUNT(*) FROM posts p{where_sql}", params).fetchone()[0]
        )
        sql = (
            "SELECT p.*, (SELECT COUNT(*) FROM replies r WHERE r.post_id=p.id) AS reply_count "
            f"FROM posts p{where_sql} ORDER BY p.id DESC LIMIT ? OFFSET ?"
        )
        rows = con.execute(
            sql, params + [page_size, (page - 1) * page_size]
        ).fetchall()
    posts = [_post_row(r) for r in rows]
    _annotate_viewer(posts, viewer_id)
    return posts, total


def get_post(
    post_id: int,
    *,
    viewer_id: Optional[int] = None,
    record_view: bool = False,
) -> Optional[Dict[str, Any]]:
    with _conn() as con:
        r = con.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM replies r WHERE r.post_id=p.id) AS reply_count "
            "FROM posts p WHERE p.id=? AND COALESCE(p.hidden,0)=0",
            (int(post_id),),
        ).fetchone()
        if not r:
            return None
        post = _post_row(r)
        replies = con.execute(
            "SELECT id, user_id, author, body, created_at, "
            "COALESCE(parent_id, 0) AS parent_id, "
            "COALESCE(like_count, 0) AS like_count "
            "FROM replies WHERE post_id=? ORDER BY id ASC",
            (int(post_id),),
        ).fetchall()
        reply_list = [
            {
                "id": int(x["id"]),
                "user_id": x["user_id"],
                "author": x["author"] or "",
                "body": x["body"] or "",
                "created_at": int(x["created_at"] or 0),
                "parent_id": int(x["parent_id"] or 0) or None,
                "like_count": int(x["like_count"] or 0),
                "liked_by_me": False,
                "children": [],
            }
            for x in replies
        ]
        if viewer_id and reply_list:
            rids = [int(x["id"]) for x in reply_list]
            q = ",".join("?" * len(rids))
            liked_r = {
                int(row["reply_id"])
                for row in con.execute(
                    f"SELECT reply_id FROM reply_likes WHERE user_id=? AND reply_id IN ({q})",
                    [int(viewer_id)] + rids,
                )
            }
            for item in reply_list:
                item["liked_by_me"] = item["id"] in liked_r
        # 二级嵌套：子回复挂到顶层评论下
        by_id = {item["id"]: item for item in reply_list}
        roots: List[Dict[str, Any]] = []
        for item in reply_list:
            pid = item.get("parent_id")
            if pid and pid in by_id:
                parent = by_id[pid]
                # 若父级本身是子评，挂到其顶层祖先，保持两级
                while parent.get("parent_id") and parent["parent_id"] in by_id:
                    parent = by_id[parent["parent_id"]]
                item["parent_id"] = parent["id"]
                item["reply_to"] = by_id[pid].get("author") or ""
                parent["children"].append(item)
            else:
                item["parent_id"] = None
                roots.append(item)
        post["replies"] = roots
        post["reply_count"] = len(reply_list)
    if record_view and viewer_id:
        record_post_view(int(post_id), int(viewer_id))
        post["view_count"] = int(post.get("view_count") or 0) + 1
    _annotate_viewer([post], viewer_id)
    return post


def record_post_view(post_id: int, user_id: int) -> Dict[str, Any]:
    with _conn() as con:
        row = con.execute(
            "SELECT id, category FROM posts WHERE id=? AND COALESCE(hidden,0)=0",
            (int(post_id),),
        ).fetchone()
        if not row:
            raise ValueError("帖子不存在")
        _ensure_stats(con, post_id)
        con.execute(
            "UPDATE posts SET view_count = COALESCE(view_count,0) + 1 WHERE id=?",
            (int(post_id),),
        )
        con.execute(
            "UPDATE post_stats SET view_count = view_count + 1, updated_at=? WHERE post_id=?",
            (_now(), int(post_id)),
        )
        _refresh_hot(con, post_id)
        cat = row["category"] or "其他"
    bump_category_pref(user_id, cat, 1.0)
    record_event(user_id=user_id, post_id=post_id, event_type="view", tab="detail")
    return {"ok": True, "post_id": int(post_id)}


def add_reply(
    *,
    post_id: int,
    user_id: Optional[int],
    author: str,
    body: str,
    parent_id: Optional[int] = None,
) -> int:
    body = (body or "").strip()
    author = (author or "").strip() or "匿名"
    if not body:
        raise ValueError("请填写回复内容")
    if len(body) > 4000:
        raise ValueError("回复过长")
    owner_id = None
    title = ""
    parent_owner = None
    root_parent: Optional[int] = None
    with _conn() as con:
        exists = con.execute(
            "SELECT id, user_id, category, title FROM posts "
            "WHERE id=? AND COALESCE(hidden,0)=0",
            (int(post_id),),
        ).fetchone()
        if not exists:
            raise ValueError("帖子不存在")
        owner_id = exists["user_id"]
        title = (exists["title"] or "")[:40]
        if parent_id:
            prow = con.execute(
                "SELECT id, user_id, author, post_id, COALESCE(parent_id,0) AS parent_id "
                "FROM replies WHERE id=?",
                (int(parent_id),),
            ).fetchone()
            if not prow or int(prow["post_id"]) != int(post_id):
                raise ValueError("回复目标不存在")
            parent_owner = prow["user_id"]
            root_parent = int(prow["id"])
            if int(prow["parent_id"] or 0):
                root_parent = int(prow["parent_id"])
        cur = con.execute(
            "INSERT INTO replies (post_id, user_id, author, body, created_at, parent_id, like_count) "
            "VALUES (?,?,?,?,?,?,0)",
            (
                int(post_id),
                int(user_id) if user_id else None,
                author,
                body,
                _now(),
                int(root_parent) if root_parent else None,
            ),
        )
        rid = int(cur.lastrowid)
        _sync_reply_count(con, post_id)
        _refresh_hot(con, post_id)
        cat = exists["category"] or "其他"
    if user_id:
        bump_category_pref(user_id, cat, 3.0)
        record_event(user_id=user_id, post_id=post_id, event_type="reply")
    if (
        parent_owner is not None
        and (not user_id or int(parent_owner) != int(user_id))
    ):
        _notify(
            user_id=int(parent_owner),
            kind="comment_reply",
            actor_id=int(user_id) if user_id else None,
            actor_name=author,
            post_id=int(post_id),
            body=f"{author} 回复了你的评论",
        )
    elif owner_id is not None and (not user_id or int(owner_id) != int(user_id)):
        _notify(
            user_id=int(owner_id),
            kind="reply",
            actor_id=int(user_id) if user_id else None,
            actor_name=author,
            post_id=int(post_id),
            body=f"{author} 回复了你的帖子「{title}」",
        )
    return rid


def like_reply(user_id: int, reply_id: int) -> Dict[str, Any]:
    with _conn() as con:
        row = con.execute(
            "SELECT id, user_id, post_id, COALESCE(like_count,0) AS like_count "
            "FROM replies WHERE id=?",
            (int(reply_id),),
        ).fetchone()
        if not row:
            raise ValueError("评论不存在")
        cur = con.execute(
            "INSERT OR IGNORE INTO reply_likes (user_id, reply_id, created_at) VALUES (?,?,?)",
            (int(user_id), int(reply_id), _now()),
        )
        if cur.rowcount:
            con.execute(
                "UPDATE replies SET like_count = COALESCE(like_count,0) + 1 WHERE id=?",
                (int(reply_id),),
            )
            owner = row["user_id"]
            if owner is not None and int(owner) != int(user_id):
                actor_name = f"用户{user_id}"
                try:
                    an = con.execute(
                        "SELECT author FROM posts WHERE user_id=? ORDER BY id DESC LIMIT 1",
                        (int(user_id),),
                    ).fetchone()
                    if an and an["author"]:
                        actor_name = an["author"]
                except Exception:
                    pass
                _notify(
                    user_id=int(owner),
                    kind="reply_like",
                    actor_id=int(user_id),
                    actor_name=actor_name,
                    post_id=int(row["post_id"]),
                    body=f"{actor_name} 赞了你的评论",
                )
        like_count = int(
            con.execute(
                "SELECT COALESCE(like_count,0) FROM replies WHERE id=?", (int(reply_id),)
            ).fetchone()[0]
        )
    record_event(user_id=user_id, post_id=int(row["post_id"]), event_type="reply_like")
    return {"ok": True, "liked": True, "like_count": like_count}


def unlike_reply(user_id: int, reply_id: int) -> Dict[str, Any]:
    with _conn() as con:
        row = con.execute(
            "SELECT id, post_id FROM replies WHERE id=?", (int(reply_id),)
        ).fetchone()
        if not row:
            raise ValueError("评论不存在")
        cur = con.execute(
            "DELETE FROM reply_likes WHERE user_id=? AND reply_id=?",
            (int(user_id), int(reply_id)),
        )
        if cur.rowcount:
            con.execute(
                "UPDATE replies SET like_count = MAX(COALESCE(like_count,0) - 1, 0) WHERE id=?",
                (int(reply_id),),
            )
        like_count = int(
            con.execute(
                "SELECT COALESCE(like_count,0) FROM replies WHERE id=?", (int(reply_id),)
            ).fetchone()[0]
        )
    return {"ok": True, "liked": False, "like_count": like_count}


def delete_reply(reply_id: int, user_id: Optional[int]) -> bool:
    with _conn() as con:
        row = con.execute(
            "SELECT id, user_id, post_id FROM replies WHERE id=?",
            (int(reply_id),),
        ).fetchone()
        if not row:
            return False
        owner = row["user_id"]
        if user_id is not None and owner is not None and int(owner) != int(user_id):
            return False
        post_id = int(row["post_id"])
        kids = [
            int(r["id"])
            for r in con.execute(
                "SELECT id FROM replies WHERE parent_id=?", (int(reply_id),)
            )
        ]
        ids = [int(reply_id)] + kids
        q = ",".join("?" * len(ids))
        con.execute(f"DELETE FROM reply_likes WHERE reply_id IN ({q})", ids)
        con.execute(f"DELETE FROM replies WHERE id IN ({q})", ids)
        _sync_reply_count(con, post_id)
        _refresh_hot(con, post_id)
    return True


def delete_post(post_id: int, user_id: Optional[int]) -> bool:
    with _conn() as con:
        row = con.execute(
            "SELECT attachment_path, user_id FROM posts WHERE id=?",
            (int(post_id),),
        ).fetchone()
        if not row:
            return False
        owner = row["user_id"]
        if user_id is not None and owner is not None and int(owner) != int(user_id):
            return False
        path = (row["attachment_path"] or "").strip()
        rids = [
            int(r["id"])
            for r in con.execute(
                "SELECT id FROM replies WHERE post_id=?", (int(post_id),)
            )
        ]
        if rids:
            q = ",".join("?" * len(rids))
            con.execute(f"DELETE FROM reply_likes WHERE reply_id IN ({q})", rids)
        con.execute("DELETE FROM replies WHERE post_id=?", (int(post_id),))
        con.execute("DELETE FROM post_likes WHERE post_id=?", (int(post_id),))
        con.execute("DELETE FROM post_stats WHERE post_id=?", (int(post_id),))
        con.execute("DELETE FROM impressions WHERE post_id=?", (int(post_id),))
        con.execute("DELETE FROM posts WHERE id=?", (int(post_id),))
    if path:
        try:
            p = Path(path)
            if not p.is_absolute():
                p = ATTACH_DIR / p.name
            if p.is_file():
                p.unlink()
        except OSError:
            pass
    return True


def attachment_abs_path(post: Dict[str, Any]) -> Optional[Path]:
    rel = (post.get("attachment_path") or "").strip()
    if not rel:
        return None
    p = Path(rel)
    if not p.is_absolute():
        p = ATTACH_DIR / Path(rel).name
    return p if p.is_file() else None


# ---------------------------------------------------------------------------
# 关注 / 点赞
# ---------------------------------------------------------------------------


def follow_user(follower_id: int, followee_id: int) -> Dict[str, Any]:
    if int(follower_id) == int(followee_id):
        raise ValueError("不能关注自己")
    actor_name = ""
    added = False
    with _conn() as con:
        cur = con.execute(
            """
            INSERT OR IGNORE INTO follows (follower_id, followee_id, created_at)
            VALUES (?,?,?)
            """,
            (int(follower_id), int(followee_id), _now()),
        )
        added = cur.rowcount > 0
        row = con.execute(
            "SELECT author FROM posts WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (int(follower_id),),
        ).fetchone()
        actor_name = (row["author"] if row else "") or f"用户{follower_id}"
    if added:
        _notify(
            user_id=int(followee_id),
            kind="follow",
            actor_id=int(follower_id),
            actor_name=actor_name,
            post_id=None,
            body=f"{actor_name} 关注了你",
        )
    return {"ok": True, "following": True}


def unfollow_user(follower_id: int, followee_id: int) -> Dict[str, Any]:
    with _conn() as con:
        con.execute(
            "DELETE FROM follows WHERE follower_id=? AND followee_id=?",
            (int(follower_id), int(followee_id)),
        )
    return {"ok": True, "following": False}


def is_following(follower_id: Optional[int], followee_id: Optional[int]) -> bool:
    if not follower_id or not followee_id:
        return False
    with _conn() as con:
        r = con.execute(
            "SELECT 1 FROM follows WHERE follower_id=? AND followee_id=?",
            (int(follower_id), int(followee_id)),
        ).fetchone()
    return bool(r)


def list_my_follows(follower_id: int) -> List[Dict[str, Any]]:
    with _conn() as con:
        rows = con.execute(
            """
            SELECT f.followee_id AS user_id, f.created_at,
                   (SELECT p.author FROM posts p WHERE p.user_id=f.followee_id
                    ORDER BY p.id DESC LIMIT 1) AS author
            FROM follows f
            WHERE f.follower_id=?
            ORDER BY f.created_at DESC
            """,
            (int(follower_id),),
        ).fetchall()
    return [
        {
            "user_id": int(r["user_id"]),
            "author": r["author"] or f"用户{r['user_id']}",
            "created_at": int(r["created_at"] or 0),
        }
        for r in rows
    ]


def like_post(user_id: int, post_id: int) -> Dict[str, Any]:
    with _conn() as con:
        row = con.execute(
            "SELECT id, user_id, category, like_count, title FROM posts "
            "WHERE id=? AND COALESCE(hidden,0)=0",
            (int(post_id),),
        ).fetchone()
        if not row:
            raise ValueError("帖子不存在")
        cur = con.execute(
            "INSERT OR IGNORE INTO post_likes (user_id, post_id, created_at) VALUES (?,?,?)",
            (int(user_id), int(post_id), _now()),
        )
        added = cur.rowcount > 0
        owner_id = row["user_id"]
        title = (row["title"] or "")[:40]
        cat = row["category"] or "其他"
        if added:
            con.execute(
                "UPDATE posts SET like_count = COALESCE(like_count,0) + 1 WHERE id=?",
                (int(post_id),),
            )
            _ensure_stats(con, post_id)
            con.execute(
                "UPDATE post_stats SET like_count = like_count + 1, updated_at=? WHERE post_id=?",
                (_now(), int(post_id)),
            )
            _refresh_hot(con, post_id)
        like_count = int(
            con.execute(
                "SELECT COALESCE(like_count,0) FROM posts WHERE id=?", (int(post_id),)
            ).fetchone()[0]
        )
        actor_row = con.execute(
            "SELECT author FROM posts WHERE user_id=? ORDER BY id DESC LIMIT 1",
            (int(user_id),),
        ).fetchone()
        actor_name = (actor_row["author"] if actor_row else "") or f"用户{user_id}"
    if added:
        bump_category_pref(user_id, cat, 2.0)
        if owner_id is not None and int(owner_id) != int(user_id):
            _notify(
                user_id=int(owner_id),
                kind="like",
                actor_id=int(user_id),
                actor_name=actor_name,
                post_id=int(post_id),
                body=f"{actor_name} 赞了你的帖子「{title}」",
            )
        record_event(user_id=user_id, post_id=post_id, event_type="like")
    return {"ok": True, "liked": True, "like_count": like_count}


def unlike_post(user_id: int, post_id: int) -> Dict[str, Any]:
    with _conn() as con:
        cur = con.execute(
            "DELETE FROM post_likes WHERE user_id=? AND post_id=?",
            (int(user_id), int(post_id)),
        )
        if cur.rowcount > 0:
            con.execute(
                "UPDATE posts SET like_count = MAX(COALESCE(like_count,0) - 1, 0) WHERE id=?",
                (int(post_id),),
            )
            _ensure_stats(con, post_id)
            con.execute(
                "UPDATE post_stats SET like_count = MAX(like_count - 1, 0), updated_at=? WHERE post_id=?",
                (_now(), int(post_id)),
            )
            _refresh_hot(con, post_id)
        like_count = int(
            con.execute(
                "SELECT COALESCE(like_count,0) FROM posts WHERE id=?", (int(post_id),)
            ).fetchone()[0]
        )
    return {"ok": True, "liked": False, "like_count": like_count}


def _annotate_viewer(posts: List[Dict[str, Any]], viewer_id: Optional[int]) -> None:
    if not posts:
        return
    if not viewer_id:
        for p in posts:
            p["liked_by_me"] = False
            p["following_author"] = False
        return
    ids = [int(p["id"]) for p in posts]
    author_ids = [int(p["user_id"]) for p in posts if p.get("user_id") is not None]
    liked: set = set()
    following: set = set()
    with _conn() as con:
        if ids:
            q = ",".join("?" * len(ids))
            for r in con.execute(
                f"SELECT post_id FROM post_likes WHERE user_id=? AND post_id IN ({q})",
                [int(viewer_id)] + ids,
            ):
                liked.add(int(r["post_id"]))
        if author_ids:
            q = ",".join("?" * len(author_ids))
            for r in con.execute(
                f"SELECT followee_id FROM follows WHERE follower_id=? AND followee_id IN ({q})",
                [int(viewer_id)] + author_ids,
            ):
                following.add(int(r["followee_id"]))
    for p in posts:
        p["liked_by_me"] = int(p["id"]) in liked
        uid = p.get("user_id")
        p["following_author"] = bool(uid is not None and int(uid) in following)


# ---------------------------------------------------------------------------
# Feed
# ---------------------------------------------------------------------------


def _recent_impressed(user_id: Optional[int], hours: int) -> set:
    if not user_id:
        return set()
    since = _now() - max(1, hours) * 3600
    with _conn() as con:
        rows = con.execute(
            "SELECT DISTINCT post_id FROM impressions "
            "WHERE user_id=? AND tab='recommend' AND created_at>=?",
            (int(user_id), since),
        ).fetchall()
    return {int(r["post_id"]) for r in rows}


def _record_impressions(user_id: Optional[int], tab: str, post_ids: List[int]) -> None:
    """写入曝光；同一用户+帖+tab 在去重窗口内不重复插入。"""
    if not user_id or not post_ids:
        return
    ts = _now()
    since = ts - max(1, COMMUNITY_IMPRESSION_HOURS) * 3600
    with _conn() as con:
        for pid in post_ids:
            exists = con.execute(
                "SELECT 1 FROM impressions "
                "WHERE user_id=? AND post_id=? AND tab=? AND created_at>=? LIMIT 1",
                (int(user_id), int(pid), tab, since),
            ).fetchone()
            if exists:
                continue
            con.execute(
                "INSERT INTO impressions (user_id, post_id, tab, created_at) VALUES (?,?,?,?)",
                (int(user_id), int(pid), tab, ts),
            )
            con.execute(
                """
                INSERT INTO events (user_id, post_id, event_type, tab, extra, created_at)
                VALUES (?,?,?,?,?,?)
                """,
                (int(user_id), int(pid), "impress", (tab or "")[:32], "", ts),
            )


def _diversify(
    candidates: List[Dict[str, Any]],
    *,
    limit: int,
    impressed: set,
) -> List[Dict[str, Any]]:
    author_gap = max(1, COMMUNITY_AUTHOR_GAP)
    cat_streak_max = max(1, COMMUNITY_CATEGORY_STREAK)
    primary = [c for c in candidates if int(c["id"]) not in impressed]
    secondary = [c for c in candidates if int(c["id"]) in impressed]
    ordered = primary + secondary
    out: List[Dict[str, Any]] = []
    recent_authors: List[Any] = []
    cat_streak = 0
    last_cat = None

    def try_take(item: Dict[str, Any]) -> bool:
        nonlocal cat_streak, last_cat
        author = item.get("user_id")
        if author is not None and author in recent_authors[-author_gap:]:
            return False
        cat = item.get("category") or "其他"
        if cat == last_cat and cat_streak >= cat_streak_max:
            return False
        out.append(item)
        if author is not None:
            recent_authors.append(author)
        if cat == last_cat:
            cat_streak += 1
        else:
            last_cat = cat
            cat_streak = 1
        return True

    pending = list(ordered)
    while pending and len(out) < limit:
        progressed = False
        for i, item in enumerate(pending):
            if try_take(item):
                pending.pop(i)
                progressed = True
                break
        if not progressed:
            # 放宽约束：直接取剩余
            out.extend(pending[: limit - len(out)])
            break
    return out[:limit]


def feed_following(
    *,
    user_id: int,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 20), 50))
    with _conn() as con:
        n_follow = int(
            con.execute(
                "SELECT COUNT(*) FROM follows WHERE follower_id=?",
                (int(user_id),),
            ).fetchone()[0]
        )
        if n_follow <= 0:
            return {
                "posts": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
                "tab": "following",
                "algo": "time_following",
                "empty_reason": "no_follows",
            }
        where = [
            "COALESCE(p.hidden,0)=0",
            "EXISTS (SELECT 1 FROM follows f WHERE f.follower_id=? AND f.followee_id=p.user_id)",
        ]
        params: List[Any] = [int(user_id)]
        if category and category not in ("", "全部"):
            where.append("p.category=?")
            params.append(category)
        if post_type and post_type not in ("", "all", "全部"):
            where.append("p.post_type=?")
            params.append(post_type)
        where_sql = " WHERE " + " AND ".join(where)
        total = int(
            con.execute(f"SELECT COUNT(*) FROM posts p{where_sql}", params).fetchone()[0]
        )
        rows = con.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM replies r WHERE r.post_id=p.id) AS reply_count "
            f"FROM posts p{where_sql} ORDER BY p.created_at DESC LIMIT ? OFFSET ?",
            params + [page_size, (page - 1) * page_size],
        ).fetchall()
    posts = [_post_row(r) for r in rows]
    _annotate_viewer(posts, user_id)
    _record_impressions(user_id, "following", [int(p["id"]) for p in posts])
    return {
        "posts": posts,
        "total": total,
        "page": page,
        "page_size": page_size,
        "tab": "following",
        "algo": "time_following",
        "empty_reason": "no_posts" if total == 0 else "",
    }


def feed_recommend(
    *,
    user_id: Optional[int] = None,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    algo = (COMMUNITY_FEED_ALGO or "recall_rank_v1").strip().lower()
    if algo in ("hot_pref_v1", "v1", "legacy"):
        return _feed_recommend_v1(
            user_id=user_id,
            category=category,
            post_type=post_type,
            page=page,
            page_size=page_size,
        )
    return _feed_recommend_v3(
        user_id=user_id,
        category=category,
        post_type=post_type,
        page=page,
        page_size=page_size,
    )


def _feed_recommend_v1(
    *,
    user_id: Optional[int] = None,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 20), 50))
    pool = max(page_size * page + COMMUNITY_RECALL_POOL, COMMUNITY_RECALL_POOL)
    prefs = get_category_prefs(user_id)
    alpha = max(0.0, min(1.0, COMMUNITY_PREF_WEIGHT))
    impressed = _recent_impressed(user_id, COMMUNITY_IMPRESSION_HOURS)

    where = ["COALESCE(p.hidden,0)=0"]
    params: List[Any] = []
    if category and category not in ("", "全部"):
        where.append("p.category=?")
        params.append(category)
    if post_type and post_type not in ("", "all", "全部"):
        where.append("p.post_type=?")
        params.append(post_type)
    where_sql = " WHERE " + " AND ".join(where)

    with _conn() as con:
        total = int(
            con.execute(f"SELECT COUNT(*) FROM posts p{where_sql}", params).fetchone()[0]
        )
        rows = con.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM replies r WHERE r.post_id=p.id) AS reply_count "
            f"FROM posts p{where_sql} ORDER BY p.id DESC LIMIT ?",
            params + [pool],
        ).fetchall()

    candidates: List[Dict[str, Any]] = []
    for r in rows:
        post = _post_row(r)
        is_project = (
            post.get("post_type") == "project"
            or bool(post.get("project_link"))
            or bool(post.get("attachment_name"))
        )
        hot = _compute_hot(
            like_count=int(post.get("like_count") or 0),
            reply_count=int(post.get("reply_count") or 0),
            view_count=int(post.get("view_count") or 0),
            is_project=is_project,
            created_at=int(post.get("created_at") or _now()),
        )
        pref = float(prefs.get(post.get("category") or "其他", 0.0))
        score = hot * (1.0 - alpha + alpha * pref)
        post["hot_score"] = round(hot, 6)
        post["feed_score"] = round(score, 6)
        candidates.append(post)

    candidates.sort(key=lambda x: (-float(x.get("feed_score") or 0), -int(x["id"])))
    need = page * page_size
    diversified = _diversify(candidates, limit=need, impressed=impressed)
    start = (page - 1) * page_size
    page_posts = diversified[start : start + page_size]
    _annotate_viewer(page_posts, user_id)
    _record_impressions(user_id, "recommend", [int(p["id"]) for p in page_posts])
    return {
        "posts": page_posts,
        "total": total,
        "page": page,
        "page_size": page_size,
        "tab": "recommend",
        "algo": "hot_pref_v1",
        "empty_reason": "no_posts" if total == 0 else "",
    }


def _feed_recommend_v3(
    *,
    user_id: Optional[int] = None,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    """三期：多路召回 → 特征精排 → 多样性。"""
    from services import community_feed_v3 as v3

    page = max(1, int(page or 1))
    page_size = max(1, min(int(page_size or 20), 50))
    prefs = get_category_prefs(user_id)
    impressed = _recent_impressed(user_id, COMMUNITY_IMPRESSION_HOURS)
    model = v3.load_ranker()

    with _conn() as con:
        where = ["COALESCE(p.hidden,0)=0"]
        params: List[Any] = []
        if category and category not in ("", "全部"):
            where.append("p.category=?")
            params.append(category)
        if post_type and post_type not in ("", "all", "全部"):
            where.append("p.post_type=?")
            params.append(post_type)
        where_sql = " WHERE " + " AND ".join(where)
        total = int(
            con.execute(f"SELECT COUNT(*) FROM posts p{where_sql}", params).fetchone()[0]
        )

        ids, sources = v3.multi_recall(
            con,
            user_id=int(user_id) if user_id else None,
            prefs=prefs,
            category=category,
            post_type=post_type,
        )
        # 过滤「不感兴趣」
        ctx = v3.user_context(con, user_id)
        neg: set = ctx.get("not_interested") or set()
        ids = [i for i in ids if i not in neg] or ids

        if not ids:
            return {
                "posts": [],
                "total": total,
                "page": page,
                "page_size": page_size,
                "tab": "recommend",
                "algo": "recall_rank_v1",
                "empty_reason": "no_posts" if total == 0 else "",
                "recall_channels": {},
            }

        ph = ",".join("?" * len(ids))
        rows = con.execute(
            "SELECT p.*, (SELECT COUNT(*) FROM replies r WHERE r.post_id=p.id) AS reply_count "
            f"FROM posts p WHERE p.id IN ({ph}) AND COALESCE(p.hidden,0)=0",
            ids,
        ).fetchall()
        by_id = {int(r["id"]): r for r in rows}
        author_ids = [by_id[i]["user_id"] for i in ids if i in by_id]
        fans = v3.author_fan_counts(con, author_ids)

    candidates: List[Dict[str, Any]] = []
    channel_hits: Dict[str, int] = {"hot": 0, "pref": 0, "cf": 0, "follow_ext": 0}
    for pid in ids:
        row = by_id.get(pid)
        if not row:
            continue
        post = _post_row(row)
        src = sources.get(pid) or set()
        for s in src:
            channel_hits[s] = channel_hits.get(s, 0) + 1
        is_project = (
            post.get("post_type") == "project"
            or bool(post.get("project_link"))
            or bool(post.get("attachment_name"))
        )
        hot = float(post.get("hot_score") or 0) or _compute_hot(
            like_count=int(post.get("like_count") or 0),
            reply_count=int(post.get("reply_count") or 0),
            view_count=int(post.get("view_count") or 0),
            is_project=is_project,
            created_at=int(post.get("created_at") or _now()),
        )
        post["hot_score"] = round(hot, 6)
        author = post.get("user_id")
        feats = v3.build_features(
            post,
            prefs=prefs,
            sources=src,
            author_fans=int(fans.get(int(author), 0)) if author is not None else 0,
            user_activity=float(ctx.get("activity") or 0),
            not_interested=False,
        )
        score = v3.score_features(feats, model)
        post["feed_score"] = round(float(score), 6)
        post["recall_sources"] = sorted(src)
        candidates.append(post)

    candidates.sort(key=lambda x: (-float(x.get("feed_score") or 0), -int(x["id"])))
    need = page * page_size
    diversified = _diversify(candidates, limit=need, impressed=impressed)
    start = (page - 1) * page_size
    page_posts = diversified[start : start + page_size]
    _annotate_viewer(page_posts, user_id)
    _record_impressions(user_id, "recommend", [int(p["id"]) for p in page_posts])
    algo_name = "recall_rank_v1"
    if model.get("type") == "lightgbm":
        algo_name = "recall_lgbm_v1"
    elif model.get("version"):
        algo_name = f"recall_rank_v1:{model.get('version')}"
    return {
        "posts": page_posts,
        "total": total,
        "page": page,
        "page_size": page_size,
        "tab": "recommend",
        "algo": algo_name,
        "empty_reason": "no_posts" if total == 0 else "",
        "recall_channels": channel_hits,
        "ranker": model.get("type") or "linear",
    }


def mark_not_interested(user_id: int, post_id: int) -> Dict[str, Any]:
    with _conn() as con:
        exists = con.execute(
            "SELECT id FROM posts WHERE id=?", (int(post_id),)
        ).fetchone()
        if not exists:
            raise ValueError("帖子不存在")
        con.execute(
            """
            INSERT OR IGNORE INTO user_not_interested (user_id, post_id, created_at)
            VALUES (?,?,?)
            """,
            (int(user_id), int(post_id), _now()),
        )
    record_event(
        user_id=user_id, post_id=post_id, event_type="not_interested", tab="recommend"
    )
    return {"ok": True, "not_interested": True, "post_id": int(post_id)}


def feed(
    *,
    tab: str,
    user_id: Optional[int] = None,
    category: Optional[str] = None,
    post_type: Optional[str] = None,
    page: int = 1,
    page_size: int = 20,
) -> Dict[str, Any]:
    t = (tab or "recommend").strip().lower()
    if t in ("following", "follow", "关注"):
        if not user_id:
            return {
                "posts": [],
                "total": 0,
                "page": page,
                "page_size": page_size,
                "tab": "following",
                "algo": "time_following",
                "empty_reason": "login_required",
            }
        return feed_following(
            user_id=int(user_id),
            category=category,
            post_type=post_type,
            page=page,
            page_size=page_size,
        )
    return feed_recommend(
        user_id=int(user_id) if user_id else None,
        category=category,
        post_type=post_type,
        page=page,
        page_size=page_size,
    )


def suggest_authors(*, limit: int = 6) -> List[Dict[str, Any]]:
    """未关注时的活跃作者推荐（按近帖数）。"""
    with _conn() as con:
        rows = con.execute(
            """
            SELECT user_id, author, COUNT(*) AS post_count, MAX(created_at) AS last_at
            FROM posts
            WHERE user_id IS NOT NULL AND COALESCE(hidden,0)=0
            GROUP BY user_id
            ORDER BY post_count DESC, last_at DESC
            LIMIT ?
            """,
            (max(1, min(int(limit or 6), 20)),),
        ).fetchall()
    return [
        {
            "user_id": int(r["user_id"]),
            "author": r["author"] or f"用户{r['user_id']}",
            "post_count": int(r["post_count"] or 0),
        }
        for r in rows
    ]


def _post_row(r: sqlite3.Row) -> Dict[str, Any]:
    keys = r.keys()
    aname = (r["attachment_name"] if "attachment_name" in keys else None) or ""
    apath = (r["attachment_path"] if "attachment_path" in keys else None) or ""
    return {
        "id": int(r["id"]),
        "user_id": r["user_id"],
        "author": r["author"] or "",
        "username": r["author"] or "",
        "title": r["title"] or "",
        "body": r["body"] or "",
        "content": r["body"] or "",
        "category": (r["category"] if "category" in keys else None) or "其他",
        "post_type": (r["post_type"] if "post_type" in keys else None) or "question",
        "project_link": (r["project_link"] if "project_link" in keys else None) or "",
        "attachment_name": aname,
        "attachment_path": apath,
        "has_attachment": bool(aname),
        "like_count": int(
            r["like_count"] if "like_count" in keys and r["like_count"] is not None else 0
        ),
        "view_count": int(
            r["view_count"] if "view_count" in keys and r["view_count"] is not None else 0
        ),
        "hot_score": float(
            r["hot_score"] if "hot_score" in keys and r["hot_score"] is not None else 0
        ),
        "reply_count": int(
            r["reply_count"] if "reply_count" in keys and r["reply_count"] is not None else 0
        ),
        "created_at": int(r["created_at"] or 0),
        "liked_by_me": False,
        "following_author": False,
    }


# ---------------------------------------------------------------------------
# Sprint 2：通知 / 举报隐藏 / 热度定时刷新
# ---------------------------------------------------------------------------


def _notify(
    *,
    user_id: int,
    kind: str,
    actor_id: Optional[int],
    actor_name: str,
    post_id: Optional[int],
    body: str,
) -> None:
    """写入站内通知；失败静默（不阻断主流程）。"""
    try:
        with _conn() as con:
            con.execute(
                """
                INSERT INTO notifications
                  (user_id, kind, actor_id, actor_name, post_id, body, is_read, created_at)
                VALUES (?,?,?,?,?,?,0,?)
                """,
                (
                    int(user_id),
                    (kind or "info")[:32],
                    int(actor_id) if actor_id is not None else None,
                    (actor_name or "")[:64],
                    int(post_id) if post_id is not None else None,
                    (body or "")[:500],
                    _now(),
                ),
            )
    except Exception:
        pass


def list_notifications(
    user_id: int,
    *,
    unread_only: bool = False,
    limit: int = 30,
) -> Dict[str, Any]:
    lim = max(1, min(int(limit or 30), 100))
    with _conn() as con:
        if unread_only:
            rows = con.execute(
                "SELECT * FROM notifications WHERE user_id=? AND is_read=0 "
                "ORDER BY id DESC LIMIT ?",
                (int(user_id), lim),
            ).fetchall()
        else:
            rows = con.execute(
                "SELECT * FROM notifications WHERE user_id=? "
                "ORDER BY id DESC LIMIT ?",
                (int(user_id), lim),
            ).fetchall()
        unread = int(
            con.execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0",
                (int(user_id),),
            ).fetchone()[0]
        )
    items = [
        {
            "id": int(r["id"]),
            "kind": r["kind"] or "",
            "actor_id": r["actor_id"],
            "actor_name": r["actor_name"] or "",
            "post_id": r["post_id"],
            "body": r["body"] or "",
            "is_read": bool(r["is_read"]),
            "created_at": int(r["created_at"] or 0),
        }
        for r in rows
    ]
    return {"items": items, "unread": unread}


def mark_notifications_read(
    user_id: int,
    *,
    notification_ids: Optional[List[int]] = None,
    all_unread: bool = False,
) -> Dict[str, Any]:
    with _conn() as con:
        if all_unread:
            con.execute(
                "UPDATE notifications SET is_read=1 WHERE user_id=? AND is_read=0",
                (int(user_id),),
            )
        elif notification_ids:
            ids = [int(x) for x in notification_ids if x is not None]
            if ids:
                placeholders = ",".join("?" * len(ids))
                con.execute(
                    f"UPDATE notifications SET is_read=1 "
                    f"WHERE user_id=? AND id IN ({placeholders})",
                    (int(user_id), *ids),
                )
        unread = int(
            con.execute(
                "SELECT COUNT(*) FROM notifications WHERE user_id=? AND is_read=0",
                (int(user_id),),
            ).fetchone()[0]
        )
    return {"ok": True, "unread": unread}


def report_post(
    reporter_id: int,
    post_id: int,
    reason: str = "",
) -> Dict[str, Any]:
    reason = (reason or "").strip()[:200]
    with _conn() as con:
        row = con.execute(
            "SELECT id, user_id, hidden FROM posts WHERE id=?",
            (int(post_id),),
        ).fetchone()
        if not row:
            raise ValueError("帖子不存在")
        if row["user_id"] is not None and int(row["user_id"]) == int(reporter_id):
            raise ValueError("不能举报自己的帖子")
        if int(row["hidden"] or 0):
            return {"ok": True, "hidden": True, "report_count": 0, "already_hidden": True}
        cur = con.execute(
            """
            INSERT OR IGNORE INTO reports (reporter_id, post_id, reason, created_at)
            VALUES (?,?,?,?)
            """,
            (int(reporter_id), int(post_id), reason, _now()),
        )
        added = cur.rowcount > 0
        cnt = int(
            con.execute(
                "SELECT COUNT(*) FROM reports WHERE post_id=?",
                (int(post_id),),
            ).fetchone()[0]
        )
        hidden = False
        if cnt >= max(1, COMMUNITY_REPORT_HIDE_THRESHOLD):
            con.execute(
                "UPDATE posts SET hidden=1 WHERE id=?",
                (int(post_id),),
            )
            hidden = True
    return {
        "ok": True,
        "added": added,
        "report_count": cnt,
        "hidden": hidden,
        "threshold": COMMUNITY_REPORT_HIDE_THRESHOLD,
    }


def hide_post(post_id: int, *, admin: bool = False) -> Dict[str, Any]:
    """手动隐藏帖子（管理员/运营；二期先开放给作者本人以外的登录用户仅 report）。"""
    with _conn() as con:
        cur = con.execute(
            "UPDATE posts SET hidden=1 WHERE id=?",
            (int(post_id),),
        )
        if cur.rowcount <= 0:
            raise ValueError("帖子不存在")
    return {"ok": True, "hidden": True, "post_id": int(post_id)}


def refresh_all_hot(*, limit: int = 5000) -> Dict[str, Any]:
    """批量重算 hot_score，供定时任务调用。"""
    lim = max(1, min(int(limit or 5000), 20000))
    updated = 0
    with _conn() as con:
        rows = con.execute(
            """
            SELECT p.id, p.like_count, p.view_count, p.post_type, p.created_at,
                   COALESCE(s.reply_count, (
                     SELECT COUNT(*) FROM replies r WHERE r.post_id=p.id
                   )) AS reply_count
            FROM posts p
            LEFT JOIN post_stats s ON s.post_id=p.id
            WHERE COALESCE(p.hidden,0)=0
            ORDER BY p.id DESC
            LIMIT ?
            """,
            (lim,),
        ).fetchall()
        for r in rows:
            hot = _compute_hot(
                like_count=int(r["like_count"] or 0),
                reply_count=int(r["reply_count"] or 0),
                view_count=int(r["view_count"] or 0),
                is_project=(r["post_type"] or "") == "project",
                created_at=int(r["created_at"] or _now()),
            )
            con.execute(
                "UPDATE posts SET hot_score=? WHERE id=?",
                (hot, int(r["id"])),
            )
            _ensure_stats(con, int(r["id"]))
            con.execute(
                "UPDATE post_stats SET hot_score=?, updated_at=? WHERE post_id=?",
                (hot, _now(), int(r["id"])),
            )
            updated += 1
        con.execute(
            """
            INSERT INTO community_meta (key, value, updated_at)
            VALUES ('last_hot_refresh', ?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at
            """,
            (str(_now()), _now()),
        )
    return {
        "ok": True,
        "updated": updated,
        "interval_minutes": COMMUNITY_HOT_REFRESH_MINUTES,
    }


def last_hot_refresh_at() -> Optional[int]:
    with _conn() as con:
        row = con.execute(
            "SELECT value FROM community_meta WHERE key='last_hot_refresh'"
        ).fetchone()
    if not row:
        return None
    try:
        return int(row["value"])
    except (TypeError, ValueError):
        return None

