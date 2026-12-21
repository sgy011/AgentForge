# -*- coding: utf-8 -*-
from services.agent_task_taxonomy import classify_agent_task


def test_similar_resume_tasks_merge():
    a, _ = classify_agent_task("请优化我的简历")
    b, _ = classify_agent_task("帮我改写一下这份简历")
    c, _ = classify_agent_task("润色简历内容")
    assert a == b == c == "resume_optimize"


def test_similar_project_analyze_merge():
    a, la = classify_agent_task("分析这个项目")
    b, _ = classify_agent_task("帮我做代码评审", mode="cosight")
    assert a == b == "project_analyze"
    assert "项目" in la or "代码" in la


def test_scan_and_qa():
    tid, label = classify_agent_task("把这张拍照扫描成 PDF")
    assert tid == "doc_scan_ocr"
    tid2, _ = classify_agent_task("什么是注意力机制")
    assert tid2 == "qa_chat"
    tid3, _ = classify_agent_task("", mode="cosight")
    assert tid3 == "multi_agent"
