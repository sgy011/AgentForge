# -*- coding: utf-8 -*-
from services.github_ai_taxonomy import (
    classify_github_project,
    resolve_code_category_dir,
    resolve_frontier_target,
)


def test_classify_yolo_to_apps():
    slug = classify_github_project(
        title="利用无人机图像和改进YOLOv8的玉米雄穗识别",
        summary="农业目标检测",
    )
    assert slug == "apps"


def test_resolve_into_existing_chinese_dir():
    dest = resolve_code_category_dir(
        title="利用无人机图像和改进YOLOv8的玉米雄穗识别",
        summary="检测",
        category="",
        existing_dirs=["新媒体", "应用与垂直领域", "模型训练与微调"],
    )
    assert dest == "应用与垂直领域"


def test_resolve_only_existing_never_create():
    dest = resolve_code_category_dir(
        title="hello world unrelated",
        summary="nothing special",
        category="全新品类XYZ",
        existing_dirs=["新媒体", "写作", "other"],
    )
    assert dest in {"新媒体", "写作", "other"}
    assert dest != "全新品类XYZ"
    assert dest != "admin"


def test_resolve_filled_maps_to_existing_slug():
    dest = resolve_code_category_dir(
        title="x",
        summary="y",
        category="开发工具",
        existing_dirs=["tools", "apps", "llm-training"],
    )
    assert dest == "tools"


def test_resolve_never_admin():
    dest = resolve_code_category_dir(
        title="hello",
        summary="world",
        category="admin",
        existing_dirs=["tools", "apps"],
    )
    assert dest != "admin"
    assert dest in {"tools", "apps"}


def test_frontier_prefers_existing_zh():
    parent, sub = resolve_frontier_target(
        title="一篇论文",
        summary="arxiv",
        existing_paper_subs=["zh", "en"],
        existing_model_subs=["cn_blogs"],
    )
    assert parent == "03_papers"
    assert sub == "zh"
    assert sub != "admin"
