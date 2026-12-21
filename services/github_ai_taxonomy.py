# -*- coding: utf-8 -*-
"""GitHub AI 项目功能分类（用于 02_frameworks 分目录存放与侧栏分组）。"""
from __future__ import annotations

import re
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

# 目录 slug → 中文名（侧栏展示顺序）
CATEGORIES: List[Tuple[str, str]] = [
    ("agent", "智能体"),
    ("llm-training", "模型训练与微调"),
    ("serving", "推理与服务"),
    ("ml-library", "机器学习库"),
    ("data-pipeline", "数据与文档"),
    ("tools", "开发工具"),
    ("apps", "应用与垂直领域"),
    ("awesome", "精选列表"),
    ("other", "其他"),
]

CATEGORY_LABELS: Dict[str, str] = {k: v for k, v in CATEGORIES}
CATEGORY_ORDER: Dict[str, int] = {k: i for i, (k, _) in enumerate(CATEGORIES)}
_LABEL_TO_SLUG: Dict[str, str] = {v: k for k, v in CATEGORIES}

# 禁止作为前台分类的目录名
_BLOCKED_DIRS = frozenset({"admin", "人工精选"})

# (slug, 关键词) — 命中 title/summary/repo 即归类；先匹配先生效
_RULES: List[Tuple[str, List[str]]] = [
    (
        "agent",
        [
            "agent",
            "multi-agent",
            "autogen",
            "crewai",
            "hermes",
            "nexent",
            "orchestrat",
            "tool-use",
            "function calling",
        ],
    ),
    (
        "llm-training",
        [
            "unsloth",
            "finetune",
            "fine-tune",
            "fine tune",
            "lora",
            "qlora",
            "axolotl",
            "llamafactory",
            "llama-factory",
            "train llm",
            "training llm",
            "peft",
            "sft",
            "微调",
            "模型训练",
        ],
    ),
    (
        "serving",
        [
            "vllm",
            "sglang",
            "tensorrt-llm",
            "inference",
            "serving",
            "pipeline engine",
            "rocketride",
            "openai-compatible",
            "推理服务",
        ],
    ),
    (
        "ml-library",
        [
            "xgboost",
            "catboost",
            "lightgbm",
            "scikit-learn",
            "sklearn",
            "gradient boosting",
            "decision tree",
            "machine learning library",
            "机器学习库",
        ],
    ),
    (
        "data-pipeline",
        [
            "unstructured",
            "document parse",
            "pdf",
            "etl",
            "chunking",
            "data pipeline",
            "ingest",
            "structured data",
            "文档",
            "数据处理",
        ],
    ),
    (
        "tools",
        [
            "monitor",
            "token usage",
            "devtools",
            "debugger",
            "observability",
            "widget",
            "cli tool",
            "开发工具",
        ],
    ),
    (
        "awesome",
        ["awesome-", "awesome ", "curated list", "list of", "精选列表"],
    ),
    (
        "apps",
        [
            "reader",
            "chatbot",
            "desktop app",
            "end-user",
            "可视化",
            "小说",
            "application",
            "yolo",
            "yolov",
            "opencv",
            "detection",
            "object detect",
            "识别",
            "检测",
            "无人机",
            "uav",
            "drone",
            "农业",
            "玉米",
            "垂直",
            "应用",
        ],
    ),
]

# 磁盘上常见中文目录名 → 内容关键词（用于自动归入已有类别）
_FOLDER_HINTS: Dict[str, List[str]] = {
    "新媒体": ["新媒体", "短视频", "公众号", "自媒体", "内容运营", "小红书", "抖音"],
    "提示词指南": ["提示词", "prompt", "prompting", "提示工程"],
    "写作": ["写作", "文案", "撰稿", "writing", "小说"],
    "解决方案": ["解决方案", "solution", "落地案例"],
    "机器学习基础": ["机器学习基础", "ml basics", "入门机器学习"],
    "数据与文档": ["数据与文档", "文档", "pdf", "etl", "chunking"],
    "模型训练与微调": ["微调", "finetune", "lora", "训练"],
    "应用与垂直领域": ["应用", "垂直", "识别", "yolo", "检测"],
    "开发工具": ["开发工具", "devtools", "cli", "debugger"],
}


def classify_github_project(
    *,
    title: str = "",
    summary: str = "",
    language: str = "",
    url: str = "",
) -> str:
    """根据仓库名 / 简介归入功能类型，返回目录 slug。"""
    blob = " ".join(
        [
            title or "",
            summary or "",
            language or "",
            url or "",
        ]
    ).lower()
    blob = re.sub(r"\s+", " ", blob)
    for slug, keys in _RULES:
        for k in keys:
            if k.lower() in blob:
                return slug
    return "other"


def label_of_category(slug: str) -> str:
    return CATEGORY_LABELS.get(slug, slug)


def _norm(s: str) -> str:
    return re.sub(r"\s+", "", (s or "").strip().lower())


def _safe_dir_name(name: str) -> str:
    s = re.sub(r"[^\w\u4e00-\u9fff\-]+", "-", (name or "").strip(), flags=re.UNICODE)
    s = re.sub(r"-{2,}", "-", s).strip("-_")
    return s[:48]


def _slug_of_dir(name: str) -> Optional[str]:
    if name in CATEGORY_LABELS:
        return name
    return _LABEL_TO_SLUG.get(name)


def _hints_for_dir(name: str) -> List[str]:
    """合并目录名、中文标签、规则关键词，供已有类别打分。"""
    out: List[str] = []
    out.extend(_FOLDER_HINTS.get(name) or [])
    label = CATEGORY_LABELS.get(name) or ""
    if label:
        out.append(label)
        out.extend(_FOLDER_HINTS.get(label) or [])
    slug = _slug_of_dir(name)
    if slug:
        out.append(slug)
        for s, keys in _RULES:
            if s == slug:
                out.extend(keys)
                break
        lab = CATEGORY_LABELS.get(slug) or ""
        if lab:
            out.append(lab)
            out.extend(_FOLDER_HINTS.get(lab) or [])
    # 去重保序
    seen = set()
    uniq: List[str] = []
    for h in out:
        k = (h or "").strip().lower()
        if not k or k in seen:
            continue
        seen.add(k)
        uniq.append(h)
    return uniq


def _score_existing_dirs(blob: str, existing: Sequence[str]) -> Optional[str]:
    """在已有目录中按内容关键词打分，返回最高分目录。"""
    if not existing:
        return None
    blob_l = (blob or "").lower()
    best: Optional[str] = None
    best_score = 0
    for name in existing:
        if name in _BLOCKED_DIRS:
            continue
        score = 0
        if len(name) >= 2 and name.lower() in blob_l:
            score += 12
        for h in _hints_for_dir(name):
            hl = h.lower()
            if len(hl) >= 2 and hl in blob_l:
                score += 3 if len(hl) < 6 else 5
        if score > best_score:
            best, best_score = name, score
    return best if best_score > 0 else None


def _fallback_existing(existing: Sequence[str]) -> str:
    """已有类别兜底：优先 other/其他，否则按标准顺序取第一个。"""
    existing_set = set(existing)
    for fb in ("other", "其他"):
        if fb in existing_set:
            return fb

    def _ord(n: str) -> Tuple[int, str]:
        slug = _slug_of_dir(n) or n
        return (CATEGORY_ORDER.get(slug, 99), n.lower())

    return sorted(existing, key=_ord)[0]


def _map_category_to_existing(cat: str, existing: Sequence[str]) -> Optional[str]:
    """把填写的分类名映射到已有目录；映不上则 None（不新建）。"""
    if not cat or not existing:
        return None
    existing_set = set(existing)
    for e in existing:
        if e == cat or _norm(e) == _norm(cat):
            return e
    if cat in CATEGORY_LABELS:
        label = CATEGORY_LABELS[cat]
        if cat in existing_set:
            return cat
        if label in existing_set:
            return label
    if cat in _LABEL_TO_SLUG:
        slug = _LABEL_TO_SLUG[cat]
        if slug in existing_set:
            return slug
        if cat in existing_set:
            return cat
    for e in existing:
        if cat in e or e in cat:
            return e
        label = CATEGORY_LABELS.get(e) or ""
        if label and (cat in label or label in cat or _norm(cat) == _norm(label)):
            return e
    return None


def resolve_code_category_dir(
    *,
    title: str = "",
    summary: str = "",
    category: str = "",
    existing_dirs: Optional[Iterable[str]] = None,
) -> str:
    """解析项目跟踪落盘目录。

    - 永不返回 admin
    - 有已有类别时：只落入这些目录，不新建分类
    - 未填 / 映不上：按内容在已有类别中打分归入
    """
    existing = [
        d
        for d in (list(existing_dirs) if existing_dirs is not None else [])
        if d and d not in _BLOCKED_DIRS and not str(d).startswith(".")
    ]
    existing_set = set(existing)
    cat = (category or "").strip()
    blob = f"{title or ''} {summary or ''}"

    if existing:
        if cat and _norm(cat) not in {_norm(x) for x in _BLOCKED_DIRS}:
            mapped = _map_category_to_existing(cat, existing)
            if mapped:
                return mapped
        # 按内容在已有类别中选
        hit = _score_existing_dirs(blob, existing)
        if hit:
            return hit
        slug = classify_github_project(title=title, summary=summary)
        label = CATEGORY_LABELS.get(slug, slug)
        if slug in existing_set:
            return slug
        if label in existing_set:
            return label
        return _fallback_existing(existing)

    # 尚无任何分类目录：才退回标准 slug（首次落盘）
    if cat and _norm(cat) not in {_norm(x) for x in _BLOCKED_DIRS}:
        if cat in CATEGORY_LABELS:
            return cat
        if cat in _LABEL_TO_SLUG:
            return _LABEL_TO_SLUG[cat]
        safe = _safe_dir_name(cat)
        if safe and safe not in _BLOCKED_DIRS:
            return safe
    slug = classify_github_project(title=title, summary=summary)
    return slug if slug not in _BLOCKED_DIRS else "other"


def resolve_frontier_target(
    *,
    title: str = "",
    summary: str = "",
    category: str = "",
    existing_paper_subs: Optional[Iterable[str]] = None,
    existing_model_subs: Optional[Iterable[str]] = None,
) -> Tuple[str, str]:
    """动态前沿落盘：(父目录, 子目录)。优先已有子目录，永不使用 admin。"""
    papers = [
        d
        for d in (list(existing_paper_subs) if existing_paper_subs is not None else ["zh"])
        if d and d not in _BLOCKED_DIRS and not str(d).startswith(".")
    ]
    models = [
        d
        for d in (list(existing_model_subs) if existing_model_subs is not None else ["cn_blogs"])
        if d and d not in _BLOCKED_DIRS and not str(d).startswith(".")
    ]
    cat = (category or "").strip()
    blob = f"{title or ''} {summary or ''}".lower()

    def _pick(cands: Sequence[str], preferred: Sequence[str]) -> Optional[str]:
        if not cands:
            return None
        for p in preferred:
            if p in cands:
                return p
        return cands[0]

    if cat and _norm(cat) not in {_norm(x) for x in _BLOCKED_DIRS}:
        if cat in ("zh", "开放论文", "论文", "论文速递") or "论文" in cat:
            sub = _pick(papers, ["zh", "开放论文"]) or "zh"
            return "03_papers", sub
        if cat in ("cn_blogs", "中文博客", "博客", "研究博客") or "博客" in cat:
            sub = _pick(models, ["cn_blogs", "中文博客"]) or "cn_blogs"
            return "01_models", sub
        mapped_p = _map_category_to_existing(cat, papers)
        if mapped_p:
            return "03_papers", mapped_p
        mapped_m = _map_category_to_existing(cat, models)
        if mapped_m:
            return "01_models", mapped_m

    if any(k in blob for k in ("博客", "blog", "访谈", "newsletter")):
        sub = _pick(models, ["cn_blogs", "中文博客"]) or "cn_blogs"
        return "01_models", sub
    sub = _pick(papers, ["zh", "开放论文"]) or "zh"
    return "03_papers", sub
