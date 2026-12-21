# scripts 目录说明

按用途选用；**种子数据脚本已保留**（`seed_*`）。过时压测/一次性调试脚本已清理。

## 种子数据（保留）

| 脚本 | 用途 |
|------|------|
| `seed_community_demo_data.py` | 社区演示帖 |
| `seed_community_github.py` | 社区 GitHub 项目帖 |
| `seed_realistic_cohort.py` | 真实感用户队列 |
| `seed_admin_dashboard_realism.py` | 管理看板演示数据 |
| `seed_today_usage_top.py` | 今日用量榜 |
| `seed_task_counts_80_300.py` | 任务计数填充 |
| `seed_wiki_feedback_quality.py` | Wiki 反馈样例 |
| `normalize_admin_demo_data.py` | 后台演示数据归一 |
| `normalize_usernames_nick.py` | 用户昵称归一 |

> 仅在演示/开发环境使用，勿对生产库乱跑。

## 发布 / 运维

- `pack_deploy.py` · `release.sh` · `deploy_agent.sh` · `_remote.py`
- `backup.sh` · `restore_drill.py` · `ops_check.py` · `export_ops_metrics_7d.py`
- `server_hardening.sh` · `enable_https.sh` · `setup_runtime_env.sh` · `gen_lock.sh`
- `verify_deployment.py` · `verify_security_hardening.py` · `check_deploy_ready.py` · `check_release_gates.py`

## 冒烟 / 门禁 / E2E（`check_*` · `smoke_*`）

对**已启动服务**做检查。常用入口：

```bash
python scripts/check_release_gates.py
python scripts/full_function_smoke.py http://127.0.0.1:5100
python scripts/run_agent_eval.py --suite regression --strict
```

其余 `check_*_e2e.py`、`smoke_*.py`、`check_sandbox.py` 等按需单跑。

## 知识库

- `ingest_kb.py` · `ingest_zsk_to_db.py` · `sync_kb_to_server.py`
- `repair_github_kb.py` · `reorg_github_ai_categories.py`

## 质量 / 评测

- `run_agent_eval.py` · `run_blind_test.py`
- `qa_agent_feature_quality.py` · `qa_agent_fill_quality.py`
- `audit_agent_tools.py` · `eval_community_feed.py` · `train_community_ranker.py`

## 文档生成

- `build_user_guide_html.py` · `build_user_guide_docx_html.py`
- `build_four_features_tech_docx.py` · `_four_features_diagrams.py`

## 单元测试（不在本目录）

```bash
pytest tests/ -q
```

用例与评测数据见 `tests/`、`evals/`。
