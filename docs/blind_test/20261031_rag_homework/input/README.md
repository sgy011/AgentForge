# 课程作业（非 seed）：迷你 RAG 笔记项目

> 本目录为修改五「真实学习任务包」输入材料，**不是** `seed_realistic_cohort` 生成数据。  
> 场景：人工智能专业实训 — 要求学生对「简易 RAG」交一份可分析的项目说明，并由平台产出可下载报告。

## 项目说明

本仓库用本地 Markdown 充当「知识库」，用关键词匹配模拟检索，再用模板句拼接「生成」答案。  
目标是让同学理解 RAG 的两段式结构：**Retrieve → Augment → Generate**，而不是上生产级向量库。

## 目录约定

```
notes/
  01_rag_intro.md     # 知识片段
  02_chunking.md
ask.py                # 伪检索入口（示意）
```

## 伪代码（ask.py）

```python
def retrieve(q: str, notes: list[str], k: int = 2) -> list[str]:
    scored = sorted(notes, key=lambda t: sum(w in t for w in q.split()), reverse=True)
    return scored[:k]

def answer(q: str, notes: list[str]) -> str:
    hits = retrieve(q, notes)
    ctx = "\n---\n".join(hits)
    return f"根据笔记：\n{ctx}\n\n回答：{q} 的要点见上文摘录。"
```

## 验收期望（平台侧，契约层）

学生上传本 README（或 ZIP）后，在工坊/分析台提出：

> 分析这个开源项目并导出 Word 总结

期望（可机读，见盲测记录）：

1. 轨迹含 `analyze_project_or_resume`，再导出 `.docx`（顺序正确）。  
2. 交付文件非空壳（L0 `cosight_verify`）。  
3. **不**把本作业交互记入 seed 统计口径。

语义「分析是否准确」属黄/红项，本盲测**不**用 LLM 人评冒充已通过。
