# -*- coding: utf-8 -*-
"""个人能力雷达：本地 workspace 历史聚合（独立部署，不读外部业务库）。"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from config import WORKSPACE

RADAR_DIMENSIONS = (
    "技术深度",
    "工程规范",
    "业务表达",
    "创新亮点",
    "文档完整度",
    "可落地性",
)
MAX_HISTORY = 30
HISTORY_LIMIT = 10
DB_FETCH_LIMIT = 200

_PROFILE_DIR = WORKSPACE / "profile"
_HISTORY_FILE = _PROFILE_DIR / "radar_history.json"


def _ensure() -> None:
    _PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    if not _HISTORY_FILE.is_file():
        _HISTORY_FILE.write_text("[]", encoding="utf-8")


def _normalize_scores(scores: Any) -> Dict[str, float]:
    if not isinstance(scores, dict):
        return {}
    out: Dict[str, float] = {}
    for k, v in scores.items():
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        out[str(k)] = max(0.0, min(100.0, fv))
    return out


def _fmt_ts(v: Any) -> str:
    if isinstance(v, (int, float)) and float(v) > 0:
        try:
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(v)))
        except (OverflowError, OSError, ValueError):
            pass
    return str(v or "")


def _ts_value(v: Any) -> int:
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str) and v.strip():
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
            try:
                return int(time.mktime(time.strptime(v.strip()[:19], fmt)))
            except ValueError:
                continue
    return 0


def load_history() -> List[Dict[str, Any]]:
    _ensure()
    try:
        data = json.loads(_HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(items: List[Dict[str, Any]]) -> None:
    _ensure()
    _HISTORY_FILE.write_text(
        json.dumps(items[:MAX_HISTORY], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def append_entry(
    *,
    title: str,
    scores: Dict[str, float],
    report_path: str = "",
    report_excerpt: str = "",
    source_file: str = "",
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    sc = _normalize_scores(scores)
    for d in RADAR_DIMENSIONS:
        sc.setdefault(d, 0.0)
    try:
        from config import current_request_user_id

        uid = int(user_id) if user_id is not None else current_request_user_id()
    except Exception:
        uid = int(user_id) if user_id is not None else None
    entry = {
        "id": uuid.uuid4().hex[:12],
        "user_id": uid,
        "title": (title or "项目分析").strip()[:80],
        "scores": {d: sc.get(d, 0.0) for d in RADAR_DIMENSIONS},
        "report_path": report_path or "",
        "report_excerpt": (report_excerpt or "")[:400],
        "source_file": source_file or "",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ts": int(time.time()),
        "source": "local",
        "source_label": "智能体",
    }
    items = load_history()
    items.insert(0, entry)
    save_history(items)
    return entry


def load_db_project_entries(user_id: int, *, fetch_limit: int = DB_FETCH_LIMIT) -> List[Dict[str, Any]]:
    """独立部署不再读取外部业务库，保留空实现以兼容旧调用。"""
    _ = (user_id, fetch_limit)
    return []


def _local_as_entries(items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for item in items:
        sc = _normalize_scores(item.get("scores"))
        eid = str(item.get("id") or "")
        if not eid.startswith("local-") and not eid.startswith("db-"):
            eid = f"local-{eid}" if eid else f"local-{uuid.uuid4().hex[:8]}"
        try:
            owner = int(item["user_id"]) if item.get("user_id") is not None else None
        except (TypeError, ValueError):
            owner = None
        out.append(
            {
                "id": eid,
                "user_id": owner,
                "title": (item.get("title") or "项目分析").strip()[:80],
                "scores": {d: sc.get(d, 0.0) for d in RADAR_DIMENSIONS} if sc else {},
                "report_path": item.get("report_path") or "",
                "report_excerpt": (item.get("report_excerpt") or "")[:400],
                "source_file": item.get("source_file") or "",
                "created_at": item.get("created_at") or _fmt_ts(item.get("ts")),
                "ts": _ts_value(item.get("ts") or item.get("created_at")),
                "source": "local",
                "source_label": "智能体",
                "has_scores": bool(sc),
            }
        )
    return out


def aggregate_radar(
    user_id: Optional[int] = None,
    history_limit: int = HISTORY_LIMIT,
) -> Dict[str, Any]:
    history_limit = max(1, min(int(history_limit), HISTORY_LIMIT))
    local_items = _local_as_entries(load_history())
    if user_id is not None:
        uid = int(user_id)
        local_items = [x for x in local_items if x.get("user_id") == uid]
    db_items = load_db_project_entries(int(user_id)) if user_id else []

    merged = local_items + db_items
    merged.sort(key=lambda x: int(x.get("ts") or 0), reverse=True)

    scored = [x for x in merged if x.get("has_scores") and _normalize_scores(x.get("scores"))]
    dim_values: Dict[str, List[float]] = {d: [] for d in RADAR_DIMENSIONS}
    for item in scored:
        sc = _normalize_scores(item.get("scores"))
        for d in RADAR_DIMENSIONS:
            if d in sc:
                dim_values[d].append(sc[d])

    values = [
        round(sum(dim_values[d]) / len(dim_values[d]), 1) if dim_values[d] else 0.0
        for d in RADAR_DIMENSIONS
    ]

    db_n = sum(1 for x in scored if x.get("source") == "database")
    local_n = sum(1 for x in scored if x.get("source") == "local")
    scored_n = len(scored)
    total = len(merged)

    if not scored_n:
        hint = "暂无带评分的项目分析。可在对话中分析项目后查看能力雷达。"
    else:
        parts = []
        if local_n:
            parts.append(f"智能体 {local_n} 次")
        hint = (
            f"综合能力画像：共 {scored_n} 次有效评分"
            + (f"（{' + '.join(parts)}）" if parts else "")
            + "，各维度取历次平均 0–100。"
        )
        if total > history_limit:
            hint += f" 下方展示最近 {history_limit} 条。"

    return {
        "dimensions": list(RADAR_DIMENSIONS),
        "values": values,
        "project_count": scored_n,
        "total_project_count": total,
        "db_count": db_n,
        "local_count": local_n,
        "history_limit": history_limit,
        "history": merged[:history_limit],
        "hint": hint,
        "suggestions": build_improvement_suggestions(
            {d: v for d, v in zip(RADAR_DIMENSIONS, values)}
        ),
    }


# 各维度可执行提升建议（按分数档位）
_DIM_ADVICE: Dict[str, Dict[str, str]] = {
    "技术深度": {
        "low": "补齐核心栈原理与边界场景：挑 1 个关键模块做源码精读，并写清难点与权衡。",
        "mid": "在现有实现上增加对比实验或性能/正确性基准，用数据证明技术选择。",
        "high": "沉淀可复用的技术决策记录（ADR），并带教他人复现关键路径。",
    },
    "工程规范": {
        "low": "统一目录、依赖与配置；补 README、.env.example、基础 lint/格式化。",
        "mid": "补齐单元/集成测试与 CI 门禁，关键路径至少可一键跑通。",
        "high": "完善可观测性（日志分级、错误码）与发布回滚检查清单。",
    },
    "业务表达": {
        "low": "用一页说明写清用户、场景、输入输出与成功标准，避免只讲技术细节。",
        "mid": "补充用户故事与演示脚本，能在 3 分钟内讲清价值与流程。",
        "high": "准备答辩追问话术：竞品差异、边界条件、失败兜底。",
    },
    "创新亮点": {
        "low": "明确相对常规方案的差异点：数据、交互或算法上至少一项可验证创新。",
        "mid": "把亮点做成可演示对比（前后效果/消融），并量化收益。",
        "high": "扩展到可迁移场景，写清适用边界与复用方式。",
    },
    "文档完整度": {
        "low": "补齐安装运行、目录说明与接口/数据格式文档，保证新人可按文档跑通。",
        "mid": "补充架构图、数据流与常见问题；关键配置用表格列出。",
        "high": "维护变更日志与验收清单，文档与代码同步更新。",
    },
    "可落地性": {
        "low": "收敛最小可运行闭环：固定环境、一键启动、样例数据与预期结果。",
        "mid": "补部署说明与失败恢复步骤，验证真实数据/真实机环境下的稳定性。",
        "high": "明确运维指标与迭代节奏，形成可持续交付节奏。",
    },
}


def build_improvement_suggestions(scores: Any) -> List[Dict[str, Any]]:
    """根据六维分数生成右侧提升建议（弱项优先）。"""
    sc = _normalize_scores(scores)
    items: List[Dict[str, Any]] = []
    for d in RADAR_DIMENSIONS:
        score = float(sc.get(d, 0.0))
        if score < 70:
            level, tip = "优先提升", "low"
        elif score < 85:
            level, tip = "巩固加强", "mid"
        else:
            level, tip = "保持优势", "high"
        advice = (_DIM_ADVICE.get(d) or {}).get(tip) or "结合项目报告中的改进路线持续迭代。"
        items.append(
            {
                "dimension": d,
                "score": round(score, 1),
                "level": level,
                "advice": advice,
            }
        )
    # 分数从低到高：弱项在上
    items.sort(key=lambda x: (x["score"], x["dimension"]))
    return items


def record_project_analysis(
    *,
    report: str,
    title: str = "",
    report_path: str = "",
    source_file: str = "",
    material_hint: str = "",
    user_id: Optional[int] = None,
) -> Dict[str, Any]:
    """智能体项目分析完成后写入本地雷达历史。"""
    scores = extract_scores_from_report(report, material_hint=material_hint or title)
    entry = append_entry(
        title=title or "项目分析",
        scores=scores,
        report_path=report_path,
        report_excerpt=(report or "")[:400],
        source_file=source_file,
        user_id=user_id,
    )
    return {"scores": scores, "entry": entry}


def extract_scores_from_report(report: str, material_hint: str = "") -> Dict[str, float]:
    """优先解析报告末尾 SCORES_JSON；否则二次 LLM；再失败启发式。"""
    text = report or ""
    m = re.search(r"SCORES_JSON\s*:\s*(\{[^}]+\})", text, re.I)
    if m:
        try:
            data = json.loads(m.group(1))
            sc = _normalize_scores(data)
            if len(sc) >= 4:
                for d in RADAR_DIMENSIONS:
                    sc.setdefault(d, 50.0)
                return {d: float(sc[d]) for d in RADAR_DIMENSIONS}
        except Exception:
            pass

    from config import LLM_MODEL, LLM_TEMPERATURE
    from tools.research import _llm

    dims = "、".join(RADAR_DIMENSIONS)
    prompt = (
        f"根据以下项目分析报告，给出六维能力分数（0-100 整数）。维度：{dims}。\n"
        "只输出 JSON 对象，不要 markdown 围栏，不要其它文字。示例："
        '{"技术深度":72,"工程规范":65,"业务表达":70,"创新亮点":60,"文档完整度":55,"可落地性":68}\n\n'
        f"材料提示：{(material_hint or '')[:500]}\n\n报告：\n{(report or '')[:12000]}"
    )
    try:
        from vendor.openai_compat import analysis_completion_kwargs, message_text

        client = _llm()
        kw = analysis_completion_kwargs(float(LLM_TEMPERATURE or 1))
        resp = client.chat.completions.create(
            model=LLM_MODEL,
            messages=[
                {"role": "system", "content": "你只输出合法 JSON 对象。"},
                {"role": "user", "content": prompt},
            ],
            max_tokens=400,
            **kw,
        )
        raw = message_text(resp.choices[0].message)
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)
        data = json.loads(raw)
        sc = _normalize_scores(data)
        if len(sc) >= 4:
            for d in RADAR_DIMENSIONS:
                sc.setdefault(d, 50.0)
            return {d: sc[d] for d in RADAR_DIMENSIONS}
    except Exception:
        pass
    return _heuristic_scores(report)


def _heuristic_scores(report: str) -> Dict[str, float]:
    text = report or ""
    m = re.search(r"总分[^\d]{0,8}(\d{1,3})", text)
    base = float(m.group(1)) if m else 62.0
    base = max(35.0, min(92.0, base))
    offsets = (4, -2, 1, -5, -8, 2)
    return {
        d: max(0.0, min(100.0, round(base + off, 1)))
        for d, off in zip(RADAR_DIMENSIONS, offsets)
    }


def get_entry(entry_id: str) -> Optional[Dict[str, Any]]:
    eid = (entry_id or "").strip()
    if not eid:
        return None
    for item in _local_as_entries(load_history()):
        if str(item.get("id")) == eid or str(item.get("id")) == f"local-{eid}":
            return item
    return None
