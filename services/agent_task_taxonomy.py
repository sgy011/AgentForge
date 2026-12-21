# -*- coding: utf-8 -*-
"""智能体执行任务归类：相近意图合并为同一任务类型，便于管理端 Top 统计。"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

# 稳定 id → 展示名（相近任务已合并到同一 id）
TASK_LABELS: Dict[str, str] = {
    "project_analyze": "项目 / 代码分析",
    "resume_optimize": "简历优化改写",
    "resume_review": "简历分析点评",
    "interview_questions": "面试 / 答辩出题",
    "interview_sim": "模拟面试通话",
    "doc_scan_ocr": "文档扫描 / OCR",
    "template_fill": "按模板编写 / 填表",
    "doc_process": "文稿处理 / 转 Word",
    "image_convert": "图片转换 / 增强",
    "audio_convert": "音频转换",
    "model_convert": "模型格式转换",
    "dataset_make": "图片数据集制作",
    "dataset_split": "数据集划分",
    "knowledge_org": "知识整理 / 讲义",
    "ai_news": "AI 资讯简报",
    "image_gen": "文生图 / 配图",
    "vision": "视觉理解",
    "studio_project": "创作空间协作",
    "qa_chat": "知识问答对话",
    "multi_agent": "多智能体综合任务",
    "kb_iterate": "专栏迭代反馈",
    "other_make": "其他制作任务",
}

# 规则按优先级：先匹配更具体的制作类，再落到问答 / 多智能体
_RULES: List[Tuple[str, Tuple[str, ...]]] = (
    (
        "resume_optimize",
        (
            "优化简历", "简历优化", "改写简历", "润色简历", "重写简历",
            "polish resume", "rewrite resume", "optimize resume",
        ),
    ),
    (
        "resume_review",
        (
            "简历分析", "分析简历", "点评简历", "诊断简历", "审阅简历",
            "resume review", "resume_review",
        ),
    ),
    (
        "interview_questions",
        (
            "面试题", "出面试题", "答辩题", "面试出题", "模拟答辩题",
            "analysis_type=interview",
        ),
    ),
    (
        "interview_sim",
        ("模拟面试", "面试通话", "开始面试", "interview_call", "defense"),
    ),
    (
        "project_analyze",
        (
            "分析项目", "项目分析", "代码分析", "分析代码", "项目评审",
            "代码评审", "评估项目", "analyze_project", "code review",
            "分析仓库", "分析工程", "分析源码",
        ),
    ),
    (
        "doc_scan_ocr",
        (
            "scan_document", "扫描全能王", "拍照转", "图片转word", "图片转pdf",
            "识别文字", "证件扫描", "ocr", "扫描成", "扫描成文档", "证书扫描",
        ),
    ),
    (
        "template_fill",
        (
            "按模板编写", "按模板填写", "按模板处理", "模板填充", "填模板",
            "模板编写", "模板填写", "fill_word_template", "模板文档",
        ),
    ),
    (
        "doc_process",
        (
            "转成word", "转word", "导出word", "md转word", "markdown转word",
            "文稿清理", "文稿摘要", "改写文稿", "process_text", "to_word",
            "合并word", "合并文档",
        ),
    ),
    (
        "image_convert",
        (
            "convert_image", "转成jpg", "转成png", "转成 jpeg", "图片修复",
            "数据增强", "图像增强", "格式转换", "zip转图",
        ),
    ),
    (
        "audio_convert",
        ("convert_audio", "音频转", "转成mp3", "转成wav", "转码音频"),
    ),
    (
        "model_convert",
        (
            "convert_model", "模型转换", "导出onnx", "转onnx", "转tflite",
            "export onnx", ".pt转", ".pth转",
        ),
    ),
    (
        "dataset_split",
        (
            "划分数据集", "数据集划分", "split_dataset", "train/val",
            "train/val/test", "8:2划分",
        ),
    ),
    (
        "dataset_make",
        (
            "make_image_dataset", "图片数据集", "爬取图片", "爬图", "做数据集",
            "抓取并清洗", "数据集制作",
        ),
    ),
    (
        "knowledge_org",
        (
            "知识整理", "整理试卷", "整理学习资料", "学习讲义", "organize_knowledge",
            "考点梳理", "系统学习讲义", "应试讲义",
        ),
    ),
    (
        "ai_news",
        (
            "今日资讯", "资讯摘要", "ai资讯", "ai新闻", "新闻简报",
            "ai-news-daily", "钛媒体", "软盟快报",
        ),
    ),
    (
        "image_gen",
        (
            "generate_image", "文生图", "生成图片", "画一张", "配图", "示意图",
        ),
    ),
    (
        "kb_iterate",
        ("专栏反馈", "专栏迭代", "kb_iterate", "wiki反馈"),
    ),
    (
        "studio_project",
        ("创作空间", "项目工作区", "user_project", "workspace项目"),
    ),
)


def _norm_text(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip()).lower()


def classify_agent_task(
    text: str = "",
    *,
    mode: str = "",
    source: str = "",
    hint: str = "",
) -> Tuple[str, str]:
    """将用户话术 / 模式 / 调用来源归并为相近任务类型。"""
    blob = " ".join(
        x for x in (_norm_text(text), _norm_text(hint), _norm_text(source), _norm_text(mode)) if x
    )
    src = _norm_text(source)
    mode_l = _norm_text(mode)

    if src.startswith("interview") or mode_l in ("interview", "defense"):
        # 无更多文本时：defense/interview 会话算模拟面试
        if not text and not hint:
            return "interview_sim", TASK_LABELS["interview_sim"]
    if src == "vision":
        return "vision", TASK_LABELS["vision"]
    if src == "kb_iterate":
        return "kb_iterate", TASK_LABELS["kb_iterate"]

    for tid, keys in _RULES:
        for k in keys:
            if k.lower() in blob:
                return tid, TASK_LABELS[tid]

    # 简历 / 分析 弱规则（关键词拆开出现）
    if "简历" in blob or "resume" in blob:
        if any(k in blob for k in ("优化", "改写", "润色", "重写", "polish", "rewrite")):
            return "resume_optimize", TASK_LABELS["resume_optimize"]
        return "resume_review", TASK_LABELS["resume_review"]
    if "分析" in blob and any(
        k in blob for k in ("项目", "代码", "工程", "仓库", "源码", "zip", ".zip")
    ):
        return "project_analyze", TASK_LABELS["project_analyze"]
    if any(k in blob for k in ("扫描", "ocr", "识别文字", "拍照")):
        return "doc_scan_ocr", TASK_LABELS["doc_scan_ocr"]
    if any(k in blob for k in ("模板", "填表", "fill_word")):
        return "template_fill", TASK_LABELS["template_fill"]

    if mode_l in ("cosight", "multi", "multi_agent") or src.startswith("cosight"):
        return "multi_agent", TASK_LABELS["multi_agent"]

    # 制作类兜底（命中通用制作词但未落入上列）
    make_keys = (
        "转换", "转成", "导出", "打包", "zip", "生成", "制作", "爬取", "划分",
        "增强", "合并", "扫描", "整理",
    )
    if any(k in blob for k in make_keys):
        return "other_make", TASK_LABELS["other_make"]

    return "qa_chat", TASK_LABELS["qa_chat"]


def label_of(task_id: str) -> str:
    tid = (task_id or "").strip()
    return TASK_LABELS.get(tid) or tid or TASK_LABELS["qa_chat"]


def all_task_types() -> List[Dict[str, str]]:
    return [{"id": k, "name": v} for k, v in TASK_LABELS.items()]
