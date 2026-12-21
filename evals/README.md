# Agent Evals（四维闭环）

离线可复现的智能体评测层：用**轨迹指标**约束工具选择，用 **L0 交付验收**（`cosight_verify`）约束结果形态，不依赖在线 LLM。

## 四维要点如何落地

| 维度 | 含义 | 本仓库落点 |
|------|------|------------|
| 意图对齐 | 问题该不该导出 / 新闻 / 闲聊 | 用例 `question` + `expect.want_files` / `news`；在线由桥接意图信号拼 `build_live_expect` |
| 工具轨迹 | 选对工具、顺序、禁选 | `services/agent_eval.py`：EM / Inclusion / Order / Forbid |
| 交付验收 | 有文件、扩展名、非空回复 | `cosight_verify.verify_delivery`（L0） |
| 回归闸门 | CI / 运维可独立跑 | `evals/regression` + `evals/capability`；`expect_fail`；每周 `ops_check` |

## 目录

```
evals/
  README.md
  regression/cases.jsonl   # 闸门样例（含故意失败）
  capability/cases.jsonl   # 能力覆盖（聊天/新闻/导出/扫描/分析/填表）
```

## 用例字段

```json
{
  "id": "export_docx_must_file",
  "suite": "regression",
  "mode": "cosight",
  "expect_fail": false,
  "question": "……",
  "expect": {
    "want_files": true,
    "exts": [".docx"],
    "tools_exact": ["a", "b"],
    "tools_must": ["scan_document"],
    "tools_any_of": [["md_to_docx", "template_fill"]],
    "tools_order": [["analyze_project_or_resume", "md_to_docx"]],
    "forbid_tools": ["deep_search"],
    "news": false
  },
  "fixture": {
    "reply": "……",
    "tool_trace": [{"tool": "md_to_docx", "ok": true}],
    "files": [{"name": "讲义.docx", "size": 8192}]
  }
}
```

故意失败样例标 `"expect_fail": true`：实际 FAIL 表示闸门生效；若误 PASS，套件整体 `ok=false`。

## 运行

```bash
# 本机 / CI 门禁（修改二完成标准）
python scripts/run_agent_eval.py --suite regression --strict --json logs/agent_eval_regression.json
python scripts/run_agent_eval.py --suite capability --strict --json logs/agent_eval_capability.json

# 单条
python scripts/run_agent_eval.py --id export_docx_must_file

pytest tests/test_agent_eval.py -q
```

`--strict`：存在「非 expect_fail 却 FAIL」或「expect_fail 却 PASS」时退出码 1。  
报告 JSON 可供第三人复跑对照；摘要也可写入 `docs/agent_eval_report.md`。

运维（每周及更长周期）：

```bash
python scripts/ops_check.py --scope weekly --no-mail
```

### 与五步矩阵的对应（修改二）

| 矩阵路径 | 用例 id（节选） |
| --- | --- |
| 问·闲聊无文件 / 新闻 / 导出 L0 | `chat_no_file_ok` · `news_brief_*` · `export_*` |
| 问·知识库优先问答 | `kb_tutor_answer_ok` · `kb_qa_forbid_orphan_export` |
| 问·KB 金标工具 | `cap_kb_eval_tool` |
| 读·今日动态（经资讯工具） | `cap_get_today_news_must` |
| 做·简历/分析/讲义整理 | `resume_docx_deliverable` · `cap_resume_docx` · `cap_organize_knowledge_html` |
| 空壳交付闸门 | `export_shell_docx_fail` · `cap_tiny_html_shell_fail` |

未纳入本套件（非轨迹/L0 或属红项）：专栏 page HTTP、社区 README 金标、面试前后测——见修改三/五，不在本层冒充已验收。

## 与在线链路的关系

- **离线**：fixture → 轨迹分 + L0；`--strict` 依赖 `expect_fail` 口径。
- **在线影子**：`AGENT_EVAL_SHADOW=1` 时发出 `eval_shadow` SSE，并追加写入：
  - `workspace/logs/agent_eval_shadow.jsonl`（可用 `AGENT_EVAL_SHADOW_LOG` 覆盖）
  - `activity_events`：`agent.eval.shadow`
  不进决策、不改回复。
- **L1 语义**（`COSIGHT_L1_VERIFY`）：产品侧开关，不阻塞本评测。

```bash
set AGENT_EVAL_SHADOW=1   # Windows
export AGENT_EVAL_SHADOW=1
```

## 扩展

1. 在 `evals/<suite>/` 下新增 `.jsonl` 行；坏样例加 `"expect_fail": true`。
2. 新指标写在 `services/agent_eval.py`，保持无副作用、可单测。
3. 意图分类优先复用现有 `*_intent` / skill guidance 测试，勿在 eval 里重写路由逻辑。
