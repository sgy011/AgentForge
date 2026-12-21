# -*- coding: utf-8 -*-
"""为《四大功能实现技术说明》生成流程图 / 架构图 PNG。"""
from __future__ import annotations

from pathlib import Path

import matplotlib.pyplot as plt
from matplotlib import rcParams
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch

OUT_DIR = Path(__file__).resolve().parents[1] / "docs" / "assets" / "four-features"

rcParams["font.sans-serif"] = ["Microsoft YaHei", "SimHei", "SimSun", "DejaVu Sans"]
rcParams["axes.unicode_minus"] = False
FONT = "Microsoft YaHei"

# 统一配色（避免紫系 AI 默认风）
C_BG = "#F7F5F1"
C_BOX = "#FFFFFF"
C_EDGE = "#2C363F"
C_ACCENT = "#1F6B5C"
C_ACCENT2 = "#C45C26"
C_SOFT = "#E6EEEB"
C_SOFT2 = "#F3E6DC"
C_TITLE = "#1A242C"
C_MUTED = "#5A6570"


def _setup(ax, w, h):
    ax.set_xlim(0, w)
    ax.set_ylim(0, h)
    ax.set_aspect("equal")
    ax.axis("off")
    ax.set_facecolor(C_BG)


def _box(ax, x, y, w, h, text, *, fill=C_BOX, edge=C_EDGE, lw=1.4, fs=9, weight="medium"):
    p = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle="round,pad=0.02,rounding_size=0.12",
        linewidth=lw,
        edgecolor=edge,
        facecolor=fill,
    )
    ax.add_patch(p)
    ax.text(
        x + w / 2,
        y + h / 2,
        text,
        ha="center",
        va="center",
        fontsize=fs,
        color=C_TITLE,
        fontweight=weight,
        wrap=True,
        family=FONT,
    )


def _arrow(ax, x1, y1, x2, y2, *, color=C_EDGE):
    arr = FancyArrowPatch(
        (x1, y1),
        (x2, y2),
        arrowstyle="-|>",
        mutation_scale=12,
        linewidth=1.2,
        color=color,
        shrinkA=2,
        shrinkB=2,
    )
    ax.add_patch(arr)


def _caption(ax, x, y, text, *, fs=8, color=C_MUTED):
    ax.text(
        x,
        y,
        text,
        ha="left",
        va="center",
        fontsize=fs,
        color=color,
        family=FONT,
    )


def _save(fig, name: str) -> Path:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    path = OUT_DIR / name
    fig.savefig(path, dpi=180, bbox_inches="tight", facecolor=C_BG, edgecolor="none")
    plt.close(fig)
    return path


def fig_overview() -> Path:
    fig, ax = plt.subplots(figsize=(10.5, 4.2))
    _setup(ax, 21, 8)
    ax.text(10.5, 7.4, "平台总览：四域与共用底座", ha="center", fontsize=13, color=C_TITLE,
            fontweight="bold", family=FONT)

    domains = [
        (0.6, 4.2, "专栏 AI Wiki\n共享语料 / 要闻排序"),
        (5.6, 4.2, "社区\n发帖互动 / 召回精排"),
        (10.6, 4.2, "智能体\n工具编排 / 沙箱交付"),
        (15.6, 4.2, "面试答辩\n会话追问 / 复盘导出"),
    ]
    for x, y, t in domains:
        _box(ax, x, y, 4.4, 2.0, t, fill=C_SOFT, edge=C_ACCENT, fs=10)

    _box(ax, 2.5, 1.0, 16, 2.2,
         "共用底座：FastAPI · 登录/CSRF · workspace/ · LLM / Cosight\n"
         "static/*.html  →  routers/*  →  services/*  →  workspace/*",
         fill=C_SOFT2, edge=C_ACCENT2, fs=9)

    for x in (2.8, 7.8, 12.8, 17.8):
        _arrow(ax, x, 4.2, x, 3.25, color=C_ACCENT2)

    return _save(fig, "00_overview.png")


def fig_wiki_flow() -> Path:
    fig, ax = plt.subplots(figsize=(10.5, 5.2))
    _setup(ax, 22, 11)
    ax.text(11, 10.4, "专栏 · 技术目标及流程", ha="center", fontsize=13, color=C_TITLE,
            fontweight="bold", family=FONT)

    steps = [
        (0.5, 7.6, "打开 /ai-wiki\n总览·树·正文·搜索"),
        (5.0, 7.6, "读 wiki/ Markdown\n(zsk 共享语料)"),
        (9.5, 7.6, "kb_schedule\n调度监测/同步"),
        (14.0, 7.6, "ai_kb_monitor\n入库+去重"),
        (18.0, 7.6, "对话 KB 命中\nSSE type=kb"),
    ]
    for i, (x, y, t) in enumerate(steps):
        _box(ax, x, y, 3.6, 1.8, t, fill=C_SOFT if i < 4 else C_SOFT2, fs=8.5)
        if i < len(steps) - 1:
            _arrow(ax, x + 3.6, y + 0.9, steps[i + 1][0], y + 0.9)

    _box(ax, 1.0, 4.2, 5.5, 2.2, "定时监测\nGitHub / arXiv / RSS / 日讯", fill=C_BOX, fs=9)
    _box(ax, 8.0, 4.2, 5.5, 2.2, "教材同步\n05 / 06 / 07 分区", fill=C_BOX, fs=9)
    _box(ax, 15.0, 4.2, 5.5, 2.2, "人工录入\nadmin_gate 管理端", fill=C_BOX, fs=9)
    _arrow(ax, 11.3, 7.6, 3.75, 6.45)
    _arrow(ax, 11.3, 7.6, 10.75, 6.45)
    _arrow(ax, 11.3, 7.6, 17.75, 6.45)

    _box(ax, 4.5, 1.0, 13, 2.0,
         "要闻个性化：fresh × content → + 兴趣 boost → daily-news\n"
         "（与对话侧 BM25/RRF 检索分流，勿混）",
         fill=C_SOFT2, edge=C_ACCENT2, fs=9)
    return _save(fig, "01_wiki_flow.png")


def fig_wiki_formula() -> Path:
    """专栏要闻推荐：算法公式说明图。"""
    fig, ax = plt.subplots(figsize=(10.5, 6.2))
    _setup(ax, 22, 13)
    ax.text(
        11,
        12.3,
        "专栏要闻推荐 · 算法公式说明",
        ha="center",
        fontsize=13,
        color=C_TITLE,
        fontweight="bold",
        family=FONT,
    )

    _box(ax, 0.5, 9.6, 10.2, 2.2,
         "① 时效分 fresh\n"
         "有发布时间：fresh = e^(-h/36)\n"
         "未知时间：fresh = 0.45",
         fill=C_SOFT, fs=9)
    _box(ax, 11.3, 9.6, 10.2, 2.2,
         "② 内容启发分 content∈[0,1]\n"
         "基数 0.25 + 标题/摘要/热度\n"
         "+ 权威源 + LLM 关键词，截断到 1",
         fill=C_SOFT, fs=9)

    _box(ax, 3.0, 7.0, 16.0, 1.8,
         "③ 基础分  score_base = 0.55·fresh + 0.45·content",
         fill=C_SOFT2, edge=C_ACCENT2, fs=10)
    _arrow(ax, 5.6, 9.6, 8.0, 8.85)
    _arrow(ax, 16.4, 9.6, 14.0, 8.85)

    _box(ax, 0.5, 4.2, 10.2, 2.2,
         "④ 兴趣向量 pref(c)\n"
         "社区类目 → 资讯类目映射\n"
         "pref = norm(0.7·me + 0.3·peers)",
         fill=C_BOX, fs=9)
    _box(ax, 11.3, 4.2, 10.2, 2.2,
         "⑤ 兴趣加成 boost≤0.85\n"
         "boost = min(0.85,\n"
         "  0.55·pref(cat)+Σ0.12·pref(c_i))",
         fill=C_BOX, fs=9)

    _box(ax, 2.5, 1.2, 17.0, 2.2,
         "⑥ 最终分  score = score_base + boost\n"
         "再按单源配额截断（默认每源先 8 条）→ /api/ai-wiki/daily-news\n"
         "实现：services/ai_news_rank.py · rank_for_user",
         fill=C_SOFT, edge=C_ACCENT, fs=9)
    _arrow(ax, 5.6, 4.2, 8.5, 3.45)
    _arrow(ax, 16.4, 4.2, 13.5, 3.45)
    return _save(fig, "01_wiki_formula.png")


def fig_wiki_arch() -> Path:
    fig, ax = plt.subplots(figsize=(10.5, 5.0))
    _setup(ax, 22, 10)
    ax.text(11, 9.4, "专栏 · 构建技术实现（分层）", ha="center", fontsize=13, color=C_TITLE,
            fontweight="bold", family=FONT)

    layers = [
        (0.8, 7.0, 20.4, 1.6, C_SOFT, "页面层  static/ai_wiki.html  ·  入口 /ai-wiki"),
        (0.8, 5.0, 20.4, 1.6, C_BOX, "服务层  ai_wiki_browse · engagement · subscriptions · translate · cap"),
        (0.8, 3.0, 20.4, 1.6, C_SOFT, "入库/检索  ai_kb_monitor · kb_schedule · kb_local_search · kb_tutor · learning"),
        (0.8, 1.0, 20.4, 1.6, C_SOFT2, "数据层  zsk/wiki/** · raw/ · wiki_subscriptions.db · learning.db · kb_chroma/"),
    ]
    for x, y, w, h, fill, t in layers:
        _box(ax, x, y, w, h, t, fill=fill, fs=9.5)
        if y > 1.5:
            _arrow(ax, 11, y, 11, y - 0.35)
    return _save(fig, "01_wiki_arch.png")


def fig_community_flow() -> Path:
    fig, ax = plt.subplots(figsize=(10.5, 5.4))
    _setup(ax, 22, 11)
    ax.text(11, 10.4, "社区 · 技术目标及流程", ha="center", fontsize=13, color=C_TITLE,
            fontweight="bold", family=FONT)

    _box(ax, 0.6, 7.5, 4.0, 1.9, "发帖+附件\n审核入库", fill=C_SOFT, fs=9)
    _box(ax, 5.4, 7.5, 4.0, 1.9, "互动\n赞/回/关/浏览", fill=C_SOFT, fs=9)
    _box(ax, 10.2, 7.5, 4.0, 1.9, "热度重算\nrefresh_all_hot", fill=C_SOFT, fs=9)
    _box(ax, 15.0, 7.5, 5.5, 1.9, "Feed\n关注 / 推荐", fill=C_SOFT2, edge=C_ACCENT2, fs=9)
    for x in (4.6, 9.4, 14.2):
        _arrow(ax, x, 8.45, x + 0.75, 8.45)

    _box(ax, 1.0, 4.2, 9.5, 2.4,
         "搜索路径（独立）\nFTS5 posts_fts → 失败回落 LIKE\n发帖/删帖同步索引",
         fill=C_BOX, fs=9)
    _box(ax, 11.5, 4.2, 9.0, 2.4,
         "推荐路径（两段式）\n多路召回 → 特征精排 → 过滤截断\nCOMMUNITY_FEED_ALGO",
         fill=C_BOX, fs=9)

    _box(ax, 3.5, 1.0, 15, 2.0,
         "旁路：私信 can_send_dm · 举报达阈值隐藏 · peer-review → learning.db",
         fill=C_SOFT, fs=9)
    return _save(fig, "02_community_flow.png")


def fig_community_formula() -> Path:
    """社区推荐：热度 + 精排公式说明图。"""
    fig, ax = plt.subplots(figsize=(10.5, 6.4))
    _setup(ax, 22, 13.2)
    ax.text(
        11,
        12.5,
        "社区推荐 · 算法公式说明",
        ha="center",
        fontsize=13,
        color=C_TITLE,
        fontweight="bold",
        family=FONT,
    )

    _box(ax, 0.5, 9.4, 21.0, 2.4,
         "① 热度分（召回与精排共用基础）\n"
         "hot = ln(1 + w_L·L + w_R·R + w_V·V + w_P·1_project) / (h+2)^γ\n"
         "默认：w_L=4, w_R=2, w_V=0.5, w_P=3, γ=1.35（COMMUNITY_HOT_*）",
         fill=C_SOFT, fs=9.5)

    _box(ax, 0.5, 6.4, 21.0, 2.2,
         "② 多路召回合并  →  候选池约 200\n"
         "hot / pref(Top-5) / item-CF / follow_ext · 每帖标记 src_*",
         fill=C_BOX, fs=9.5)
    _arrow(ax, 11, 9.4, 11, 8.65)

    _box(ax, 0.5, 3.6, 10.2, 2.2,
         "③ 兴趣特征\n"
         "x_pref = pref(cat)·(0.5+0.5α)\n"
         "α=COMMUNITY_PREF_WEIGHT(默认0.45)",
         fill=C_SOFT2, edge=C_ACCENT2, fs=9)
    _box(ax, 11.3, 3.6, 10.2, 2.2,
         "④ 精排线性分\n"
         "s(x)=b+Σ w_j·x_j\n"
         "可替换为 LGBM(x) / ranker.json",
         fill=C_SOFT2, edge=C_ACCENT2, fs=9)
    _arrow(ax, 11, 6.4, 5.6, 5.85)
    _arrow(ax, 11, 6.4, 16.4, 5.85)

    _box(ax, 2.0, 0.8, 18.0, 2.2,
         "⑤ 关键默认权重：hot_score=1.0 · pref_match=0.9 · src_cf=0.35 · not_interested=-3.0\n"
         "过滤隐藏/不感兴趣后按 s(x) 截断 → feed_recommend\n"
         "实现：local_community._compute_hot · community_feed_v3",
         fill=C_SOFT, edge=C_ACCENT, fs=9)
    _arrow(ax, 5.6, 3.6, 8.5, 3.05)
    _arrow(ax, 16.4, 3.6, 13.5, 3.05)
    return _save(fig, "02_community_formula.png")


def fig_community_arch() -> Path:
    fig, ax = plt.subplots(figsize=(10.5, 5.2))
    _setup(ax, 22, 10.5)
    ax.text(11, 9.9, "社区 · 构建技术实现（召回精排）", ha="center", fontsize=13, color=C_TITLE,
            fontweight="bold", family=FONT)

    _box(ax, 0.6, 7.2, 4.2, 1.8, "recall_hot\n热门窗口", fill=C_SOFT, fs=9)
    _box(ax, 5.4, 7.2, 4.2, 1.8, "recall_pref\n兴趣 Top-5", fill=C_SOFT, fs=9)
    _box(ax, 10.2, 7.2, 4.2, 1.8, "recall_item_cf\n协同扩展", fill=C_SOFT, fs=9)
    _box(ax, 15.0, 7.2, 5.5, 1.8, "recall_follow_ext\n关注外延", fill=C_SOFT, fs=9)

    _box(ax, 4.5, 4.4, 13, 1.8, "合并候选池（约 200）· 来源标记 src_*", fill=C_SOFT2, edge=C_ACCENT2, fs=9.5)
    for x in (2.7, 7.5, 12.3, 17.75):
        _arrow(ax, x, 7.2, 11, 6.25)

    _box(ax, 2.5, 2.0, 17, 1.6,
         "精排 s(x)=b+Σw·x  / 可选 LGBM  ·  not_interested 强降权  ·  截断返回 Feed",
         fill=C_BOX, fs=9)
    _arrow(ax, 11, 4.4, 11, 3.65)

    _caption(ax, 0.8, 0.7, "页面 community.html · 核心 local_community.py · 推荐 community_feed_v3.py · 库 community.db")
    return _save(fig, "02_community_arch.png")


def fig_agent_flow() -> Path:
    fig, ax = plt.subplots(figsize=(10.5, 5.6))
    _setup(ax, 22, 11.5)
    ax.text(11, 10.8, "智能体 · 技术目标及流程", ha="center", fontsize=13, color=C_TITLE,
            fontweight="bold", family=FONT)

    _box(ax, 0.5, 8.2, 4.5, 1.8, "index.html\nsingle | cosight", fill=C_SOFT, fs=9)
    _box(ax, 5.8, 8.2, 5.0, 1.8, "POST /api/chat/stream\n绑定用户·配额", fill=C_SOFT, fs=9)
    _box(ax, 11.6, 8.2, 4.5, 1.8, "route_chat_stream", fill=C_SOFT2, edge=C_ACCENT2, fs=9)
    _arrow(ax, 5.0, 9.1, 5.75, 9.1)
    _arrow(ax, 10.8, 9.1, 11.55, 9.1)

    _box(ax, 1.0, 4.6, 9.0, 2.6,
         "Cosight / 创作空间\nrun_* 工作区 · KB 预检索\n附件 enrich · 工具剪枝 · L0/返工\n→ downloads",
         fill=C_SOFT, fs=9)
    _box(ax, 12.0, 4.6, 9.0, 2.6,
         "单智能体 YunZhanAgent\nattachment_context + kb_tutor\nToolRegistry 多轮调用\n→ chat_history.json",
         fill=C_BOX, fs=9)
    _arrow(ax, 13.0, 8.2, 5.5, 7.25)
    _arrow(ax, 15.0, 8.2, 16.5, 7.25)

    _box(ax, 2.0, 1.2, 18, 2.2,
         "同窗文件：消息内「文件路径」→ 近 2 轮回溯 → 续作注入 / 换话题 listing\n"
         "历史客户端回传约 40 条（多 worker）；超限 history_digest",
         fill=C_SOFT2, edge=C_ACCENT2, fs=8.5)
    return _save(fig, "03_agent_flow.png")


def fig_agent_formula() -> Path:
    """对话检索（非 Feed 推荐，但是知识命中排序）公式说明。"""
    fig, ax = plt.subplots(figsize=(10.5, 5.6))
    _setup(ax, 22, 11.5)
    ax.text(
        11,
        10.8,
        "对话知识检索 · 算法公式说明（BM25 + RRF）",
        ha="center",
        fontsize=13,
        color=C_TITLE,
        fontweight="bold",
        family=FONT,
    )

    _box(ax, 0.5, 7.6, 10.5, 2.4,
         "通道 A · BM25（k1=1.4, b=0.75）\n"
         "IDF(t)=ln(1+(N-n_t+0.5)/(n_t+0.5))\n"
         "BM25=Σ IDF·tf(k1+1)/[tf+k1(1-b+b|d|/avgdl)]",
         fill=C_SOFT, fs=8.5)
    _box(ax, 11.5, 7.6, 10.0, 2.4,
         "通道 B · 结构分\n标题/标签/时效启发\n通道 C · 可选向量 Chroma",
         fill=C_SOFT, fs=9)

    _box(ax, 3.0, 4.6, 16.0, 2.0,
         "加权 RRF（k=60）  RRF(d)=Σ_c w_c/(k+rank_c(d))\n"
         "权重默认 BM25∶结构∶向量 = 1.0∶0.85∶0.7",
         fill=C_SOFT2, edge=C_ACCENT2, fs=9.5)
    _arrow(ax, 5.75, 7.6, 9.0, 6.65)
    _arrow(ax, 16.5, 7.6, 13.0, 6.65)

    _box(ax, 2.5, 1.2, 17.0, 2.4,
         "截断：丢弃 < 0.55×score_top 的块 → Top-K（默认 6，上限 12）\n"
         "返回 citations；金标召回 < AGENT_KB_GOLD_MIN_RECALL(0.5) 则门禁失败\n"
         "实现：services/kb_local_search.search_local_kb",
         fill=C_SOFT, edge=C_ACCENT, fs=9)
    _arrow(ax, 11, 4.6, 11, 3.65)
    return _save(fig, "03_agent_formula.png")


def fig_agent_arch() -> Path:
    fig, ax = plt.subplots(figsize=(10.5, 5.6))
    _setup(ax, 22, 11.5)
    ax.text(11, 10.8, "智能体 · 构建技术实现（检索与沙箱）", ha="center", fontsize=13, color=C_TITLE,
            fontweight="bold", family=FONT)

    _box(ax, 0.5, 8.0, 6.5, 2.0, "语料 zsk/\n分块索引 TTL", fill=C_SOFT, fs=9)
    _box(ax, 7.8, 8.0, 6.5, 2.0, "混合检索\nBM25 + 结构 + 向量", fill=C_SOFT, fs=9)
    _box(ax, 15.1, 8.0, 6.0, 2.0, "加权 RRF\nTop-K + citations", fill=C_SOFT2, edge=C_ACCENT2, fs=9)
    _arrow(ax, 7.0, 9.0, 7.75, 9.0)
    _arrow(ax, 14.3, 9.0, 15.05, 9.0)

    _box(ax, 0.5, 4.6, 10.2, 2.6,
         "工具：register_all_tools → ToolSpec\nCosight build_project_tool_bundle 剪枝\n技能包 / MCP BYOK",
         fill=C_BOX, fs=9)
    _box(ax, 11.5, 4.6, 9.6, 2.6,
         "沙箱：run_* 绑定 uploads/downloads\n复用 last_run.json（≤24h）\nbwrap + prlimit · 默认可断网",
         fill=C_BOX, fs=9)

    _box(ax, 2.5, 1.2, 17, 2.2,
         "分层：agent_router · agent.py · cosight_bridge · attachment_context\n"
         "计量：token_quota / usage_meter / activity_log · 门禁 check_release_gates",
         fill=C_SOFT, fs=8.5)
    return _save(fig, "03_agent_arch.png")


def fig_interview_flow() -> Path:
    fig, ax = plt.subplots(figsize=(10.5, 5.0))
    _setup(ax, 22, 10)
    ax.text(11, 9.4, "面试答辩 · 技术目标及流程", ha="center", fontsize=13, color=C_TITLE,
            fontweight="bold", family=FONT)

    steps = [
        (0.4, 6.6, "分析台\n上传材料"),
        (4.4, 6.6, "出题落会话\nsession_id/quiz_id"),
        (9.0, 6.6, "通话页\n续面/追问 turn"),
        (13.6, 6.6, "可选 observation\n失败可跳过"),
        (18.0, 6.6, "finish/export\n报告·Word"),
    ]
    for i, (x, y, t) in enumerate(steps):
        _box(ax, x, y, 3.6, 1.9, t, fill=C_SOFT if i < 4 else C_SOFT2, edge=C_ACCENT if i < 4 else C_ACCENT2, fs=8.5)
        if i < len(steps) - 1:
            _arrow(ax, x + 3.6, y + 0.95, steps[i + 1][0], y + 0.95)

    _box(ax, 2.0, 3.4, 8.5, 2.0, "刷新恢复：sessionStorage → GET session\n同 session_id 续面", fill=C_BOX, fs=9)
    _box(ax, 11.5, 3.4, 8.5, 2.0, "前后测：interview_*_v1\nmastery + learning/rubric", fill=C_BOX, fs=9)

    _box(ax, 3.0, 0.8, 16, 1.8,
         "可靠性目标：可恢复 · 可导出 · 可鉴权（不承诺热备/离线/语义 100%）",
         fill=C_SOFT2, edge=C_ACCENT2, fs=9)
    return _save(fig, "04_interview_flow.png")


def fig_interview_arch() -> Path:
    fig, ax = plt.subplots(figsize=(10.5, 5.0))
    _setup(ax, 22, 10)
    ax.text(11, 9.4, "面试答辩 · 构建技术实现（可靠性闭环）", ha="center", fontsize=13, color=C_TITLE,
            fontweight="bold", family=FONT)

    _box(ax, 0.6, 6.6, 6.5, 2.0, "权威状态\nsession.json", fill=C_SOFT, fs=9.5)
    _box(ax, 7.8, 6.6, 6.5, 2.0, "动作闭环\nfollow_up/next/end\n+ answer_rubric", fill=C_SOFT, fs=9)
    _box(ax, 15.0, 6.6, 6.0, 2.0, "拒脏导出\nis_dirty_report", fill=C_SOFT2, edge=C_ACCENT2, fs=9)
    _arrow(ax, 7.1, 7.6, 7.75, 7.6)
    _arrow(ax, 14.3, 7.6, 14.95, 7.6)

    _box(ax, 1.0, 3.6, 9.5, 2.0, "页面 analyze.html / interview_call.html\nDOMPurify · speechSynthesis", fill=C_BOX, fs=9)
    _box(ax, 11.5, 3.6, 9.0, 2.0, "模块 interview_session\ninterview_quality · analysis_history", fill=C_BOX, fs=9)

    _box(ax, 2.5, 0.9, 17, 1.9,
         "契约测：session 落盘 · quality/quiz · flow_contracts · 题量≤30 / 对话≤200",
         fill=C_SOFT, fs=9)
    return _save(fig, "04_interview_arch.png")


def fig_security_flow() -> Path:
    """项目安全性：纵深防护目标与请求链路。"""
    fig, ax = plt.subplots(figsize=(10.5, 5.6))
    _setup(ax, 22, 11.5)
    ax.text(
        11,
        10.8,
        "项目安全性 · 技术目标及流程（纵深防护）",
        ha="center",
        fontsize=13,
        color=C_TITLE,
        fontweight="bold",
        family=FONT,
    )

    steps = [
        (0.4, 7.6, "入口\nCORS / CSP\n会话 Cookie"),
        (4.6, 7.6, "AuthGate\n登录门禁\n公开白名单"),
        (8.8, 7.6, "CSRF\n双 Cookie\n写操作校验"),
        (13.0, 7.6, "业务鉴权\nuser/admin 双槽\n管理白名单"),
        (17.2, 7.6, "数据面\n用户目录隔离\n路径钳制"),
    ]
    for i, (x, y, t) in enumerate(steps):
        _box(
            ax,
            x,
            y,
            3.8,
            2.0,
            t,
            fill=C_SOFT if i < 4 else C_SOFT2,
            edge=C_ACCENT if i < 4 else C_ACCENT2,
            fs=8.5,
        )
        if i < len(steps) - 1:
            _arrow(ax, x + 3.8, y + 1.0, steps[i + 1][0], y + 1.0)

    _box(
        ax,
        0.8,
        4.2,
        9.8,
        2.4,
        "登录防爆破 login_guard\n失败计数 / 锁定 · SQLite 跨 worker\n上传策略 upload_policy 限额",
        fill=C_BOX,
        fs=9,
    )
    _box(
        ax,
        11.4,
        4.2,
        9.8,
        2.4,
        "内容与导出面\ncontent_moderation / 附件抽检\nDOMPurify · 路径脱敏 · 下载鉴权",
        fill=C_BOX,
        fs=9,
    )

    _box(
        ax,
        2.0,
        1.0,
        18.0,
        2.4,
        "执行面：沙箱 bwrap+prlimit 默认断网 · destructive_confirm · Token 配额/BYOK\n"
        "复验：check_session_isolation · test_download_authz · test_studio_sandbox · 威胁表对照",
        fill=C_SOFT2,
        edge=C_ACCENT2,
        fs=8.5,
    )
    return _save(fig, "05_security_flow.png")


def fig_security_arch() -> Path:
    """项目安全性：控制面分层实现。"""
    fig, ax = plt.subplots(figsize=(10.5, 5.8))
    _setup(ax, 22, 12)
    ax.text(
        11,
        11.3,
        "项目安全性 · 构建技术实现（控制分层）",
        ha="center",
        fontsize=13,
        color=C_TITLE,
        fontweight="bold",
        family=FONT,
    )

    layers = [
        (0.6, 8.8, 20.8, 1.6, C_SOFT, "边缘层  SessionMiddleware · AuthGate · CsrfMiddleware · CORS/CSP"),
        (0.6, 6.8, 20.8, 1.6, C_BOX, "身份层  local_auth / auth_bridge · admin_gate 双槽 · login_guard · AGENT_ADMIN_EMAILS"),
        (0.6, 4.8, 20.8, 1.6, C_SOFT, "数据层  users/{uid}/ 隔离 · 附件根钳制 · wiki 路径防穿越 · 私信成员校验 · 报告按 user_id"),
        (0.6, 2.8, 20.8, 1.6, C_BOX, "执行层  workspace_files 沙箱 · cosight 绑定 · destructive_confirm · token_quota · upload_policy"),
        (0.6, 0.8, 20.8, 1.6, C_SOFT2, "治理层  content_moderation · crawl_robots · activity_log · 威胁表/隔离用例 · release gates"),
    ]
    for i, (x, y, w, h, fill, t) in enumerate(layers):
        _box(ax, x, y, w, h, t, fill=fill, edge=C_ACCENT2 if i == 4 else C_EDGE, fs=9)
        if i < len(layers) - 1:
            _arrow(ax, 11, y, 11, y - 0.35)
    return _save(fig, "05_security_arch.png")


def fig_testing_map() -> Path:
    """测试类型与工程落点总览。"""
    fig, ax = plt.subplots(figsize=(10.5, 5.8))
    _setup(ax, 22, 12)
    ax.text(
        11,
        11.3,
        "测试体系 · 类型与工程落点",
        ha="center",
        fontsize=13,
        color=C_TITLE,
        fontweight="bold",
        family=FONT,
    )
    cells = [
        (0.5, 8.2, 5.0, 2.4, "黑盒\nHTTP/业务路径\nsession_isolation\nflow_contracts"),
        (5.9, 8.2, 5.0, 2.4, "白盒\n纯函数/分支\nsandbox argv\nBM25/RRF/剪枝"),
        (11.3, 8.2, 5.0, 2.4, "边界/等价类\n配额·上传帽\n题量≤30\nhistory 40"),
        (16.7, 8.2, 5.0, 2.4, "安全测试\niso_*/agt_*\nhardening\n沙箱/CSRF"),
        (0.5, 4.8, 7.0, 2.4, "集成 / E2E\ncheck_*_e2e\n附件续作·导出\n盲测 run_blind_test"),
        (8.0, 4.8, 7.0, 2.4, "回归 / 评测\nevals 套件\nagent_eval\n社区 feed 评估"),
        (15.5, 4.8, 6.0, 2.4, "发布门禁\nrelease_gates\nops_check\nverify_deployment"),
    ]
    for x, y, w, h, t in cells:
        _box(ax, x, y, w, h, t, fill=C_SOFT if "安全" not in t else C_SOFT2, fs=8.5)
    _box(
        ax,
        2.0,
        1.0,
        18.0,
        2.6,
        "P0 阻断发布：登录 / 鉴权 / 越权 / 数据串号 / 生产不可用\n"
        "威胁 ID 与第 5 章同一套 iso_* / agt_* · 风险矩阵 R1–R6 优先补洞\n"
        "一键：pytest tests/test_plan2_risk_gaps.py -q ｜ check_release_gates.py --skip-live",
        fill=C_BOX,
        edge=C_ACCENT2,
        fs=9,
    )
    return _save(fig, "06_testing_map.png")


def fig_security_verify() -> Path:
    """安全性：威胁分区与复验落点。"""
    fig, ax = plt.subplots(figsize=(10.5, 5.8))
    _setup(ax, 22, 12)
    ax.text(
        11,
        11.3,
        "项目安全性 · 威胁分区与复验（已测 / 未测）",
        ha="center",
        fontsize=13,
        color=C_TITLE,
        fontweight="bold",
        family=FONT,
    )
    _box(
        ax,
        0.5,
        7.4,
        10.2,
        3.2,
        "A 区 Web 隔离 · iso_*（10 条 · 已测绿）\n"
        "双槽 / 越权 403 / 私信成员 / 下载鉴权\n"
        "一键 check_session_isolation\n"
        "+ hardening · download_authz",
        fill=C_SOFT,
        fs=8.5,
    )
    _box(
        ax,
        11.3,
        7.4,
        10.2,
        3.2,
        "B 区 Agent 执行面 · agt_*\n"
        "已测绿：断网 / 密钥 / 降级档 / 路径 / 剪枝 / 配额\n"
        "未测（不承诺）：间接注入 · SSRF\n"
        "套件 test_agent_security_threats",
        fill=C_SOFT2,
        edge=C_ACCENT2,
        fs=8.5,
    )
    _box(
        ax,
        0.5,
        4.0,
        10.2,
        2.6,
        "配置抽样（脱敏）\nSECRET_KEY · CSRF · CORS\nADMIN_EMAILS · SANDBOX_NET=0",
        fill=C_BOX,
        fs=8.5,
    )
    _box(
        ax,
        11.3,
        4.0,
        10.2,
        2.6,
        "发布门禁 security_*\nsandbox_download_redact\nsecurity_agent_runtime\nsession_isolation",
        fill=C_BOX,
        fs=8.5,
    )
    _box(
        ax,
        2.0,
        0.9,
        18.0,
        2.4,
        "安全三次：一 Web 隔离复验 → 二 Agent 机读 → 三 gates JSON 含 security_agent_runtime\n"
        "对外：已测以表为准；不承诺 microVM 逃逸免疫 / 语义注入全拦 / 无 bwrap 强隔离",
        fill=C_SOFT2,
        edge=C_ACCENT2,
        fs=8.5,
    )
    return _save(fig, "05_security_verify.png")


def fig_testing_gates() -> Path:
    """测试三次与门禁角色。"""
    fig, ax = plt.subplots(figsize=(10.5, 5.8))
    _setup(ax, 22, 12)
    ax.text(
        11,
        11.3,
        "测试体系 · 三次执行与发布门禁",
        ha="center",
        fontsize=13,
        color=C_TITLE,
        fontweight="bold",
        family=FONT,
    )
    steps = [
        (0.5, 7.6, "测试一\n风险矩阵 R1–R12\n覆盖对账 · gates 基线"),
        (7.5, 7.6, "测试二\nplan2 补洞 B1–B9\n未覆盖 U1–U3 · flake"),
        (14.5, 7.6, "测试三\n门禁打入 plan2\n§7.3 已覆盖口径"),
    ]
    for i, (x, y, t) in enumerate(steps):
        _box(ax, x, y, 6.2, 2.6, t, fill=C_SOFT if i < 2 else C_SOFT2, fs=8.5)
        if i < 2:
            _arrow(ax, x + 6.2, y + 1.3, steps[i + 1][0], y + 1.3)
    _box(
        ax,
        0.5,
        4.0,
        21.0,
        2.8,
        "check_release_gates --skip-live 角色\n"
        "eval_regression / capability · kb_gold_eval · security_sandbox_download_redact\n"
        "security_agent_runtime · test_plan2_risk_gaps · session_isolation",
        fill=C_BOX,
        fs=8.5,
    )
    _box(
        ax,
        0.5,
        0.9,
        10.2,
        2.4,
        "已覆盖\n门禁 JSON 全绿 · R1–R6 机读\nB1–B9 · 威胁表已测绿",
        fill=C_SOFT,
        fs=8.5,
    )
    _box(
        ax,
        11.3,
        0.9,
        10.2,
        2.4,
        "未覆盖 / 不承诺\n多 worker · 真 SSE+LLM · 媒体转换\n覆盖率硬阈值 · 穷尽探索性",
        fill=C_SOFT2,
        edge=C_ACCENT2,
        fs=8.5,
    )
    return _save(fig, "07_testing_gates.png")


def generate_all() -> dict[str, Path]:
    gens = [
        ("overview", fig_overview),
        ("wiki_flow", fig_wiki_flow),
        ("wiki_arch", fig_wiki_arch),
        ("wiki_formula", fig_wiki_formula),
        ("community_flow", fig_community_flow),
        ("community_arch", fig_community_arch),
        ("community_formula", fig_community_formula),
        ("agent_flow", fig_agent_flow),
        ("agent_arch", fig_agent_arch),
        ("agent_formula", fig_agent_formula),
        ("interview_flow", fig_interview_flow),
        ("interview_arch", fig_interview_arch),
        ("security_flow", fig_security_flow),
        ("security_arch", fig_security_arch),
        ("security_verify", fig_security_verify),
        ("testing_map", fig_testing_map),
        ("testing_gates", fig_testing_gates),
    ]
    return {k: fn() for k, fn in gens}


if __name__ == "__main__":
    paths = generate_all()
    for k, p in paths.items():
        print(f"[OK] {k}: {p}")
