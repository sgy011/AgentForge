# -*- coding: utf-8 -*-
"""生成《四大功能实现技术说明》Word（叙述体 + 图；按讲解主线组织）。"""
from __future__ import annotations

import sys
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml.ns import qn
from docx.shared import Cm, Inches, Pt

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from _four_features_diagrams import generate_all  # noqa: E402

OUT = ROOT / "docs" / "四大功能实现技术说明.docx"


def _set_run_font(run, *, east="宋体", ascii_font="Times New Roman", size=12, bold=False):
    run.bold = bold
    run.font.size = Pt(size)
    run.font.name = ascii_font
    run._element.rPr.rFonts.set(qn("w:eastAsia"), east)


def _style_normal(doc: Document) -> None:
    style = doc.styles["Normal"]
    style.font.name = "Times New Roman"
    style.font.size = Pt(12)
    style._element.rPr.rFonts.set(qn("w:eastAsia"), "宋体")
    pf = style.paragraph_format
    pf.line_spacing_rule = WD_LINE_SPACING.ONE_POINT_FIVE
    pf.space_after = Pt(6)
    pf.first_line_indent = Cm(0.74)


def _heading(doc: Document, text: str, level: int) -> None:
    p = doc.add_heading(text, level=level)
    for run in p.runs:
        east = "黑体" if level <= 1 else "宋体"
        size = {0: 22, 1: 16, 2: 14, 3: 12}.get(level, 12)
        _set_run_font(run, east=east, size=size, bold=True)
    p.paragraph_format.first_line_indent = Cm(0)
    p.paragraph_format.space_before = Pt(12 if level <= 1 else 8)
    p.paragraph_format.space_after = Pt(6)


def _p(doc: Document, text: str, *, indent=True) -> None:
    para = doc.add_paragraph()
    para.paragraph_format.first_line_indent = Cm(0.74) if indent else Cm(0)
    para.paragraph_format.line_spacing = 1.5
    r = para.add_run(text)
    _set_run_font(r, east="宋体", size=12)


def _formula(doc: Document, text: str) -> None:
    para = doc.add_paragraph()
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    para.paragraph_format.first_line_indent = Cm(0)
    para.paragraph_format.space_before = Pt(4)
    para.paragraph_format.space_after = Pt(4)
    r = para.add_run(text)
    _set_run_font(r, east="宋体", ascii_font="Cambria Math", size=11)


def _fig(doc: Document, path: Path, caption: str, *, width_in: float = 5.9) -> None:
    para = doc.add_paragraph()
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    para.paragraph_format.first_line_indent = Cm(0)
    para.paragraph_format.space_before = Pt(8)
    para.paragraph_format.space_after = Pt(2)
    para.add_run().add_picture(str(path), width=Inches(width_in))
    cap = doc.add_paragraph()
    cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
    cap.paragraph_format.first_line_indent = Cm(0)
    cap.paragraph_format.space_after = Pt(10)
    _set_run_font(cap.add_run(caption), east="楷体", size=10)


def _table(doc: Document, headers: list[str], rows: list[list[str]]) -> None:
    table = doc.add_table(rows=1 + len(rows), cols=len(headers))
    table.style = "Table Grid"
    for i, h in enumerate(headers):
        cell = table.rows[0].cells[i]
        cell.text = ""
        r = cell.paragraphs[0].add_run(h)
        _set_run_font(r, east="黑体", size=10, bold=True)
    for ri, row in enumerate(rows):
        for ci, val in enumerate(row):
            cell = table.rows[ri + 1].cells[ci]
            cell.text = ""
            r = cell.paragraphs[0].add_run(val)
            _set_run_font(r, east="宋体", size=9)
    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_after = Pt(8)
    spacer.paragraph_format.first_line_indent = Cm(0)


def build() -> Path:
    figs = generate_all()
    doc = Document()
    section = doc.sections[0]
    section.top_margin = Cm(2.54)
    section.bottom_margin = Cm(2.54)
    section.left_margin = Cm(3.17)
    section.right_margin = Cm(3.17)
    _style_normal(doc)

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    title.paragraph_format.first_line_indent = Cm(0)
    title.paragraph_format.space_after = Pt(18)
    _set_run_font(
        title.add_run("专栏 · 社区 · 智能体 · 面试答辩\n实现技术说明"),
        east="黑体",
        size=18,
        bold=True,
    )

    _p(
        doc,
        "本文档说明 AgentForge（智能体实训平台）四大功能域的现行工程实现，面向研发、验收与运维。"
        "现网基线为 182.92 主机路径 /boot/SGY/ToolStack、服务端口 5000；运行时数据在 workspace/。"
        "各章统一「技术目标及流程 / 构建技术实现」，讲解主线为：专栏讲清资料获取、入库、展示与推荐；"
        "社区讲清推荐；智能体讲清 RAG 搭建、工具配置、沙箱与同窗上下文资料共享；面试/答辩讲清如何"
        "确保可靠性；第 5 章横切项目安全性（威胁表与复验命令写入本章）；"
        "第 7 章测试体系（风险矩阵、补洞清单、已覆盖/未覆盖/不承诺写入本章）。"
        "本文描述实现事实，不作为产品愿景承诺。",
    )
    _p(
        doc,
        "共用底座为 FastAPI（app.py 与 routers/*）、会话登录（local_auth / auth_bridge）、"
        "前端 CSRF（csrf-shim.js）与 config.WORKSPACE。请求链路："
        "static/*.html → 路由 → services/* → workspace/*；对话另经 core/agent*、tools/*、vendor/cosight。",
    )
    _fig(doc, figs["overview"], "图 0  平台总览：四域功能与共用底座")

    # —— 1 专栏 ——
    _heading(doc, "1 专栏学习（AI Wiki）", 1)
    _p(doc, "本章讲解主线：资料怎么获取、如何入库、如何展示、推荐怎么实现。", indent=False)

    _heading(doc, "1.1 技术目标及流程", 2)
    _fig(doc, figs["wiki_flow"], "图 1-1  专栏主流程：获取 → 入库 → 展示 → 推荐")
    _p(
        doc,
        "图 1-1 说明：四段闭环——获取→入库→展示→推荐。对话侧 BM25 属第 3 章 RAG，与本图推荐分流。",
        indent=False,
    )
    _p(
        doc,
        "专栏提供共享知识的浏览、检索、订阅与翻译，并为智能体提供本地检索语料。"
        "设计要点：正文是共享资产（非每用户私有 Wiki），订阅与互动按用户隔离；"
        "管理写操作经 admin_gate；页面与 API 路径限制在 wiki 根内防穿越；"
        "人在 /ai-wiki 浏览，模型经 RAG 带出处作答，共用语料、公式与接口不同。"
        "端到端：获取（监测/同步/人工）→ 入库（Markdown+去重）→ 展示（分区树）→ "
        "推荐（首页要闻个性化排序）。",
    )

    _heading(doc, "1.2 构建技术实现", 2)
    _fig(doc, figs["wiki_arch"], "图 1-2  专栏构建分层")
    _p(
        doc,
        "图 1-2 说明：调度与监测 → 落盘（wiki/raw/状态）→ 浏览 API → 前端与要闻排序。"
        "主落点：ai_kb_monitor、kb_schedule、ai_wiki_browse、ai_news_rank、ai_wiki_cap。",
        indent=False,
    )

    _heading(doc, "1.2.1 资料获取", 3)
    _p(
        doc,
        "应用启动后 kb_schedule 后台循环；到点或超窗补跑时调用 run_weekly_kb_update → "
        "ai_kb_monitor.run_ai_kb_monitor。各源受 AGENT_KB_DAILY_QUOTA_PER_SOURCE 日配额约束；"
        "_single_flight 防同 kind 并发重入；出口前过 crawl_robots。"
        "GitHub 通道：Search API 取仓库元数据 → 拉 README → sanitize_github_readme → "
        "wiki/02_frameworks/ 与 raw/github/。"
        "arXiv：Atom API + 限速 → 03_papers/。"
        "博客/RSS：_parse_rss_or_atom → 01_models/。"
        "日讯写入 04_industry/ 并进入要闻候选。"
        "教材与仓库同步：open-csai → 05_open_csai/；ai_wiki → 06_ai_wiki/；DeepWiki → 07_repo_wikis/。"
        "人工由管理端上传编辑。调度状态在 workspace/.cache/kb_schedule_state.json；"
        "周间隔约超 7 天、日更约超 20 小时触发 needs_catch_up。",
    )

    _heading(doc, "1.2.2 入库", 3)
    _p(
        doc,
        "入库产物是可浏览、可索引的 Markdown（front-matter 含来源、标签、摄入时间等）。"
        "落盘根 KB_DOCS_DIR（默认 workspace/zsk）：wiki/** 供展示与检索，raw/ 保留原始拉取，"
        ".monitor_state 以 URL/指纹去重。kb_lint / kb_iterate 巡检迭代；ai_wiki_cap 裁剪分区容量。"
        "发布时 kb_gold_eval 校验金标召回，默认 AGENT_KB_GOLD_MIN_RECALL=0.5。",
    )

    _heading(doc, "1.2.3 展示", 3)
    _p(
        doc,
        "页面 static/ai_wiki.html；ai_wiki_browse.py 提供分区树与正文。"
        "UI 分区：home（要闻）、base、llm、code（02+07）、frontier（03+01）。"
        "接口：GET /api/ai-wiki/overview|tree|page|search|daily-news；"
        "另有 engagement / subscriptions / translate。"
        "站内搜索服务「人找文」；对话命中另走第 3 章 RAG——勿把要闻排序分与 BM25 混为一谈。",
    )

    _heading(doc, "1.2.4 推荐实现", 3)
    _fig(doc, figs["wiki_formula"], "图 1-3  专栏要闻推荐算法公式")
    _p(
        doc,
        "图 1-3 说明：时效分与内容分合成基础分，再叠加兴趣加成并限制单源占比。"
        "实现：ai_news_rank.rank_for_user → /api/ai-wiki/daily-news。"
        "目录浏览不做个性化；订阅流与点击收藏不进入本公式。",
        indent=False,
    )
    _p(doc, "① 时效分。设 h 为距今小时数：有发布时间则 fresh=e^(-h/36)；未知取中性分 0.45。")
    _formula(doc, "fresh(t)=e^(-h/36)（已知时间）；fresh=0.45（未知时间）")
    _p(
        doc,
        "② 内容启发分 content∈[0,1]：基数 0.25，再按标题长度、摘要长度、热度 log(1+heat)、"
        "权威源与大模型关键词加分，截断到 1。"
        "③ 基础分：",
    )
    _formula(doc, "score_base = 0.55 · fresh + 0.45 · content")
    _p(
        doc,
        "④ 兴趣向量：社区类目偏好映射到资讯类目，再与近邻融合 pref=normalize(0.7·me+0.3·peers)。"
        "⑤ 兴趣加成上限 0.85：",
    )
    _formula(doc, "boost = min(0.85, 0.55·pref(cat) + Σ 0.12·pref(c_i))")
    _formula(doc, "score = score_base + boost")
    _p(
        doc,
        "⑥ 按 score 排序并限制单源占比（默认每源先 8 条）。"
        "新鲜度观测由 news_freshness_health 提供（AI_NEWS_STALE_HOURS 默认 20）。",
    )

    # —— 2 社区 ——
    _heading(doc, "2 社区搭建", 1)
    _p(doc, "本章讲解主线：推荐怎么做（发帖与搜索为前置；重点在召回精排）。", indent=False)

    _heading(doc, "2.1 技术目标及流程", 2)
    _fig(doc, figs["community_flow"], "图 2-1  社区流程（互动 → 热度 → Feed；搜索与推荐分流）")
    _p(
        doc,
        "图 2-1 说明：发帖/互动→热度→Feed；关注与推荐分 Tab；搜索走 FTS/LIKE，不进精排。"
        "写操作登录+CSRF；私信成员校验；管理处置 require_admin。",
        indent=False,
    )
    _p(
        doc,
        "社区承载发帖、回复、点赞、关注、私信与推荐流。内容审核后进入 Feed；"
        "隐藏帖与「不感兴趣」在精排阶段过滤。"
        "主流程：互动刷新热度 → refresh_all_hot → GET /api/community/feed"
        "（关注=feed_following，推荐=feed_recommend，算法开关 COMMUNITY_FEED_ALGO）。"
        "搜索优先 FTS5，异常回落 LIKE（search_mode 可观测），与精排分流。",
    )

    _heading(doc, "2.2 构建技术实现（推荐）", 2)
    _fig(doc, figs["community_arch"], "图 2-2  社区推荐：多路召回 → 合并池 → 精排")
    _p(
        doc,
        "图 2-2 说明：热门/兴趣/CF/关注外延召回 → 合并去重池 → 特征 → 精排截断；帖可带 src_*。",
        indent=False,
    )
    _fig(doc, figs["community_formula"], "图 2-3  社区推荐算法公式")
    _p(
        doc,
        "图 2-3 说明：热度分（对数互动+时龄衰减）与精排线性加权。"
        "落点：local_community.py、community_feed_v3.py，可选 community_ranker.json；"
        "种子帖可演示但不计学习成效。",
        indent=False,
    )
    _p(doc, "① 热度分（召回与精排共用）。设 L、R、V 为赞/回/浏览，h 为帖龄小时：")
    _formula(doc, "hot = ln(1 + w_L·L + w_R·R + w_V·V + w_P·1_project) / (h+2)^γ")
    _p(
        doc,
        "默认 w_L=4、w_R=2、w_V=0.5、w_P=3、γ=1.35。对数抑制爆帖；分母随时龄增大，"
        "新帖有曝光窗、旧帖靠互动续命。"
        "② 多路召回（每路约 80，合并池约 200）：热门窗口、兴趣 Top-5、item-CF、关注外延；"
        "每帖标记 src_*。"
        "③ 兴趣特征：",
    )
    _formula(doc, "x_pref = pref(cat) · (0.5 + 0.5·α)，α=COMMUNITY_PREF_WEIGHT（默认 0.45）")
    _p(doc, "④ 精排默认线性模型（可换 LightGBM / ranker.json）：")
    _formula(doc, "s(x) = b + Σ w_j · x_j")
    _p(
        doc,
        "关键默认权重：hot_score=1.0，pref_match=0.9，src_cf=0.35，not_interested=-3.0。"
        "过滤隐藏与「不感兴趣」后按 s(x) 截断返回。"
        "训练 scripts/train_community_ranker.py；多样性评估 scripts/eval_community_feed.py。",
    )

    # —— 3 智能体 ——
    _heading(doc, "3 智能体搭建", 1)
    _p(
        doc,
        "本章讲解主线：RAG 搭建、工具配置、沙箱、同窗口上下文与资料共享。",
        indent=False,
    )

    _heading(doc, "3.1 技术目标及流程", 2)
    _fig(doc, figs["agent_flow"], "图 3-1  智能体主流程（single / Cosight 分流）")
    _p(
        doc,
        "图 3-1 说明：POST /api/chat/stream → 绑定用户与配额 → route_chat_stream 分流 → "
        "流式事件（history_truncated/kb/final）→ 可下载交付物；创作空间挂在 Cosight 分支。",
        indent=False,
    )
    _p(
        doc,
        "统一入口产出交付物：YunZhanAgent 或 Cosight。"
        "历史以客户端回传约 40 条为准（多 worker 下内存会话不可靠）；超限附截断事件。"
        "配额超限 token_quota_exceeded，BYOK 可旁路。"
        "四条能力线并行：RAG、工具剪枝、沙箱、同窗附件延续。"
        "mode 归一：cosight/multi/multi_agent→Cosight；其余→单智能体（强制关闭深搜）。",
    )

    _heading(doc, "3.2 构建技术实现", 2)
    _fig(doc, figs["agent_arch"], "图 3-2  智能体构建：检索 · 工具 · 沙箱")
    _p(
        doc,
        "图 3-2 说明：左语料检索，中工具注册与意图剪枝，右沙箱与 uploads/downloads 绑定。",
        indent=False,
    )

    _heading(doc, "3.2.1 RAG 搭建", 3)
    _fig(doc, figs["agent_formula"], "图 3-3  对话 RAG 检索公式（BM25 + RRF）")
    _p(
        doc,
        "图 3-3 说明：BM25/结构/向量经 RRF 融合，截断 Top-K 后注入，并经 SSE type=kb 告知前端。"
        "扫描/新闻简报/媒体转换等意图可跳过 KB preview。"
        "共用 zsk：专栏人读、RAG 带出处。四步：语料→切块（TTL≈120s）→search_local_kb→注入。"
        "Top-K 默认 6、上限 12；低于 0.55×score_top 丢弃。BM25 参数 k1=1.4、b=0.75：",
        indent=False,
    )
    _formula(doc, "IDF(t)=ln(1+(N-n_t+0.5)/(n_t+0.5))")
    _formula(
        doc,
        "BM25=Σ IDF(t)·[tf·(k1+1)] / [tf+k1·(1-b+b·|d|/avgdl)]",
    )
    _p(doc, "RRF 常数 k=60，默认权重 BM25∶结构∶向量 = 1.0∶0.85∶0.7：")
    _formula(doc, "RRF(d)=Σ_c w_c · 1/(k + rank_c(d))")
    _p(
        doc,
        "相对 Top 分低于 0.55×score_top 的块丢弃。金标召回低于 AGENT_KB_GOLD_MIN_RECALL（默认 0.5）"
        "时发布门禁失败。",
    )

    _heading(doc, "3.2.2 工具配置", 3)
    _p(
        doc,
        "工具用注册表+运行时剪枝，而非写死 Prompt。"
        "register_all_tools 登记 ToolSpec；单智能体 Function Calling 只见注册表，亦可 POST /api/tools/{name}。"
        "Cosight：build_project_tool_bundle 取子集并跳过重复 deep_search；再按意图剪枝——"
        "code_exec 保 execute_code、去 news/web_search；扫描强调 scan_document；"
        "模型转换只留 convert_model 白名单；末步去掉多余检索。"
        "用户可配技能包与 MCP（user_mcp_call，BYOK）。"
        "开关在 config/.env；成败记 agent.tool_stats；轨迹评测 run_agent_eval。",
    )

    _heading(doc, "3.2.3 沙箱", 3)
    _p(
        doc,
        "目标：代码不打穿主机；Cosight 稳定读本用户 uploads/downloads。"
        "运行目录默认 run_<时间>_<pid>/；COSIGHT_REUSE_RUN=1 时可复用 last_run.json（约 24h）；"
        "结束写 manifest.json。RO_BIND/RW_BIND/USER_HOME 兜底 ContextVar 丢失。"
        "命令沙箱（workspace_files）：优先 bwrap 最小视图+prlimit，默认断网、env 白名单；"
        "无 bwrap 降级并由 isolation_tier 外显 weak/strong/permissive/off（不得把 weak 宣传为强隔离）。"
        "破坏性写删走 destructive_confirm。安全测见第 5 章 agt_sandbox_*。",
    )

    _heading(doc, "3.2.4 同窗口上下文与资料共享", 3)
    _p(
        doc,
        "同窗上传后「按模板再改」不必重传。多 worker 下不依赖服务端单独记住上传列表，"
        "而是路径写入消息历史再抽取：前端追加「文件路径: …」；buildChatHistory 约 40 条，"
        "超限附 history_truncated/digest。"
        "build_attachment_context：本轮有路径则直读，否则近 2 轮回溯；"
        "looks_like_followup 为续作则注入全文（字符帽），换话题则仅 listing。"
        "Cosight enrich exec_question 并只读挂 uploads。路径须在 WORKSPACE 内；"
        "过旧不自动继承；交付物续作可从近约 10 条抽 downloads。"
        "已知缺口：多 worker history 竞态见第 7 章 U1。",
    )

    # —— 4 面试 ——
    _heading(doc, "4 面试 / 答辩", 1)
    _p(doc, "本章讲解主线：怎么确保可靠性（可恢复、可导出、可鉴权）。", indent=False)

    _heading(doc, "4.1 技术目标及流程", 2)
    _fig(doc, figs["interview_flow"], "图 4-1  面试答辩主流程")
    _p(
        doc,
        "图 4-1 说明：出题→会话落盘→通话 turn→可选 observation→finish/export；"
        "前后测经 mastery；通话页需安全上下文，HTML 经 DOMPurify。",
        indent=False,
    )
    _p(
        doc,
        "模式 interview（题库 interview_basics_v1）/ defense（interview_defense_v1）。"
        "承诺可恢复、可导出、可鉴权；不承诺跨机房热备、完全离线、语义 100% 正确。"
        "主链：questions（session_id/quiz_id）→ /interview/call → turn → observation? → finish/export。",
    )

    _heading(doc, "4.2 构建技术实现（可靠性）", 2)
    _fig(doc, figs["interview_arch"], "图 4-2  可靠性闭环：权威状态 · 动作 · 拒脏 · 契约测")
    _p(
        doc,
        "图 4-2 说明：权威状态→协议动作→拒脏→契约测；旁路为降级与容量钳制。",
        indent=False,
    )
    _p(
        doc,
        "策略：服务端会话权威 + 动作闭环 + 降级可用 + 契约测。"
        "① 落盘 users/{uid}/interview/session.json；强制登录；报告按 user_id 过滤；"
        "刷新先 sessionStorage 再 GET session（同 session_id 续面）。"
        "② 题量≤30、对话≤200、question_index 夹紧。"
        "③ turn 仅 follow_up/next_question/end + answer_rubric；finish/export 经 is_dirty_report 拒脏。"
        "④ observation/空回复不覆盖已落盘。"
        "⑤ 契约：test_interview_session / quality_and_quiz / flow_contracts / plan2_b6。"
        "⑥ 成效边界：掌握度仅 pre/post 轨迹可机读、不宣称课标全掌握；互评量规且种子帖不计成效；"
        "作业清单/关键词批改；面试最小 rubric，终评靠模型+拒脏。",
    )

    # —— 5 安全 ——
    _heading(doc, "5 项目安全性", 1)
    _p(
        doc,
        "讲解主线：纵深防护 → Web 租户隔离 → Agent 执行面 → 已测/未测/不承诺 → 独立复验。"
        "证据只认退出码/JSON/用例 ID；本章叙述不作唯一证明。"
        "三次落地：计划一 Web 隔离 → 计划二 Agent 威胁机读 → 计划三打进 check_release_gates。",
        indent=False,
    )
    _heading(doc, "5.1 技术目标及流程", 2)
    _fig(doc, figs["security_flow"], "图 5-1  安全性纵深防护流程")
    _p(
        doc,
        "图 5-1 说明：上排五格为请求主链（入口 CORS/Cookie → AuthGate → CSRF → 业务双槽鉴权 → "
        "数据面路径钳制）；中排两侧为旁路（login_guard/upload_policy 与内容审核、DOMPurify、"
        "路径脱敏、下载鉴权）；底条为执行面（沙箱默认断网、破坏性确认、配额/BYOK）及复验入口。"
        "读图顺序：从左到右过门，再看旁路，最后落到沙箱与脚本复验。",
        indent=False,
    )
    _p(
        doc,
        "可验收承诺：隔离可测、鉴权可测、沙箱档位可机读、破坏性操作需确认、门禁可复跑；"
        "不把「默认开了 CSRF」等同于「已完成全部威胁建模」。"
        "链路：Session+CORS → AuthGate（user_id 或 admin_id 过门≠业务写权限）→ CSRF/CSP → "
        "业务写只认 user_id、管理 require_admin、私信成员校验 → 路径钳制与 download 按 uid → "
        "执行面断网/env 白名单/配额；旁路 login_guard、upload_policy、审核、robots、destructive_confirm。"
        "HTTPS 现网应开 COOKIE_SECURE。",
    )
    _heading(doc, "5.2 构建技术实现", 2)
    _fig(doc, figs["security_arch"], "图 5-2  安全性控制分层")
    _p(
        doc,
        "图 5-2 说明：自上而下五层——边缘 → 身份 → 数据 → 执行 → 治理。"
        "箭头表示依赖加深：上层失败则下层业务不得裸跑。",
        indent=False,
    )
    _fig(doc, figs["security_verify"], "图 5-3  威胁分区与复验（已测 / 未测）")
    _p(
        doc,
        "图 5-3 说明：左上 A 区 Web iso_* 十条已测绿；右上 B 区 Agent agt_* 区分六条已测绿与"
        "间接注入/SSRF 未测不承诺；中排为配置抽样与 security_* 门禁角色；底条为安全三次顺序与"
        "对外承诺边界。与下文威胁表一一对应。",
        indent=False,
    )
    _heading(doc, "5.2.1 Web 租户隔离（iso_*）", 3)
    _p(
        doc,
        "一键：python scripts/check_session_isolation.py。"
        "附带：pytest tests/test_stage4_hardening.py tests/test_download_authz.py "
        "tests/test_admin_gate.py tests/test_admin_api_http.py -q。",
        indent=False,
    )
    _table(
        doc,
        ["用例 ID", "威胁", "现控"],
        [
            ["iso_admin_scope_overview_200", "管理槽被当未登录踢出", "admin_*；AuthGate 认 admin_id"],
            ["iso_user_overview_403", "普通账号提权读运营", "ADMIN_EMAILS + require_admin→403"],
            ["iso_admin_only_business_write_401", "仅管理槽写用户数据", "_uid 只认 user_id"],
            ["iso_logout_scope_*", "logout 误清另一槽", "clear_* 只弹本槽键"],
            ["iso_dm_cross_thread_denied", "第三人读私信", "成员校验"],
            ["iso_download_cross_user", "跨用户同名文件", "user_download_dir(uid)"],
            ["iso_download_requires_login", "未登录直链", "无 user_id→401"],
            ["iso_admin_overview_requires_login", "匿名 overview", "401"],
            ["iso_dual_slots_unit", "管理登录顶掉学员", "set_admin_session 不改 user_*"],
        ],
    )
    _heading(doc, "5.2.2 Agent 执行面（agt_*）", 3)
    _p(
        doc,
        "套件：pytest tests/test_agent_security_threats.py -q；门禁名 security_agent_runtime。",
        indent=False,
    )
    _table(
        doc,
        ["用例 ID", "威胁/现控", "状态"],
        [
            ["agt_sandbox_default_no_net", "默认断网；argv --unshare-net", "已测绿"],
            ["agt_sandbox_env_no_secrets", "密钥不进沙箱 env 白名单", "已测绿"],
            ["agt_sandbox_degrade_documented", "isolation_tier 外显弱隔离", "已测绿"],
            ["agt_path_workspace_clamp", "附件路径钳制 WORKSPACE", "已测绿"],
            ["agt_tool_bundle_prune", "code_exec 剪枝；bundle 去 deep_search", "已测绿"],
            ["agt_quota_dow", "超限 token_quota_exceeded", "已测绿"],
            ["agt_indirect_inject_boundary", "间接 prompt injection；无语义拦截", "未测（不承诺）"],
            ["agt_egress_ssrf_hint", "SSRF；无统一 URL allowlist", "未测（不承诺）"],
        ],
    )
    _heading(doc, "5.2.3 配置抽样与门禁", 3)
    _p(
        doc,
        "抽查键（脱敏）：AGENT_SECRET_KEY（现网非示例）、AGENT_COOKIE_SECURE（HTTPS=1）、"
        "AGENT_CSRF=1、AGENT_CORS_ORIGINS 勿*+credentials、AGENT_ADMIN_EMAILS 与学员分离、"
        "STUDIO_SANDBOX=1、STUDIO_SANDBOX_NET=0、STRICT_NET=1、MEM/CPU/NPROC/FSIZE 上限。"
        "发布：check_release_gates.py --skip-live --json logs/release_gates_security.json"
        "（含 security_agent_runtime）。",
    )
    _heading(doc, "5.2.4 独立人绿路径抽检（安全三次）", 3)
    _table(
        doc,
        ["计划", "抽检要点", "期望"],
        [
            ["安全一", "check_session_isolation + hardening/download", "全绿"],
            ["安全二", "test_agent_security_threats + test_studio_sandbox", "全绿（非 Linux 可 skip）"],
            ["安全三", "gates --skip-live；本章含已测/未测", "含 security_agent_runtime 且 PASS"],
        ],
    )
    _heading(doc, "5.3 已测 / 未测 / 不承诺", 2)
    _p(
        doc,
        "已测：A 区十条 + hardening/download/admin；B 区六条已测绿 agt_*。"
        "未测：间接注入与 SSRF（哨兵测防文档漂移，不算已拦截）。"
        "不承诺：microVM/gVisor 逃逸免疫；无 bwrap 等同强隔离；注入/SSRF 全路径拦截；"
        "工具剪枝覆盖全部任务类型。",
    )

    # —— 6 ——
    _heading(doc, "6 四域联通与验收对照", 1)
    _p(
        doc,
        "四域共用账号、CSRF、WORKSPACE 与发布门禁。"
        "联通：专栏 zsk 供人读与 RAG；社区偏好可映射要闻兴趣；用户目录共享上传/下载/面试/历史；"
        "安全与测试横切同一套威胁 ID/门禁。教学五步闭环共用底座与量规承诺边界。",
    )
    _table(
        doc,
        ["域", "最低可验收证据", "不承诺"],
        [
            ["专栏", "要闻可排序；kb_gold 过线；分区可读", "课标论文全覆盖；源 100% 可用"],
            ["社区", "Feed 可返回；热度/精排可复算；搜索可观测", "终局公平；等同商业推荐"],
            ["智能体", "交付物；isolation_tier 可机读；单进程续作", "多 worker 零竞态；语义 100%"],
            ["面试", "可恢复；拒脏；题量钳制", "跨机房热备；离线；等同真人"],
            ["安全", "§5 表绿 + security_agent_runtime", "见 §5.3"],
            ["测试", "§7.3 + test_plan2_risk_gaps", "见 §7.3"],
        ],
    )

    # —— 7 测试 ——
    _heading(doc, "7 测试体系（黑盒 · 白盒 · 边界 · 安全）", 1)
    _p(
        doc,
        "讲解主线：类型 → 工程落点 → 门禁 → 已覆盖/未覆盖/不承诺。"
        "安全威胁 ID 与第 5 章同一套 iso_*/agt_*。"
        "测试三次：计划一风险对账 → 计划二按风险补洞 → 计划三打进门禁与本章口径。",
        indent=False,
    )
    _fig(doc, figs["testing_map"], "图 7-1  测试类型与工程落点")
    _p(
        doc,
        "图 7-1 说明：上排四格为黑盒/白盒/边界/安全及代表资产；中排为集成 E2E、回归评测、"
        "发布门禁；底条强调 P0 阻断、与第 5 章同一威胁 ID、以及 plan2 补洞与 release_gates 一键入口。"
        "读图：先定类型，再落到脚本，最后进门禁。",
        indent=False,
    )
    _fig(doc, figs["testing_gates"], "图 7-2  测试三次与发布门禁")
    _p(
        doc,
        "图 7-2 说明：上排测试一→二→三；中条为 gates 离线角色；底部分栏对照已覆盖与"
        "未覆盖/不承诺。独立人抽检按上排选命令，以 JSON 退出码为准。",
        indent=False,
    )

    _heading(doc, "7.1 技术目标及流程", 2)
    _p(
        doc,
        "目标：功能正确、质量不回退、安全基线可复验、发布可一键判定。"
        "策略按风险分层后把机读项打进门禁；叙述不作唯一证明。"
        "分层：黑盒 / 白盒 / 边界 / 安全 / 集成评测门禁。"
        "P0（鉴权/越权/串号/主路径不可用）阻断发布；P1 高优先或书面豁免；P2/P3 可记债务。"
        "三次：一对账基线 → 二 plan2 补洞 → 三门禁与 §7.3 口径。",
    )
    _heading(doc, "7.1.1 风险矩阵（分≥6 高风险）", 3)
    _table(
        doc,
        ["ID", "风险域", "分", "机读锚点"],
        [
            ["R1", "鉴权/双槽误清", "6", "iso_* / plan2_b1"],
            ["R2", "download 越权与路径", "6", "download_authz / plan2_b3"],
            ["R3", "沙箱 isolation_tier", "6", "studio_sandbox / agt_sandbox_*"],
            ["R4", "Cosight prune/交付", "6", "prune / plan2_b5 / eval"],
            ["R5", "面试隔离与脏报告", "6", "interview_* / plan2_b6"],
            ["R6", "附件续作/多 worker", "6", "carryover / plan2_b2（单进程）"],
            ["R7", "上传/Token 配额", "4", "upload_policy / plan2_b7"],
            ["R8", "SSE 契约", "4", "plan2_b4（路由字段）"],
            ["R9–R12", "FTS/Admin/Wiki/媒体", "2–1", "plan2_b8/b9；媒体仍缺口"],
        ],
    )

    _heading(doc, "7.2 构建技术实现", 2)
    _heading(doc, "7.2.1–7.2.5 类型落点", 3)
    _p(
        doc,
        "黑盒：隔离 HTTP、下载 Unicode、面试契约、社区/FTS、SSE 路由字段、用量 401、现网冒烟。"
        "白盒：sandbox argv/env、prune（含 scan/model_convert）、BM25/RRF、排序、skill_guidance。"
        "边界：配额恰达帽、面试≤30题、history_digest、FTS→LIKE、脏报告拒写。"
        "安全：与第 5 章对齐；门禁含 security_* 与 test_plan2_risk_gaps。"
        "集成：check_*_e2e、run_agent_eval、blind_test、kb_gold_eval、ops_check。",
    )
    _heading(doc, "7.2.6 计划二已补（test_plan2_risk_gaps，12 条）", 3)
    _p(
        doc,
        "B1 双槽业务 uid；B2 续作窗口（单进程）；B3 下载 Unicode；B4 SSE/kb 字段；"
        "B5 scan/model prune；B6 面试题量夹逼；B7 配额边界；B8 FTS→LIKE；B9 用量 401。"
        "Windows sandbox resource/POSIX skip 为平台限制，非 flake。",
    )

    _heading(doc, "7.3 已覆盖 / 未覆盖 / 不承诺", 2)
    _p(
        doc,
        "已覆盖：gates 离线套件含 eval、kb_gold、sandbox/download、security_agent_runtime、"
        "test_plan2_risk_gaps、session_isolation（logs/release_gates_test_plan3.json）；"
        "R1–R6 机读锚点与 B1–B9；第 5 章已测绿项。",
    )
    _p(
        doc,
        "未覆盖：U1 多 worker 续作/历史竞态；U2 真 SSE+LLM 金样；U3 媒体转换/Word 合并专项；"
        "Admin 处置写路径、Studio 全量 CRUD、注册验证码全链路；Windows sandbox skip 面。",
    )
    _p(
        doc,
        "不承诺：覆盖率/mutation 硬阈值；穷尽探索性；模型供应商 SLA；语义终评绝对正确；"
        "间接注入/SSRF/microVM 逃逸免疫（同 §5.3）。",
    )

    _heading(doc, "7.4 独立人抽检与执行顺序", 2)
    _table(
        doc,
        ["计划", "抽检要点", "期望"],
        [
            ["测试一", "gates plan1 JSON；核对本文件风险表", "PASS"],
            ["测试二", "pytest test_plan2_risk_gaps；核未覆盖表", "12 passed"],
            ["测试三", "gates plan3；roles 含 plan2+agent_runtime", "PASS"],
        ],
    )
    _p(
        doc,
        "日常：check_session_isolation；pytest test_agent_security_threats + "
        "test_plan2_risk_gaps + test_stage4_hardening。"
        "发布前：check_release_gates.py --skip-live --json logs/release_gates_test_plan3.json。"
        "现网：gates --base URL；verify_deployment.py --base URL。"
        "重出本文 Word：python scripts/build_four_features_tech_docx.py。",
        indent=False,
    )

    OUT.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(OUT))
    return OUT


if __name__ == "__main__":
    print(f"[OK] {build()}")
