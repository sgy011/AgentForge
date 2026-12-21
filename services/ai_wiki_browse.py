# -*- coding: utf-8 -*-
"""学习专栏浏览：以 open-csai 体系化笔记为主，辅层为补充；界面中文命名。"""
from __future__ import annotations

import logging
import re
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

# 每日动态后台刷新限频（跨请求）
_REFRESH_LOCK = threading.Lock()
_REFRESH_STATE: Dict[str, Any] = {"at": 0.0}

# 顶栏专栏（中文，无英文 id 暴露给前端时用中文 name）
# 顺序：基础知识、大模型在最前，其后为要闻 / 项目跟踪 / 动态前沿
SECTIONS: Dict[str, Dict[str, Any]] = {
    "base": {
        "id": "base",
        "name": "基础知识",
        "role": "主干",
        "blurb": "数学、人工智能与计算机基础。",
        "root": "05_open_csai/base",
        "entry": "05_open_csai/base/index.md",
        "primary": True,
    },
    "llm": {
        "id": "llm",
        "name": "大模型",
        "role": "主干",
        "blurb": "基础设施、模型开发、服务与应用。",
        "root": "05_open_csai/llm",
        "entry": "05_open_csai/llm/index.md",
        "primary": True,
    },
    "home": {
        "id": "home",
        "name": "要闻",
        "role": "总览",
        "blurb": "今日 AI 发展动态与学习路径。",
        "entry": "__daily__",
        "primary": True,
    },
    "code": {
        "id": "code",
        "name": "项目跟踪",
        "role": "辅层",
        "blurb": "GitHub AI 开源项目与按需仓库 Wiki。",
        # 监测入库的 GitHub AI 项目；DeepWiki 按需仓仍可并列
        "roots": ["02_frameworks", "07_repo_wikis"],
        "primary": False,
    },
    "frontier": {
        "id": "frontier",
        "name": "动态前沿",
        "role": "辅层",
        "blurb": "论文速递与研究博客。",
        # 论文 / 博客；行业快讯走首页；GitHub 项目走「项目跟踪」
        "roots": ["03_papers", "01_models"],
        "primary": False,
    },
}

# 社区类目 → wiki 路径/标题关键词（项目跟踪 / 动态前沿内排序）
_COMMUNITY_TO_WIKI_HINTS: Dict[str, tuple] = {
    "大模型与AIGC": ("llm", "gpt", "transformer", "aigc", "大模型", "01_models", "05_open_csai/llm"),
    "机器学习": ("machine-learning", "机器学习", "ml", "sklearn"),
    "深度学习": ("deep-learning", "深度学习", "neural", "pytorch"),
    "自然语言处理": ("nlp", "natural-language", "自然语言", "llm"),
    "计算机视觉": ("computer-vision", "vision", "cv", "图像", "检测"),
    "强化学习": ("reinforcement", "强化学习", "rl"),
    "数据挖掘": ("data-mining", "数据挖掘", "data-pipeline"),
    "知识图谱": ("knowledge-graph", "知识图谱", "kg"),
    "语音识别": ("speech", "语音", "asr"),
    "推荐系统": ("recommend", "推荐系统", "ranking"),
    "实训交流": ("02_frameworks", "agent", "github", "实训", "开源"),
    "其他": (),
}

# 哪些栏目启用「个人 + 相近用户」重排（不单独开推荐页）
_PERSONALIZE_SECTIONS = frozenset({"code", "frontier"})

# 目录/文件英文名 → 中文展示名
LABELS: Dict[str, str] = {
    "base": "入门基础",
    "llm": "大模型",
    "ai": "人工智能基础",
    "cs": "计算机基础",
    "math": "数学基础",
    "others": "其他",
    "python": "Python 编程",
    "digital-image-processing": "数字图像处理",
    "machine-learning": "机器学习",
    "deep-learning": "深度学习",
    "reinforcement-learning": "强化学习",
    "speech-signal-processing": "语音信号处理",
    "natural-language-processing": "自然语言处理",
    "computer-vision": "计算机视觉",
    "cplusplus": "C++ 编程",
    "digital-logic-circuit": "数字逻辑电路",
    "computer-system-base": "计算机系统基础",
    "database": "数据库",
    "operating-system": "操作系统",
    "computer-organization": "计算机组成",
    "computer-network": "计算机网络",
    "advanced-math": "高等数学",
    "linear-algebra": "线性代数",
    "probability-and-statistics": "概率统计",
    "optimization-method": "优化方法",
    "college-physics": "大学物理",
    "english-grammar": "英语语法",
    "algo": "算法",
    "unsupervised-learning": "无监督学习",
    "infrastructure": "基础设施",
    "development": "模型开发",
    "serving": "模型服务",
    "application": "模型应用",
    "accelerator": "加速硬件",
    "network": "网络互联",
    "software": "软件栈",
    "storage": "存储",
    "architecture": "模型架构",
    "data-pipeline": "数据流水线",
    "evaluation": "能力评测",
    "security": "安全",
    "training": "训练",
    "distributed": "分布式",
    "frameworks": "框架",
    "stages": "训练阶段",
    "compression": "模型压缩",
    "deployment": "部署服务",
    "inference": "推理",
    "optimization": "优化",
    "performance": "性能",
    "build": "应用构建",
    "forms": "应用形态",
    "agent": "智能体",
    "rag": "检索增强生成",
    "paradigm": "范式",
    "coding-agent": "编程智能体",
    "attention": "注意力机制",
    "transformer": "变换器",
    "embedding": "向量表示",
    "chunking": "文本切分",
    "graph-rag": "图谱检索增强",
    "mcp": "模型上下文协议",
    "index": "专栏简介",
    "curriculum": "学习路径",
    "01_models": "研究博客",
    "02_frameworks": "GitHub AI 项目",
    "03_papers": "论文速递",
    "admin": "人工精选",
    "04_industry": "行业动态",
    "zh": "开放论文",
    "cn_blogs": "中文博客",
    "05_open_csai": "体系化笔记",
    "06_ai_wiki": "工程补充",
    "07_repo_wikis": "仓库 Wiki",
    # 下面几条是 02_frameworks（GitHub 项目）分类的中文名。注意 `serving` /
    # `data-pipeline` 与上面通用工程分类**同名但含义不同**，不能再写进这张表——
    # 两处都写时后一条会静默覆盖前一条，两边中文名同时出错。
    # 它们统一由 services/github_ai_taxonomy.CATEGORY_LABELS 提供，
    # 由 label_of(name, parent="02_frameworks") 按需取用。
    "llm-training": "模型训练与微调",
    "ml-library": "机器学习库",
    "tools": "开发工具",
    "apps": "应用与垂直领域",
    "awesome": "精选列表",
    "other": "其他",
}

_SKIP_FILES = {
    "00_index.md",
    "_mirror_stats.md",
    "ingest_log.md",
    "lint-report.md",
}
_MAX_TREE_NODES = 1500

#: GitHub AI 项目所在目录；其下的子目录名走 github_ai_taxonomy 的专属词表
GITHUB_DIR_NAME = "02_frameworks"
_MAX_SEARCH = 40
_NAV_ORDER: Optional[Dict[str, int]] = None
_NAV_MISS = 10**9


def _is_hidden_wiki_name(name: str) -> bool:
    n = (name or "").strip()
    if not n or n.startswith("."):
        return True
    if n.startswith("_"):
        return True
    low = n.lower()
    if low in _SKIP_FILES:
        return True
    if low.startswith("_template"):
        return True
    if "示例" in n:
        return True
    return False


def _wiki_root() -> Path:
    try:
        from config import KB_DOCS_DIR

        return Path(KB_DOCS_DIR) / "wiki"
    except Exception:
        return (
            Path(__file__).resolve().parent.parent / "workspace" / "zsk" / "wiki"
        )


def _zensical_toml() -> Optional[Path]:
    """上游 open-csai-wiki 的导航配置（官方目录顺序）。"""
    candidates: List[Path] = []
    try:
        from services.open_csai_wiki_sync import _paths

        candidates.append(_paths()["clone"] / "zensical.toml")
    except Exception:
        pass
    root = Path(__file__).resolve().parent.parent
    candidates.append(root / "workspace" / "external" / "open-csai-wiki" / "zensical.toml")
    for p in candidates:
        if p.is_file():
            return p
    return None


def _flatten_nav(node: Any, out: List[str]) -> None:
    if isinstance(node, str):
        s = node.replace("\\", "/").lstrip("./")
        if s.endswith(".md"):
            out.append(s)
        return
    if isinstance(node, dict):
        for v in node.values():
            _flatten_nav(v, out)
        return
    if isinstance(node, (list, tuple)):
        for item in node:
            _flatten_nav(item, out)


def _nav_order() -> Dict[str, int]:
    """docs 相对路径 → 导航序号；目录取首次出现子页序号。"""
    global _NAV_ORDER
    if _NAV_ORDER is not None:
        return _NAV_ORDER
    order: Dict[str, int] = {}
    path = _zensical_toml()
    if path:
        try:
            import tomllib

            data = tomllib.loads(path.read_text(encoding="utf-8"))
            nav = (data.get("project") or {}).get("nav") or []
            flat: List[str] = []
            _flatten_nav(nav, flat)
            for i, rel in enumerate(flat):
                if rel not in order:
                    order[rel] = i
                parts = rel.split("/")
                for j in range(1, len(parts)):
                    prefix = "/".join(parts[:j])
                    if prefix not in order:
                        order[prefix] = i
        except Exception:
            pass
    _NAV_ORDER = order
    return order


def _docs_rel(path: Path, wiki_root: Path) -> str:
    """wiki 绝对路径 → 上游 docs 相对路径（base/...、llm/...）。"""
    try:
        rel = path.relative_to(wiki_root).as_posix()
    except ValueError:
        return path.name
    if rel.startswith("05_open_csai/"):
        rel = rel[len("05_open_csai/") :]
    return rel


def _index_link_order(directory: Path) -> Dict[str, int]:
    """从目录 index.md 的本地链接顺序推断子项排序（导航缺失时回退）。"""
    idx = directory / "index.md"
    if not idx.is_file():
        return {}
    try:
        text = idx.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return {}
    order: Dict[str, int] = {}
    for m in re.finditer(r"\[[^\]]*\]\(\.?/?([^)#]+\.md)(?:#[^)]*)?\)", text):
        target = m.group(1).replace("\\", "/").lstrip("./")
        name = Path(target).name
        stem = Path(target).stem
        for key in (name, stem, target):
            if key not in order:
                order[key] = len(order)
    return order


def _entry_sort_key(path: Path, wiki_root: Path, *, local_order: Optional[Dict[str, int]] = None) -> tuple:
    order = _nav_order()
    rel = _docs_rel(path, wiki_root)
    rank = order.get(rel, _NAV_MISS)
    if path.is_dir() and rank == _NAV_MISS:
        rank = order.get(rel.rstrip("/"), _NAV_MISS)
    if rank < _NAV_MISS:
        return (0, rank, path.name.lower())
    lo = local_order or {}
    for key in (path.name, path.stem if path.suffix else path.name):
        if key in lo:
            return (1, lo[key], path.name.lower())
    # 无导航信息时：目录优先，再按名
    return (2, 0 if path.is_dir() else 1, path.name.lower())


def label_of(name: str, parent: str = "") -> str:
    """英文目录 / 文件名 → 中文展示名。

    ``parent`` 是**所在目录名**。GitHub 项目分类（02_frameworks 下）与通用工程
    分类有同名 slug（`serving` / `data-pipeline`），含义不同，必须按父目录区分；
    早先两处都塞进 LABELS，后写的那条把前一条静默覆盖，两边中文名同时显示错。
    """
    key = (name or "").strip()
    if key.lower().endswith(".md"):
        key = key[:-3]
    if parent == GITHUB_DIR_NAME:
        try:
            from services.github_ai_taxonomy import CATEGORY_LABELS
        except Exception:
            CATEGORY_LABELS = {}  # noqa: N806
        if key in CATEGORY_LABELS:
            return CATEGORY_LABELS[key]
    if key in LABELS:
        return LABELS[key]
    low = key.lower()
    if low in LABELS:
        return LABELS[low]
    # 去掉数字前缀：11_机器学习 → 机器学习
    m = re.match(r"^\d+[_\-]*(.+)$", key)
    if m:
        rest = m.group(1).replace("_", " ").strip()
        return rest or key
    return key.replace("-", " ").replace("_", " ")


def _count_md(path: Path) -> int:
    if not path.is_dir():
        return 0
    n = 0
    try:
        for p in path.rglob("*.md"):
            if p.name.lower() in _SKIP_FILES:
                continue
            n += 1
            if n >= 5000:
                break
    except OSError:
        return 0
    return n


def overview() -> Dict[str, Any]:
    root = _wiki_root()
    sections = []
    for sid, meta in SECTIONS.items():
        pages = 0
        exists = False
        if meta.get("root"):
            p = root / meta["root"]
            exists = p.is_dir()
            pages = _count_md(p)
        elif meta.get("roots"):
            exists = any((root / d).is_dir() for d in meta["roots"])
            pages = sum(_count_md(root / d) for d in meta["roots"])
        elif sid == "home":
            # 要闻 = 学习路径/课表 + 行业动态落盘 + 今日动态缓存条数
            pages = _count_md(root / "curriculum") + _count_md(root / "04_industry")
            try:
                from tools import ai_news_daily

                cache = ai_news_daily._cache_dir()
                files = sorted(cache.glob("????-??-??.js"))
                if files:
                    text = files[-1].read_text(encoding="utf-8", errors="ignore")
                    day = (
                        ai_news_daily._extract_json_object(
                            text, f"NEWS_DATA['{files[-1].stem}']"
                        )
                        or ai_news_daily._extract_json_object(text, "NEWS_DATA")
                    )
                    if isinstance(day, dict):
                        items = day.get("items") or []
                        pages += sum(
                            1
                            for it in items
                            if isinstance(it, dict)
                            and (it.get("title") or "").strip()
                            and (it.get("url") or "").strip()
                        )
            except Exception:
                pass
            exists = pages > 0 or (root / "curriculum").is_dir() or (
                root / "04_industry"
            ).is_dir()
        sections.append(
            {
                "id": sid,
                "name": meta["name"],
                "role": meta.get("role") or "",
                "blurb": meta.get("blurb") or "",
                "primary": bool(meta.get("primary")),
                "exists": exists,
                "pages": pages,
            }
        )
    return {
        "ok": True,
        "brand": "人工智能专栏",
        "tagline": "以体系化笔记为主干，四层分工为辅",
        "default_section": "base",
        "sections": sections,
    }


def _safe_rel(rel: str) -> Optional[Path]:
    rel = (rel or "").replace("\\", "/").strip().lstrip("/")
    if not rel or ".." in rel.split("/"):
        return None
    root = _wiki_root().resolve()
    full = (root / rel).resolve()
    try:
        full.relative_to(root)
    except ValueError:
        return None
    return full


def resolve_href(*, current_path: str, href: str) -> Dict[str, Any]:
    """把正文 / mermaid 相对链接解析为 wiki 内 md 路径。"""
    raw = (href or "").strip()
    if not raw or raw.startswith("#") or raw.startswith("mailto:"):
        return {"ok": False, "error": "empty"}
    if re.match(r"^https?://", raw, re.I):
        return {"ok": True, "external": True, "url": raw}

    # 已是专栏内链
    if raw.startswith("/ai-wiki"):
        try:
            from urllib.parse import parse_qs, urlparse

            qs = parse_qs(urlparse(raw).query)
            p = (qs.get("path") or [""])[0]
            if p:
                full = _safe_rel(p)
                if full and full.is_file():
                    return {
                        "ok": True,
                        "path": full.relative_to(_wiki_root()).as_posix(),
                        "section": _section_of_rel(p),
                    }
        except Exception:
            pass
        return {"ok": False, "error": "bad ai-wiki link"}

    cur = (current_path or "").replace("\\", "/").strip().lstrip("/")
    base_dir = "/".join(cur.split("/")[:-1]) if "/" in cur else ""

    # 归一相对路径（支持 ./ ../）
    joined = raw.replace("\\", "/")
    if joined.startswith("/"):
        target = joined.lstrip("/")
    else:
        parts = [p for p in (base_dir.split("/") if base_dir else []) if p]
        for seg in joined.split("/"):
            if not seg or seg == ".":
                continue
            if seg == "..":
                if parts:
                    parts.pop()
                continue
            parts.append(seg)
        target = "/".join(parts)

    target = target.rstrip("/")
    root = _wiki_root()
    candidates = []
    if target.endswith(".md"):
        candidates.append(target)
    else:
        candidates.extend(
            [
                target + ".md",
                target + "/index.md",
                target,
            ]
        )

    for cand in candidates:
        # 允许 resolve 时透传带 .. 已消解的路径；_safe_rel 禁 ..
        if ".." in cand.split("/"):
            continue
        full = _safe_rel(cand)
        if full and full.is_file() and full.suffix.lower() == ".md":
            rel = full.relative_to(root).as_posix()
            return {
                "ok": True,
                "path": rel,
                "section": _section_of_rel(rel),
                "href": f"/ai-wiki?section={_section_of_rel(rel)}&path={rel}",
            }
    return {"ok": False, "error": "not found", "tried": candidates[:5]}


def _section_of_rel(rel: str) -> str:
    r = (rel or "").replace("\\", "/")
    if r.startswith("05_open_csai/base") or r.startswith("06_ai_wiki"):
        return "base"
    if r.startswith("05_open_csai/llm"):
        return "llm"
    if r.startswith("02_frameworks") or r.startswith("07_repo_wikis"):
        return "code"
    if r.startswith("01_models") or r.startswith("03_papers"):
        return "frontier"
    if r.startswith("curriculum") or r.startswith("04_industry"):
        return "home"
    return "base"


def _brief_from_md_text(text: str, *, max_len: int = 96) -> str:
    """从 wiki md 抽出一句简介（核心摘要 / 首段正文）。"""
    raw = text or ""
    # ## 核心摘要 下第一段
    m = re.search(
        r"(?ms)^##\s*核心摘要\s*\n+(.+?)(?=\n##\s|\Z)",
        raw,
    )
    chunk = (m.group(1) if m else "").strip()
    if not chunk:
        # 跳过 frontmatter 后取首个非元数据段落
        body = raw
        if body.lstrip().startswith("---"):
            parts = body.split("---", 2)
            body = parts[2] if len(parts) >= 3 else body
        for line in body.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("**") or s.startswith("!") or s.startswith("|"):
                continue
            if s.startswith("- ") or s.startswith("* ") or s.startswith(">"):
                s = s.lstrip("-*> ").strip()
            if re.match(r"^[a-z_]+:\s*", s) and len(s) < 100:
                continue
            if s.startswith("http") and " " not in s:
                continue
            chunk = s
            break
    chunk = re.sub(r"\s+", " ", chunk).strip()
    if not chunk:
        return ""
    # 截到句末或 max_len
    lim = max(24, int(max_len or 96))
    if len(chunk) <= lim:
        return chunk
    cut = chunk[: lim + 1]
    for sep in ("。", "！", "？", ". ", "! ", "? ", "；", "; "):
        i = cut.rfind(sep)
        if i >= 20:
            end = i + (1 if sep[0] in "。！？；" else 1)
            return cut[:end].strip()
    sp = cut.rfind(" ")
    if sp >= 36:
        return cut[:sp].rstrip(" ，,;；、") + "…"
    return cut[:lim].rstrip(" ，,;；、") + "…"


def _meta_from_md(path: Path) -> Tuple[str, str]:
    """返回 (title, brief)。"""
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")[:8000]
    except OSError:
        return label_of(path.stem), ""
    m = re.search(r'^title:\s*["\']?(.+?)["\']?\s*$', text, re.M)
    if m:
        title = m.group(1).strip()
    else:
        hm = re.search(r"^#\s+(.+)$", text, re.M)
        title = hm.group(1).strip() if hm else label_of(path.stem)
    return title, _brief_from_md_text(text)


def _title_from_md(path: Path) -> str:
    return _meta_from_md(path)[0]


def _file_node(path: Path, wiki_root: Path) -> Dict[str, Any]:
    name, brief = _meta_from_md(path)
    row: Dict[str, Any] = {
        "type": "file",
        "name": name,
        "slug": path.stem,
        "path": path.relative_to(wiki_root).as_posix(),
    }
    if brief:
        row["summary"] = brief
    return row


def _section_roots(section_id: str) -> List[Path]:
    meta = SECTIONS.get(section_id) or SECTIONS["base"]
    root = _wiki_root()
    if section_id == "home":
        p = root / "curriculum"
        return [p] if p.is_dir() else []
    if meta.get("root"):
        p = root / meta["root"]
        return [p] if p.is_dir() else []
    if meta.get("roots"):
        return [root / d for d in meta["roots"] if (root / d).is_dir()]
    return []


def _build_tree(base: Path, wiki_root: Path, *, limit: List[int]) -> List[Dict[str, Any]]:
    if limit[0] <= 0 or not base.is_dir():
        return []
    nodes: List[Dict[str, Any]] = []
    local = _index_link_order(base)
    try:
        entries = sorted(
            [p for p in base.iterdir() if not _is_hidden_wiki_name(p.name)],
            key=lambda p: _entry_sort_key(p, wiki_root, local_order=local),
        )
    except OSError:
        return []
    for ent in entries:
        if limit[0] <= 0:
            break
        if ent.is_dir():
            limit[0] -= 1
            children = _build_tree(ent, wiki_root, limit=limit)
            # 若目录有 index.md，作为入口文件挂在节点上
            index_md = ent / "index.md"
            index_path = None
            if index_md.is_file():
                index_path = index_md.relative_to(wiki_root).as_posix()
            if not children and not index_path:
                continue
            # 仅有简介页时，侧栏直接作为可点条目
            if index_path and not children:
                nodes.append(
                    {
                        "type": "file",
                        "name": label_of(ent.name, parent=base.name),
                        "slug": ent.name,
                        "path": index_path,
                    }
                )
                continue
            nodes.append(
                {
                    "type": "dir",
                    "name": label_of(ent.name, parent=base.name),
                    "slug": ent.name,
                    "path": ent.relative_to(wiki_root).as_posix(),
                    "index": index_path,
                    "children": children,
                }
            )
        elif ent.suffix.lower() == ".md":
            if ent.name.lower() in _SKIP_FILES or _is_hidden_wiki_name(ent.name):
                continue
            # 目录简介 index 由父节点 index 字段承载，侧栏可不重复列
            if ent.name.lower() == "index.md":
                continue
            limit[0] -= 1
            nodes.append(_file_node(ent, wiki_root))
    return nodes


def _topic_node(
    path: Path, wiki_root: Path, *, limit: List[int]
) -> Optional[Dict[str, Any]]:
    """主题目录或单篇 md → 侧栏节点。"""
    if path.is_dir():
        idx = path / "index.md"
        idx_rel = idx.relative_to(wiki_root).as_posix() if idx.is_file() else None
        nested = _build_tree(path, wiki_root, limit=limit)
        if idx_rel:
            return {
                "type": "file",
                "name": label_of(path.name, parent=path.parent.name),
                "path": idx_rel,
                "children": nested,
            }
        if nested:
            return {
                "type": "dir",
                "name": label_of(path.name, parent=path.parent.name),
                "path": path.relative_to(wiki_root).as_posix(),
                "index": None,
                "children": nested,
            }
        return None
    if path.suffix.lower() != ".md":
        return None
    if path.name.lower() in _SKIP_FILES or path.name.lower() == "index.md":
        return None
    return _file_node(path, wiki_root)


def tree(
    section_id: str = "base",
    *,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    sid = (section_id or "base").strip().lower()
    if sid not in SECTIONS:
        sid = "base"
    meta = SECTIONS[sid]
    wiki_root = _wiki_root()
    roots = _section_roots(sid)
    limit = [_MAX_TREE_NODES]
    groups: List[Dict[str, Any]] = []

    if sid == "home":
        # 首页：默认「今日动态」，侧栏保留学习路径
        path_md = wiki_root / "curriculum" / "00_learning_path.md"
        kids: List[Dict[str, Any]] = []
        if path_md.is_file():
            kids.append(
                {
                    "type": "file",
                    "name": _title_from_md(path_md),
                    "path": path_md.relative_to(wiki_root).as_posix(),
                }
            )
        groups.append(
            {
                "type": "group",
                "name": "",  # 不显示「学习路径」分组标题，避免与页面标题重复
                "path": "curriculum",
                "index": None,
                "children": kids,
            }
        )
        return {
            "ok": True,
            "section": sid,
            "meta": {
                "id": sid,
                "name": meta["name"],
                "role": meta.get("role") or "",
                "blurb": meta.get("blurb") or "",
                "primary": bool(meta.get("primary")),
            },
            "groups": groups,
            "entry": "__daily__",
            "tree": groups,
        }

    if sid == "code":
        # GitHub AI 项目按功能类型分目录展示（不展示 admin 分类）
        try:
            from services.github_ai_taxonomy import (
                CATEGORY_ORDER,
                label_of_category,
                resolve_code_category_dir,
            )
        except Exception:
            CATEGORY_ORDER = {}
            label_of_category = lambda s: s  # noqa: E731

            def resolve_code_category_dir(**_kw):  # type: ignore
                return "other"

        fw = wiki_root / GITHUB_DIR_NAME
        if fw.is_dir():
            try:
                subdirs = [p for p in fw.iterdir() if p.is_dir() and not p.name.startswith(".")]
            except OSError:
                subdirs = []
            subdirs.sort(
                key=lambda p: (CATEGORY_ORDER.get(p.name, 99), p.name.lower())
            )
            group_by_key: Dict[str, Dict[str, Any]] = {}
            pending_reclass: List[Path] = []

            for sub in subdirs:
                if limit[0] <= 0:
                    break
                # admin 目录不单独成组，文件按内容并入已有类别
                if sub.name == "admin" or sub.name == "人工精选":
                    try:
                        for f in sorted(sub.glob("*.md"), key=lambda p: p.name.lower()):
                            if f.name.lower() in _SKIP_FILES or f.name.lower() == "index.md":
                                continue
                            pending_reclass.append(f)
                    except OSError:
                        pass
                    continue
                kids = _build_tree(sub, wiki_root, limit=limit)
                if not kids:
                    continue
                g = {
                    "type": "group",
                    "name": label_of_category(sub.name),
                    "path": sub.relative_to(wiki_root).as_posix(),
                    "index": None,
                    "children": kids,
                }
                groups.append(g)
                group_by_key[sub.name] = g
                group_by_key[label_of_category(sub.name)] = g

            existing_names = [
                p.name
                for p in subdirs
                if p.name not in ("admin", "人工精选")
            ]
            for f in pending_reclass:
                if limit[0] <= 0:
                    break
                title = _title_from_md(f)
                try:
                    raw = f.read_text(encoding="utf-8", errors="ignore")[:3000]
                except OSError:
                    raw = ""
                cat_hint = ""
                for line in raw.splitlines()[:12]:
                    m = re.match(r"^>\s*分类[：:]\s*(.+?)\s*$", line.strip())
                    if m:
                        cat_hint = (m.group(1) or "").strip()
                        break
                dest = resolve_code_category_dir(
                    title=title,
                    summary=raw,
                    category=cat_hint,
                    existing_dirs=existing_names,
                )
                if not dest or dest in ("admin", "人工精选"):
                    dest = "other"
                g = group_by_key.get(dest) or group_by_key.get(label_of_category(dest))
                if g is None:
                    g = {
                        "type": "group",
                        "name": label_of_category(dest),
                        "path": f"{GITHUB_DIR_NAME}/{dest}",
                        "index": None,
                        "children": [],
                    }
                    groups.append(g)
                    group_by_key[dest] = g
                    group_by_key[label_of_category(dest)] = g
                    if dest not in existing_names:
                        existing_names.append(dest)
                limit[0] -= 1
                g["children"].append(_file_node(f, wiki_root))

            # 尚未迁入子目录的遗留平铺文件
            orphans: List[Dict[str, Any]] = []
            try:
                for f in sorted(fw.glob("*.md"), key=lambda p: p.name.lower()):
                    if f.name.lower() in _SKIP_FILES or f.name.lower() == "index.md":
                        continue
                    if limit[0] <= 0:
                        break
                    limit[0] -= 1
                    orphans.append(_file_node(f, wiki_root))
            except OSError:
                pass
            if orphans:
                groups.append(
                    {
                        "type": "group",
                        "name": "未分类",
                        "path": "02_frameworks",
                        "index": None,
                        "children": orphans,
                    }
                )

        repo_root = wiki_root / "07_repo_wikis"
        if repo_root.is_dir():
            repo_kids = _build_tree(repo_root, wiki_root, limit=limit)
            if repo_kids:
                groups.append(
                    {
                        "type": "group",
                        "name": "仓库 Wiki",
                        "path": "07_repo_wikis",
                        "index": None,
                        "children": repo_kids,
                    }
                )

        entry = _first_path_in_groups(groups)
        # 不在此处 return：落到下方统一做个人/相近用户重排

    elif sid in ("base", "llm") and len(roots) == 1:
        # 顶层分组用中文：人工智能基础 / 计算机基础 / …
        base = roots[0]
        # 专栏导图（联系图）固定置顶
        root_index = base / "index.md"
        entry = (
            root_index.relative_to(wiki_root).as_posix() if root_index.is_file() else None
        )
        local_root = _index_link_order(base)
        try:
            kids = sorted(
                [p for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")],
                key=lambda p: _entry_sort_key(p, wiki_root, local_order=local_root),
            )
        except OSError:
            kids = []
        for kid in kids:
            if limit[0] <= 0:
                break
            topic_nodes: List[Dict[str, Any]] = []
            local_kid = _index_link_order(kid)
            try:
                children = sorted(
                    [p for p in kid.iterdir() if not p.name.startswith(".")],
                    key=lambda p: _entry_sort_key(p, wiki_root, local_order=local_kid),
                )
            except OSError:
                children = []
            for child in children:
                if limit[0] <= 0:
                    break
                if child.is_dir():
                    limit[0] -= 1
                node = _topic_node(child, wiki_root, limit=limit)
                if node:
                    if child.is_file():
                        limit[0] -= 1
                    topic_nodes.append(node)
            if not topic_nodes:
                continue
            groups.append(
                {
                    "type": "group",
                    "name": label_of(kid.name),
                    "path": kid.relative_to(wiki_root).as_posix(),
                    "index": (kid / "index.md").relative_to(wiki_root).as_posix()
                    if (kid / "index.md").is_file()
                    else None,
                    "children": topic_nodes,
                }
            )
    else:
        if sid == "frontier":
            # 论文 / 博客分组：中文精选子目录置顶，平铺条目按时间倒序（不展示 admin）
            order = [
                ("03_papers", "论文速递", ["zh"]),
                ("01_models", "研究博客", ["cn_blogs"]),
            ]
            for dirname, gname, prefer in order:
                base = wiki_root / dirname
                children = _frontier_group_from_dir(
                    base, wiki_root, limit=limit, prefer_subdirs=prefer
                )
                if not children:
                    continue
                groups.append(
                    {
                        "type": "group",
                        "name": gname,
                        "path": dirname,
                        "index": None,
                        "children": children,
                    }
                )
            entry = _first_path_in_groups(groups)
        else:
            for r in roots:
                children = _build_tree(r, wiki_root, limit=limit)
                if not children:
                    continue
                groups.append(
                    {
                        "type": "group",
                        "name": label_of(r.name),
                        "path": r.relative_to(wiki_root).as_posix(),
                        "index": None,
                        "children": children,
                    }
                )
            entry = meta.get("entry") or _first_path_in_groups(groups)

    personalized = False
    pref_cats: List[str] = []
    has_peer = False
    picks: List[Dict[str, Any]] = []
    if sid in _PERSONALIZE_SECTIONS:
        groups, personalized, pref_cats, has_peer = _personalize_section_groups(
            groups, user_id=user_id
        )
        # 入口改为兴趣分最高的一篇，避免总是落到目录第一篇
        ranked_entry = _first_path_in_groups(groups)
        if ranked_entry:
            entry = ranked_entry
        picks = _section_top_picks(groups, limit=48)

    return {
        "ok": True,
        "section": sid,
        "meta": {
            "id": sid,
            "name": meta["name"],
            "role": meta.get("role") or "",
            "blurb": meta.get("blurb") or "",
            "primary": bool(meta.get("primary")),
        },
        "groups": groups,
        "entry": entry or meta.get("entry"),
        # 兼容旧前端字段
        "tree": groups,
        "personalized": personalized,
        "pref_cats": pref_cats,
        "has_peer_signal": has_peer,
        "picks": picks,
        "note": (
            ("已按你的兴趣重排：" + " / ".join(pref_cats[:4]))
            if personalized and pref_cats
            else ("已按兴趣重排目录" if personalized else "")
        ),
    }


def _first_path_in_groups(groups: List[Dict[str, Any]]) -> Optional[str]:
    """取目录树中第一篇可打开的页面路径（跳过各层 index 导读页）。"""

    def _is_index(p: str) -> bool:
        s = (p or "").replace("\\", "/").strip().lower()
        return (not s) or s.endswith("/index.md") or s == "index.md"

    def walk(nodes: List[Dict[str, Any]]) -> Optional[str]:
        for n in nodes or []:
            kids = n.get("children") or []
            path = (n.get("path") or "").strip()
            ntype = n.get("type") or ""
            if path and ntype == "file" and path.endswith(".md") and not _is_index(path):
                return path
            idx = str(n.get("index") or "")
            if idx.endswith(".md") and not _is_index(idx):
                return idx
            hit = walk(kids)
            if hit:
                return hit
        return None

    for g in groups or []:
        hit = walk(g.get("children") or [])
        if hit:
            return hit
        idx = (g.get("index") or "").strip()
        if idx and not _is_index(idx):
            return idx
    return None


def _frontier_group_from_dir(
    base: Path,
    wiki_root: Path,
    *,
    limit: List[int],
    prefer_subdirs: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """动态前沿：先固定子目录（开放论文 / 中文博客），再列平铺文章。"""
    if not base.is_dir() or limit[0] <= 0:
        return []
    nodes: List[Dict[str, Any]] = []
    prefer = list(prefer_subdirs or [])
    seen_dirs: set = set()

    def add_subdir(name: str) -> None:
        if name in seen_dirs or limit[0] <= 0:
            return
        # admin 不单独成组：文件摊平到本栏列表
        if name in ("admin", "人工精选"):
            sub = base / name
            if sub.is_dir():
                seen_dirs.add(name)
                try:
                    for f in sorted(
                        sub.glob("*.md"),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    ):
                        if f.name.lower() in _SKIP_FILES or f.name.lower() == "index.md":
                            continue
                        if limit[0] <= 0:
                            break
                        limit[0] -= 1
                        nodes.append(_file_node(f, wiki_root))
                except OSError:
                    pass
            return
        sub = base / name
        if not sub.is_dir():
            return
        seen_dirs.add(name)
        kids = _build_tree(sub, wiki_root, limit=limit)
        index_md = sub / "index.md"
        index_path = (
            index_md.relative_to(wiki_root).as_posix() if index_md.is_file() else None
        )
        if not kids and not index_path:
            return
        if index_path and not kids:
            # 仅有导读：挂成可点分组入口，但不作为整栏默认 entry
            nodes.append(
                {
                    "type": "dir",
                    "name": label_of(name),
                    "slug": name,
                    "path": sub.relative_to(wiki_root).as_posix(),
                    "index": index_path,
                    "children": [],
                }
            )
            return
        nodes.append(
            {
                "type": "dir",
                "name": label_of(name),
                "slug": name,
                "path": sub.relative_to(wiki_root).as_posix(),
                "index": index_path,
                "children": kids,
            }
        )

    for name in prefer:
        add_subdir(name)

    # 其余子目录
    try:
        extras = sorted(
            [
                p.name
                for p in base.iterdir()
                if p.is_dir() and not _is_hidden_wiki_name(p.name) and p.name not in seen_dirs
            ],
            key=lambda s: s.lower(),
        )
    except OSError:
        extras = []
    for name in extras:
        add_subdir(name)

    # 平铺 md
    try:
        files = sorted(
            [
                p
                for p in base.iterdir()
                if p.is_file()
                and p.suffix.lower() == ".md"
                and p.name.lower() not in _SKIP_FILES
                and p.name.lower() != "index.md"
                and not _is_hidden_wiki_name(p.name)
            ],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        files = []
    for f in files:
        if limit[0] <= 0:
            break
        limit[0] -= 1
        nodes.append(_file_node(f, wiki_root))
    return nodes


def read_page(rel_path: str) -> Dict[str, Any]:
    full = _safe_rel(rel_path)
    if not full or not full.is_file() or full.suffix.lower() != ".md":
        return {"ok": False, "error": "页面不存在"}
    try:
        raw = full.read_text(encoding="utf-8", errors="ignore")
    except OSError as e:
        return {"ok": False, "error": str(e)}
    body = raw
    fm: Dict[str, str] = {}
    m = re.match(r"^---\s*\n([\s\S]*?)\n---\s*\n?", raw)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                fm[k.strip()] = v.strip().strip("\"'")
        body = raw[m.end() :].lstrip("\n")

    # 去掉同步时插入的英文元信息行，保持阅读区干净
    body = re.sub(
        r"^\*\*(?:来源|板块|角色)\*\*[^\n]*\n+",
        "",
        body,
        flags=re.M,
    )
    body = re.sub(r"^---\s*\n+", "", body, count=1)
    # 去掉正文开头重复一级标题（页面顶栏已展示）
    t0 = (fm.get("title") or "").strip()
    if t0:
        body = re.sub(rf"^#\s*{re.escape(t0)}\s*\n+", "", body, count=1)
    body = re.sub(r"^#\s+.+\n+", "", body, count=1)

    title = fm.get("title") or _title_from_md(full)
    wiki_root = _wiki_root()
    rel = full.relative_to(wiki_root).as_posix()

    section_id = "home"
    if rel.startswith("05_open_csai/base"):
        section_id = "base"
    elif rel.startswith("05_open_csai/llm"):
        section_id = "llm"
    elif rel.startswith("06_ai_wiki"):
        section_id = "base"
    elif rel.startswith("02_frameworks") or rel.startswith("07_repo_wikis"):
        section_id = "code"
    elif rel.startswith("01_models") or rel.startswith("03_papers"):
        section_id = "frontier"
    elif rel.startswith("04_industry"):
        section_id = "home"
    elif rel.startswith("curriculum"):
        section_id = "home"

    return {
        "ok": True,
        "path": rel,
        "title": title,
        "body": body,
        "markdown": body,
        "frontmatter": fm,
        "section": section_id,
        "section_name": SECTIONS.get(section_id, {}).get("name") or "",
        "url": fm.get("url") or "",
        "crumbs": _crumbs_for(rel, section_id),
    }


def _crumbs_for(rel: str, section_id: str) -> List[Dict[str, str]]:
    """路径 → 面包屑（跳过技术前缀与文件名）。"""
    crumbs: List[Dict[str, str]] = [
        {"name": "要闻", "section": "home"},
    ]
    sec = SECTIONS.get(section_id) or {}
    if section_id and section_id != "home":
        crumbs.append({"name": str(sec.get("name") or section_id), "section": section_id})
    parts = [p for p in (rel or "").replace("\\", "/").split("/") if p]
    skip = {
        "05_open_csai",
        "06_ai_wiki",
        "07_repo_wikis",
        "01_models",
        "02_frameworks",
        "03_papers",
        "04_industry",
        "curriculum",
        "index.md",
    }
    for i, part in enumerate(parts):
        if part in skip:
            continue
        if part.lower().endswith(".md"):
            continue
        # base/llm 与顶栏重复时跳过
        if part in ("base", "llm") and section_id in ("base", "llm"):
            continue
        crumbs.append(
            {"name": label_of(part, parent=parts[i - 1] if i else ""), "section": section_id}
        )
    return crumbs


def search(query: str, *, section_id: str = "", limit: int = 20) -> Dict[str, Any]:
    q = (query or "").strip()
    if not q:
        return {"ok": True, "hits": [], "query": q}
    lim = max(1, min(int(limit or 20), _MAX_SEARCH))
    try:
        from services.kb_local_search import search_local_kb

        res = search_local_kb(q, top_k=lim * 2)
        sources = res.get("sources") or []
    except Exception:
        sources = []

    prefix = ""
    meta = SECTIONS.get(section_id or "")
    if meta and meta.get("root"):
        prefix = meta["root"]
    elif section_id == "frontier":
        prefix = ""

    hits = []
    for s in sources:
        sp = (s.get("source_path") or "").replace("\\", "/")
        rel = sp
        if "wiki/" in sp:
            rel = sp.split("wiki/", 1)[1]
        if prefix and not (rel == prefix or rel.startswith(prefix + "/")):
            if section_id == "frontier":
                if not any(rel.startswith(d) for d in ("01_", "02_", "03_", "04_")):
                    continue
            elif section_id and section_id not in ("home", ""):
                continue
        hits.append(
            {
                "title": s.get("title") or label_of(Path(rel).stem),
                "path": rel,
                "snippet": (s.get("heading") or s.get("title") or "")[:120],
            }
        )
        if len(hits) >= lim:
            break

    if not hits:
        roots = _section_roots(section_id or "base")
        wiki_root = _wiki_root()
        q_low = q.lower()
        for root in roots:
            for md in root.rglob("*.md"):
                if md.name.lower() in _SKIP_FILES:
                    continue
                title = _title_from_md(md)
                if q_low in title.lower() or q_low in md.stem.lower():
                    hits.append(
                        {
                            "title": title,
                            "path": md.relative_to(wiki_root).as_posix(),
                            "snippet": title,
                        }
                    )
                    if len(hits) >= lim:
                        break
            if len(hits) >= lim:
                break

    return {"ok": True, "query": q, "section": section_id or "全部", "hits": hits}


def _score_wiki_blob(blob: str, prefs: Dict[str, float], *, mtime: float = 0.0) -> float:
    """个人/相近用户社区偏好 → 路径与标题匹配分。"""
    import math

    blob_l = (blob or "").lower()
    age_days = max(0.0, (time.time() - mtime) / 86400.0) if mtime else 45.0
    fresh = math.exp(-age_days / 21.0)
    if not prefs:
        return fresh
    boost = 0.0
    for cat, w in prefs.items():
        if w <= 0.05:
            continue
        hints = _COMMUNITY_TO_WIKI_HINTS.get(cat) or ()
        hit = any(h and h.lower() in blob_l for h in hints) or (cat.lower() in blob_l)
        if hit:
            boost += 0.55 * float(w)
    return 0.45 * fresh + 0.55 * min(0.9, boost)


def _score_wiki_candidate(item: Dict[str, Any], prefs: Dict[str, float]) -> float:
    return _score_wiki_blob(
        str(item.get("blob") or ""),
        prefs,
        mtime=float(item.get("mtime") or 0),
    )


def _node_blob(node: Dict[str, Any]) -> str:
    return (
        str(node.get("path") or "")
        + " "
        + str(node.get("name") or "")
        + " "
        + str(node.get("index") or "")
    ).lower()


def _reorder_tree_nodes(
    nodes: List[Dict[str, Any]], prefs: Dict[str, float]
) -> List[Dict[str, Any]]:
    """递归按兴趣分重排目录树节点（文件优先高分，目录按子树最高分）。"""
    if not nodes:
        return []
    scored: List[tuple] = []
    for n in nodes:
        kids = list(n.get("children") or [])
        if kids:
            kids = _reorder_tree_nodes(kids, prefs)
        row = dict(n)
        row["children"] = kids
        own = _score_wiki_blob(_node_blob(row), prefs)
        child_best = 0.0
        for c in kids:
            child_best = max(child_best, float(c.get("_score") or 0))
        sc = max(own, child_best * 0.92)
        row["_score"] = round(sc, 4)
        scored.append((sc, row))
    scored.sort(key=lambda x: (-x[0], str(x[1].get("name") or "")))
    return [row for _sc, row in scored]


def _personalize_section_groups(
    groups: List[Dict[str, Any]],
    *,
    user_id: Optional[int] = None,
) -> tuple:
    """对项目跟踪 / 动态前沿的分组与条目做个人+相近用户重排。"""
    prefs: Dict[str, float] = {}
    has_peer = False
    try:
        from services.ai_news_rank import blended_community_prefs, similar_users_category_prefs

        prefs = blended_community_prefs(user_id)
        has_peer = bool(user_id and similar_users_category_prefs(user_id))
    except Exception as e:
        logger.debug("section prefs: %s", e)

    if not prefs:
        return groups, False, [], has_peer

    out: List[Dict[str, Any]] = []
    scored_groups: List[tuple] = []
    for g in groups or []:
        kids = _reorder_tree_nodes(list(g.get("children") or []), prefs)
        row = dict(g)
        row["children"] = kids
        g_blob = _node_blob(row)
        g_score = _score_wiki_blob(g_blob, prefs)
        for c in kids:
            g_score = max(g_score, float(c.get("_score") or 0))
        row["_score"] = round(g_score, 4)
        scored_groups.append((g_score, row))
    scored_groups.sort(key=lambda x: (-x[0], str(x[1].get("name") or "")))
    out = [row for _sc, row in scored_groups]
    pref_cats = sorted(prefs.keys(), key=lambda k: -prefs[k])[:5]
    return out, True, pref_cats, has_peer


def _section_top_picks(groups: List[Dict[str, Any]], *, limit: int = 48) -> List[Dict[str, Any]]:
    """从已重排目录树取出高分文件，供栏目内「猜你喜欢」条展示。"""
    lim = max(1, min(int(limit or 48), 80))
    files: List[Dict[str, Any]] = []

    def walk(nodes: List[Dict[str, Any]]) -> None:
        for n in nodes or []:
            path = str(n.get("path") or "").strip()
            ntype = n.get("type") or ""
            if path.endswith(".md") and ntype == "file" and not path.lower().endswith("/index.md"):
                files.append(
                    {
                        "title": n.get("name") or path,
                        "path": path,
                        "score": float(n.get("_score") or 0),
                        "summary": (n.get("summary") or "").strip(),
                    }
                )
            walk(n.get("children") or [])

    for g in groups or []:
        walk(g.get("children") or [])
    files.sort(key=lambda x: (-float(x.get("score") or 0), str(x.get("title") or "")))
    out = []
    seen = set()
    wiki = _wiki_root()
    for f in files:
        p = f["path"]
        if p in seen:
            continue
        seen.add(p)
        if not f.get("summary"):
            try:
                full = wiki / p
                if full.is_file():
                    _t, brief = _meta_from_md(full)
                    if brief:
                        f["summary"] = brief
                    if _t and (not f.get("title") or f["title"] == p):
                        f["title"] = _t
            except OSError:
                pass
        out.append(f)
        if len(out) >= lim:
            break
    return out


def default_entry(
    section_id: str = "base",
    *,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    sid = (section_id or "base").strip().lower()
    meta = SECTIONS.get(sid) or SECTIONS["base"]
    if sid == "home" or meta.get("entry") == "__daily__":
        return daily_news(limit=30, user_id=user_id)
    wiki = _wiki_root()
    candidates: List[str] = []
    if meta.get("entry") and meta.get("entry") != "__daily__":
        candidates.append(meta["entry"])
    if meta.get("root"):
        candidates.append(f"{meta['root']}/index.md")
    if sid == "home":
        candidates = ["curriculum/00_learning_path.md", "05_open_csai/base/index.md"]
    for rel in candidates:
        if (wiki / rel).is_file():
            return read_page(rel)
    # 辅层：带上 user_id 做兴趣排序后再取第一篇
    try:
        t = tree(sid, user_id=user_id)
        first = t.get("entry") or _first_path_in_groups(t.get("groups") or [])
        if first and first != "__daily__" and (wiki / first).is_file():
            return read_page(first)
    except Exception:
        pass
    empty_hint = {
        "code": "暂无项目跟踪内容。等待 GitHub AI 监测入库后再查看。",
        "frontier": "动态前沿暂无条目。",
    }.get(sid, "暂无内容。")
    return {
        "ok": True,
        "path": "",
        "title": meta.get("name") or "专栏",
        "body": empty_hint,
        "markdown": empty_hint,
        "section": sid,
        "section_name": meta.get("name") or "",
    }


def _fetch_daily_news_network(lim: int, current: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """短超时同步拉网；绝不因工作线程未结束而挂起。返回比 current 新的数据。"""
    pool = None
    fresh_data: Optional[Dict[str, Any]] = None
    try:
        from concurrent.futures import ThreadPoolExecutor, TimeoutError as FuturesTimeout
        from tools import ai_news_daily

        pool = ThreadPoolExecutor(max_workers=1)
        fut = pool.submit(ai_news_daily.fetch_latest, limit=lim)
        try:
            fresh = fut.result(timeout=18)
            if isinstance(fresh, dict) and fresh.get("ok") and fresh.get("articles"):
                cur_date = (current or {}).get("date") or ""
                if (fresh.get("date") or "") >= cur_date:
                    fresh_data = fresh
        except FuturesTimeout:
            logger.warning("daily news 拉取超时（>18s）")
        except Exception as e:  # noqa: BLE001
            logger.warning("daily news 拉取失败: %s", e)
    except Exception as e:  # noqa: BLE001
        logger.warning("daily news 线程池异常: %s", e)
    finally:
        if pool is not None:
            try:
                pool.shutdown(wait=False, cancel_futures=True)
            except TypeError:
                pool.shutdown(wait=False)
    return fresh_data


def _kick_background_refresh(lim: int, *, min_gap_sec: int = 600) -> bool:
    """后台刷新当天缓存（自建聚合较慢，不能阻塞页面）。

    双重限频：进程内字典 + 缓存目录标记文件（uvicorn 多 worker 同样生效）。
    """
    now = time.time()
    with _REFRESH_LOCK:
        if now - float(_REFRESH_STATE.get("at") or 0) < min_gap_sec:
            return False
        _REFRESH_STATE["at"] = now
    try:
        from tools import ai_news_daily

        marker = ai_news_daily._cache_dir() / ".last_refresh"
        try:
            if marker.exists() and (now - marker.stat().st_mtime) < min_gap_sec:
                return False
            marker.write_text(str(now), encoding="utf-8")
        except Exception:
            pass
    except Exception:
        pass

    def _work() -> None:
        try:
            from tools import ai_news_daily

            # 后台刷新：允许生成 150 字总结（要调 LLM，慢），不阻塞页面
            data = ai_news_daily.fetch_latest(limit=lim, with_summary=True)
            logger.info(
                "daily news 后台刷新完成 date=%s count=%s",
                (data or {}).get("date"),
                (data or {}).get("count"),
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("daily news 后台刷新失败: %s", e)

    try:
        threading.Thread(target=_work, name="daily-news-refresh", daemon=True).start()
        return True
    except Exception:
        return False


def daily_news(
    limit: int = 30,
    *,
    refresh: bool = False,
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """首页：当天整理的 AI 发展动态（默认 30 条，硬上限 60 条）。

    优先本地缓存秒回，但**缓存必须是当天的**才直接用；否则短超时拉网
    （上游停更时由 tools.ai_news_today 自建聚合兜底；上游条数不足时自动补齐）。
    展示层按「日期 + 内容分」排序，登录用户再叠加个人/相近群体兴趣重排。
    注意：ThreadPoolExecutor 的 with 退出会 wait 未完成线程，故超时后必须 shutdown(wait=False)。
    """
    lim = max(1, min(int(limit or 30), 60))
    today = _today_cn()
    data: Optional[Dict[str, Any]] = None
    cache: Optional[Dict[str, Any]] = None
    err = ""

    # 1) 本地缓存 / wiki 秒回（仅当缓存日期就是今天时才认为是新鲜的）
    if not refresh:
        cache = _daily_news_from_cache(lim)
        if not (isinstance(cache, dict) and cache.get("articles")):
            cache = _daily_news_from_wiki(lim)
        data = cache

    # 缓存要「当天」且「条数够」才算完整；条数不足时后台补齐（页面先用现有条目渲染）
    cache_count = len((cache or {}).get("articles") or [])
    cache_fresh = bool(
        isinstance(cache, dict)
        and cache.get("articles")
        and (cache.get("date") or "") == today
        and cache_count >= lim
    )
    if (
        isinstance(cache, dict)
        and cache.get("articles")
        and (cache.get("date") or "") == today
        and cache_count < lim
    ):
        err = f"当日缓存仅 {cache_count} 条，正在补齐至 {lim} 条"

    # 2) 决策：
    #    - 缓存就是今天的 → 直接用（秒回）
    #    - 有旧缓存但没有当天数据 → 先回旧数据，同时后台刷新（页面不阻塞）
    #    - 完全无缓存 / 用户点「立即刷新」 → 同步短超时拉网
    if refresh or not cache_fresh:
        if cache and not refresh:
            kicked = _kick_background_refresh(lim)
            if not err:
                err = "正在后台更新当日资讯…" if kicked else "稍后自动更新"
        else:
            data = _fetch_daily_news_network(lim, data) or data
            if not (isinstance(data, dict) and (data.get("date") or "") == today):
                _kick_background_refresh(lim)

    if not (isinstance(data, dict) and data.get("ok") and data.get("articles")):
        if not data:
            data = _daily_news_from_cache(lim) or _daily_news_from_wiki(lim)
        if not (isinstance(data, dict) and data.get("articles")):
            return {
                "ok": False,
                "error": err or "暂无可用的当日动态",
                "path": "__daily__",
                "title": "今日 AI 发展动态",
                "section": "home",
                "date": "",
                "articles": [],
                "count": 0,
            }

    articles = list(data.get("articles") or [])
    rank_meta: Dict[str, Any] = {"personalized": False, "pref_cats": [], "has_peer_signal": False}
    try:
        from services.ai_news_rank import rank_for_user

        ranked = rank_for_user(articles, user_id=user_id, limit=lim)
        articles = ranked.get("articles") or articles[:lim]
        rank_meta = {
            "personalized": bool(ranked.get("personalized")),
            "pref_cats": ranked.get("pref_cats") or [],
            "has_peer_signal": bool(ranked.get("has_peer_signal")),
        }
    except Exception as e:
        logger.warning("daily_news rank_for_user failed: %s", e)
        articles = articles[:lim]

    items: List[Dict[str, Any]] = []
    for i, art in enumerate(articles[:lim], 1):
        items.append(
            {
                "rank": i,
                "title": art.get("title") or "",
                "url": art.get("url") or "",
                # 上游已生成 ~150 字中文总结；这里给足 400 字符余量，
                # 避免在「总结 + 兜底摘要」混合时被切掉（150 中文 ≈ 150 字符）
                "summary": (
                    art.get("summary") or art.get("detail") or art.get("content") or ""
                )[:400],
                "category": art.get("category_zh") or art.get("category") or "",
                "source": art.get("source") or "",
                "heat": art.get("heat") or 0,
                "date": art.get("date") or data.get("date") or "",
                "score": art.get("score") or art.get("score_base") or 0,
            }
        )
    date = (data.get("date") or "").strip()
    stale = bool(data.get("stale")) or (bool(date) and date != today)
    self_built = bool(data.get("self_built")) or (data.get("source") == "self_aggregate")
    sources = [str(s) for s in (data.get("sources") or []) if s]
    if not sources:
        sources = sorted({str(a.get("source") or "") for a in items if a.get("source")})[:6]
    if self_built:
        note = "上游信源停更，本条为自建聚合" + (f"（{' / '.join(sources[:3])} 等）" if sources else "")
    elif stale:
        note = f"上游信源最新为 {date}，当日暂无更新"
    else:
        note = ""
    if err and err.startswith("正在后台"):
        note = (note + "，" if note else "") + "已触发后台更新"

    # 源占比 + 调度新鲜度（运维/验收机读，不依赖文案）
    source_share: Dict[str, Any] = {"total": 0, "by_source": []}
    try:
        from collections import Counter

        cnt = Counter(str(a.get("source") or "unknown") for a in items)
        total_src = sum(cnt.values()) or 1
        source_share = {
            "total": sum(cnt.values()),
            "by_source": [
                {"source": k, "count": v, "ratio": round(v / total_src, 4)}
                for k, v in cnt.most_common()
            ],
        }
    except Exception:
        pass
    freshness: Dict[str, Any] = {
        "stale": stale,
        "self_built": self_built,
        "date": date,
        "today": today,
        "source_share": source_share,
        "alerts": [],
    }
    if stale:
        freshness["alerts"].append("cache_not_today")
    if self_built:
        freshness["alerts"].append("self_built_fallback")
    try:
        from services.kb_schedule import news_freshness_health

        sched = news_freshness_health()
        freshness["schedule_status"] = sched.get("status")
        freshness["age_hours"] = sched.get("age_hours")
        freshness["alerts"] = sorted(
            set(list(freshness.get("alerts") or []) + list(sched.get("alerts") or []))
        )
    except Exception as e:
        logger.debug("daily_news freshness attach skipped: %s", e)

    return {
        "ok": True,
        "error": err,
        "path": "__daily__",
        "title": "今日 AI 发展动态",
        "section": "home",
        "section_name": "要闻",
        "date": date,
        "today": today,
        "generated_at": data.get("generated_at") or "",
        "total_count": data.get("total_count") or len(items),
        "count": len(items),
        "articles": items,
        "site": "" if self_built else (data.get("site") or "https://github.com/fuxin9257/ai-news-daily"),
        "stale": stale,
        "self_built": self_built,
        "sources": sources,
        "note": note,
        "personalized": bool(rank_meta.get("personalized")),
        "pref_cats": rank_meta.get("pref_cats") or [],
        "freshness": freshness,
        "source_share": source_share,
    }


def _today_cn() -> str:
    """东八区当天日期。"""
    try:
        from tools.ai_news_today import today_cn

        return today_cn()
    except Exception:
        from datetime import datetime, timedelta, timezone

        return datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")


def _daily_news_from_cache(limit: int) -> Optional[Dict[str, Any]]:
    """忽略 TTL，读取本地 ai-news-daily 缓存日文件。"""
    try:
        from tools import ai_news_daily
    except Exception:
        return None
    try:
        cache = ai_news_daily._cache_dir()
        files = sorted(cache.glob("????-??-??.js"))
        if not files:
            return None
        latest = files[-1].stem
        text = files[-1].read_text(encoding="utf-8", errors="ignore")
        day = ai_news_daily._extract_json_object(text, f"NEWS_DATA['{latest}']") or ai_news_daily._extract_json_object(
            text, "NEWS_DATA"
        )
        if not isinstance(day, dict):
            return None
        raw_items = day.get("items") or []
        arts: List[Dict[str, Any]] = []
        for it in raw_items:
            if not isinstance(it, dict):
                continue
            title = (it.get("title") or "").strip()
            url = (it.get("url") or "").strip()
            if not title or not url:
                continue
            cat = (it.get("category") or "").strip()
            arts.append(
                {
                    "title": title,
                    "url": url,
                    "summary": (it.get("summary") or it.get("detail") or "").strip(),
                    "category": cat,
                    "category_zh": ai_news_daily._CATEGORY_ZH.get(cat, cat),
                    "source": (it.get("source") or "ai-news-daily").strip(),
                    "heat": it.get("heat") or 0,
                    "date": (it.get("date") or day.get("date") or latest).strip(),
                    "augmented": bool(it.get("augmented")),
                }
            )
        # 人工精选在前，自动补足的条目在后；各自组内按热度降序
        arts.sort(
            key=lambda x: (
                1 if x.get("augmented") else 0,
                -int(x.get("heat") or 0),
                x.get("title") or "",
            )
        )
        today = _today_cn()
        self_built = (day.get("source") or "") == "self_aggregate"
        return {
            "ok": True,
            "stale": latest != today,
            "date": latest,
            "self_built": self_built,
            "sources": day.get("sources") or [],
            "total_count": day.get("total_count") or len(arts),
            "articles": arts[:limit],
            "site": "" if self_built else f"https://github.com/{ai_news_daily.REPO}",
        }
    except Exception:
        return None


def _daily_news_from_wiki(limit: int) -> Optional[Dict[str, Any]]:
    """回退：知识库 04_industry 中已入库的 ai_news_daily 条目。"""
    ind = _wiki_root() / "04_industry"
    if not ind.is_dir():
        return None
    files = sorted(
        ind.glob("ai_news_daily_*.md"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not files:
        return None
    arts: List[Dict[str, Any]] = []
    for f in files[:limit]:
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        title = _title_from_md(f)
        url = ""
        m = re.search(r'^url:\s*["\']?(.+?)["\']?\s*$', text, re.M)
        if m:
            url = m.group(1).strip()
        if not url:
            m2 = re.search(r"https?://[^\s\)\"']+", text)
            url = m2.group(0) if m2 else ""
        summary = ""
        for line in text.splitlines():
            s = line.strip()
            if not s or s.startswith("#") or s.startswith("---") or s.startswith("**") or s.startswith("source"):
                continue
            if ":" in s and len(s) < 80 and re.match(r"^[a-z_]+:", s):
                continue
            summary = s[:280]
            break
        arts.append(
            {
                "title": title,
                "url": url or ("/ai-wiki?section=frontier&path=" + f.relative_to(_wiki_root()).as_posix()),
                "summary": summary,
                "category": "行业动态",
                "category_zh": "行业动态",
                "source": "本地知识库",
                "heat": 0,
                "date": "",
            }
        )
    if not arts:
        return None
    return {
        "ok": True,
        "stale": True,
        "date": "",
        "total_count": len(arts),
        "articles": arts,
        "site": "",
    }


# 兼容旧 API 名
def tree_legacy(layer_id: str = "main") -> Dict[str, Any]:
    mapping = {
        "main": "base",
        "curriculum": "home",
        "engineering": "base",
        "code": "code",
        "frontier": "frontier",
    }
    return tree(mapping.get(layer_id, layer_id))
