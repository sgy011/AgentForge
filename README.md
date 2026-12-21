# AgentForge 智能体工坊

**独立可部署智能体**：服务器只需完整 `agent/` + `.env` +（可选）`workspace` 数据。  
运行时靠 `vendor/` 与 `tools/`，**不依赖**同级 `transvsverter/`、`nw_znt/`。

独立部署步骤见 **[DEPLOY_SOLO.md](./DEPLOY_SOLO.md)**；宝塔终端见 **[DEPLOY_BT.md](./DEPLOY_BT.md)**。

## 能力

| 类别 | 工具 / 能力 |
| ---- | ----------- |
| 资源 | `convert_image`、`convert_audio`、`convert_model`、`scan_document`（纠偏+证书图/Word/PDF/MD/TXT/HTML） |
| 文档 | `merge_word_docs`、`fill_word_template`、`export_word_pdf`、`process_text`、`organize_knowledge`（`DOC_ENGINE` 分层双栈） |
| 资讯 | `get_today_news`（默认 [ai-news-daily](https://github.com/fuxin9257/ai-news-daily)，每条独立原文；可选 `topic=tmtpost`） |
| 知识库 | Wiki 问答：本地分块 + BM25/结构混合检索（`hybrid_local`）；`monitor_ai_knowledge` 多路信源入库 |
| 分析 | `analyze_project_or_resume`、能力雷达 |
| 数据集 | `make_image_dataset`、`split_dataset`、`check_dataset_task` |
| 创作空间 | 工作区读写 / 运行：`list_workspace_files`、`write_workspace_file`、`run_workspace_command` 等 |

账号使用本机 SQLite（`workspace/auth.db`，与原站分离）；登录页可直接注册。  
演示账号密码请在本地 `.env` 配置（见 `.env.example` 中 `SEED_USER_*`）；**勿把真实密钥提交到仓库**。

## 知识库 Wiki

本地 Markdown 维基，路径：`workspace/zsk/wiki/`。  
**学习入口**：[AI Wiki](/ai-wiki)（以 open-csai 体系化笔记为主干，四层分工为辅）。

| 路径 | 说明 |
| ---- | ---- |
| `curriculum/` | 学习路径与四层分工说明 |
| `05_open_csai/` | 主干教材（open-csai-wiki） |
| `06_ai_wiki/` | 工程补充（ai_wiki 精选） |
| `07_repo_wikis/` | DeepWiki 按需导入的代码 Wiki |
| `00_index.md` | 总索引（浏览入口） |
| `01_models/` | 研究博客（DeepMind / Google Research / BAIR / HF Blog） |
| `02_frameworks/` | GitHub AI 项目 README（仅 md） |
| `03_papers/` | arXiv / HF Daily Papers |
| `04_industry/` | 行业资讯（含 ai-news-daily） |
| `logs/ingest_log.md` | 摄入流水（不是正文） |
| `raw/` | 原始镜像；检索时 wiki 优先、自动去重 |

架构说明见 [`docs/ai-curriculum-kb.md`](./docs/ai-curriculum-kb.md)。

**问答方式**：对话中直接提问；系统用 `hybrid_local`（分块 + 命中摘录 + BM25/结构 RRF + 弱相关过滤）检索片段后作答，默认**不调用云端嵌入 API**。

**自我迭代闭环**：

| 步骤 | 接口 / 工具 | 说明 |
|------|-------------|------|
| 采集 | `POST /api/kb/monitor/run` · `monitor_ai_knowledge` | 多路信源入库（论文保留完整摘要 + 关键要点） |
| 质检 | `GET /api/kb/lint` · `lint_ai_knowledge` | 过薄/缺字段/重复/过期 → `wiki/logs/lint-report.md` |
| 评测 | `POST /api/kb/eval` · `eval_ai_knowledge` | 金标问答命中率（`zsk/.eval/gold_qa.json`） |
| 浓缩 | `POST /api/kb/condense` · `condense_ai_knowledge` | LLM 写「浓缩要点（自动）」，审计见 `condense_audit.md` |
| 反馈 | `POST /api/kb/feedback` · `feedback_ai_knowledge` | 有用/无用写入 `.feedback/feedback.jsonl` |

浏览入口：`workspace/zsk/wiki/00_index.md`。信源列表：`GET /api/kb/monitor/sources`。

可选环境变量：

- `AGENT_KB_SEARCH_MODE=hybrid_local`（默认）
- `AGENT_KB_DAILY_QUOTA_PAPERS=4` / `_BLOGS=3` / `_GITHUB=3` / `_ARTICLES=3`：每日每信源新入库上限
- `AGENT_KB_EXCLUDE_THIN=1`：`depth=thin` 不参与检索（文件保留，可后浓缩）
- `AGENT_KB_STALE_DAYS=90`：超过天数结构分强降权（×0.35）
- `AGENT_KB_MIN_SCORE_RATIO=0.55`：引用相对 top 分门槛
- `AGENT_KB_VECTOR=1`：本地 Chroma 可用时附加向量通道
- `AGENT_KB_INDEX_TTL=120`：索引缓存秒数
- `AI_KB_SCHEDULE=1`：启用定时（默认开）；`AI_KB_WEEKLY=mon:00:00` 周更论文/博客/GitHub；`AI_NEWS_DAILY_AT=1:00` 日更今日动态

`GET /api/meta` → `kb_search_mode` / `ai_kb_sources`。

## 双模式：单智能体 / Co-Sight

聊天页可切换 **单智能体**（默认）与 **Co-Sight 多智能体**（Planner + Actor）。

- 默认模式：`AGENT_DEFAULT_MODE=single`（见 `.env.example`）
- **运行时已内置**于 `vendor/cosight/`；**不依赖**外置 `Co-Sight` 仓库
- 新闻简报强制走 `get_today_news`（单步、禁用广搜汇总页）
- Actor 原生 skills 默认挂入；`TAVILY_API_KEY` / `GOOGLE_API_KEY` / `YOUTUBE_API_KEY` 可增强搜索
- 完整 MCP：`COSIGHT_ENABLE_MCP=1`，脚本在 `vendor/cosight/tools/`
- 依赖：`pip install -r requirements-cosight.txt`
- 探测：`GET /api/meta` → `cosight_available` / `cosight_reason`
- 请求：`POST /api/chat/stream` body 带 `"mode": "cosight"` 或 `"single"`

`vendor/cosight` 缺失或导入失败时，单智能体仍可用。

## 本地开发

```bash
cd agent
python -m pip install -r requirements-dev.txt
copy .env.example .env
# 编辑 .env，填写 KIMI_API_KEY（推荐 kimi-k2.6）或 DSZ_KEY / DASHSCOPE_API_KEY
python scripts/check_deploy_ready.py
python scripts/smoke_independent.py
python app.py
```

浏览器：http://127.0.0.1:5100（或双击 `start.bat`）。

## 生产部署（阿里云轻量 + 宝塔）

**推荐**：宝塔 → **Python 项目管理器** → **添加项目**（详见 [DEPLOY_BT.md](./DEPLOY_BT.md)）。

| 字段 | 值 |
|------|-----|
| 路径 | `/www/wwwroot/agent` |
| Python | 3.11.x |
| 框架 | fastapi |
| 启动 | uvicorn `asgi:app`，端口 `5100`（或 gunicorn + UvicornWorker） |
| 依赖 | 勾选安装（根目录 `requirements.txt` 已是轻量清单） |

终端兜底：

```bash
cd /www/wwwroot/agent
# 编辑 .env：对话填 DSZ_KEY（DeepSeek），视觉保留 KIMI_API_KEY；AGENT_HOST=0.0.0.0
chmod +x *.sh
bash run_prod.sh --daemon
```

本机打包上传包（不含 `.env` 密钥）：

```bash
python scripts/pack_deploy.py
```

## 目录

```
agent/
  app.py / asgi.py       # FastAPI / ASGI 入口
  wsgi.py                # 兼容入口（转发 asgi:app）
  vendor/                # 内嵌能力（部署必备）
  tools/ core/ services/ static/
  workspace/
    zsk/wiki/            # 知识库 Wiki（00_index.md 为入口）
    zsk/raw/             # 原始镜像
    kb_chroma/           # 可选向量库
    auth.db / uploads / downloads /
```
