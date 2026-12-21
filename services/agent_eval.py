# -*- coding: utf-8 -*-
"""智能体轨迹评测：工具轨迹指标 + 与 cosight_verify 衔接。

四维闭环中的「可独立验证」层：
- 输入：question / tool_trace / reply / 交付文件
- 输出：trajectory 分数（EM / Inclusion / 顺序 / 禁选）+ 可选 L0 交付验收
不依赖在线 LLM，便于 CI 回归。
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

ROOT = Path(__file__).resolve().parents[1]
EVALS_DIR = ROOT / "evals"
logger = logging.getLogger(__name__)
_shadow_lock = threading.Lock()

#: 导出类工具（任一命中即可）
EXPORT_TOOLS = (
    "md_to_docx",
    "md_to_pdf",
    "template_fill",
    "template_fill_docx",
    "docx_inplace_fill",
    "create_document",
    "write_file",
    "file_saver",
    "export_pdf",
)
#: 新闻简报类工具
NEWS_TOOLS = (
    "ai_news_today",
    "ai_news_daily",
    "ai_news_search",
    "get_today_news",
    "web_search",
    "tavily_search",
)
#: 扫描类
SCAN_TOOLS = ("scan_document",)
#: 分析类
ANALYZE_TOOLS = ("analyze_project_or_resume",)


def _env_flag(name: str, default: str = "0") -> bool:
    return (os.environ.get(name) or default).strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def shadow_enabled() -> bool:
    """在线影子评测开关。默认关：只记分、不进决策；打开后桥接层发 eval_shadow 事件。"""
    return _env_flag("AGENT_EVAL_SHADOW", "0")


def shadow_log_path() -> Path:
    env = (os.environ.get("AGENT_EVAL_SHADOW_LOG") or "").strip()
    if env:
        return Path(env)
    try:
        from config import WORKSPACE

        return Path(WORKSPACE) / "logs" / "agent_eval_shadow.jsonl"
    except Exception:
        return ROOT / "workspace" / "logs" / "agent_eval_shadow.jsonl"


def persist_shadow(result: Dict[str, Any], *, user_id: Optional[int] = None) -> None:
    """把影子分写入 JSONL；可选记一条 activity。失败静默。"""
    try:
        path = shadow_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        traj = result.get("trajectory") or {}
        ver = result.get("verify") or {}
        row = {
            "ts": int(time.time()),
            "ok": bool(result.get("ok")),
            "score": float(result.get("score") or 0.0),
            "traj_ok": bool(traj.get("ok")),
            "verify_ok": None if not ver else bool(ver.get("ok")),
            "predicted_tools": list(traj.get("predicted_tools") or [])[:20],
            "blocking": list(ver.get("blocking") or [])[:8],
            "question": str(result.get("question") or "")[:200],
            "user_id": user_id,
        }
        line = json.dumps(row, ensure_ascii=False)
        with _shadow_lock:
            with path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception as e:  # noqa: BLE001
        logger.warning("persist_shadow jsonl failed: %s", e)
    try:
        from services import activity_log as AL

        AL.record(
            user_id=user_id,
            event_type="agent.eval.shadow",
            status="ok" if result.get("ok") else "fail",
            resource_type="eval",
            resource_id="shadow",
            meta={
                "score": result.get("score"),
                "traj_ok": (result.get("trajectory") or {}).get("ok"),
                "verify_ok": (result.get("verify") or {}).get("ok")
                if result.get("verify")
                else None,
                "tools": list((result.get("trajectory") or {}).get("predicted_tools") or [])[
                    :12
                ],
            },
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("persist_shadow activity failed: %s", e)


def normalize_tool_name(raw: Any) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    # 兼容 OpenAI tool call 形态与 Cosight trace
    if s.startswith("functions."):
        s = s[len("functions.") :]
    return s.lower().replace("-", "_")


def extract_tool_names(tool_trace: Sequence[Dict[str, Any]] | None) -> List[str]:
    out: List[str] = []
    for item in tool_trace or []:
        if not isinstance(item, dict):
            continue
        name = item.get("tool") or item.get("name") or item.get("tool_name")
        n = normalize_tool_name(name)
        if n:
            out.append(n)
    return out


def score_tool_exact(pred: Sequence[str], expected: Sequence[str]) -> Dict[str, Any]:
    p = [normalize_tool_name(x) for x in pred if normalize_tool_name(x)]
    e = [normalize_tool_name(x) for x in expected if normalize_tool_name(x)]
    ok = p == e
    return {
        "metric": "tool_exact_match",
        "ok": ok,
        "score": 1.0 if ok else 0.0,
        "predicted": p,
        "expected": e,
    }


def score_tool_inclusion(
    pred: Sequence[str],
    must_include: Sequence[str],
    *,
    any_of_groups: Sequence[Sequence[str]] | None = None,
) -> Dict[str, Any]:
    """Inclusion：必须出现的工具；另可要求「每组至少命中一个」。"""
    pset = {normalize_tool_name(x) for x in pred if normalize_tool_name(x)}
    must = [normalize_tool_name(x) for x in must_include if normalize_tool_name(x)]
    missing = [t for t in must if t not in pset]
    group_miss: List[List[str]] = []
    for group in any_of_groups or []:
        g = [normalize_tool_name(x) for x in group if normalize_tool_name(x)]
        if g and not any(t in pset for t in g):
            group_miss.append(g)
    ok = not missing and not group_miss
    hit = len(must) - len(missing)
    # must 与 any_of 各组各占 1 权；仅 must 为空时不要用假分母稀释分数
    denom = len(must)
    g_total = len(list(any_of_groups or []))
    g_hit = g_total - len(group_miss)
    score = (hit + g_hit) / max(1, denom + g_total)
    return {
        "metric": "tool_inclusion",
        "ok": ok,
        "score": float(score),
        "missing": missing,
        "group_miss": group_miss,
        "predicted": sorted(pset),
    }


def score_tool_order(
    pred: Sequence[str],
    ordered_pairs: Sequence[Sequence[str]],
) -> Dict[str, Any]:
    """软顺序：要求 pair[0] 首次出现不晚于 pair[1]（二者都出现时）。"""
    p = [normalize_tool_name(x) for x in pred if normalize_tool_name(x)]
    index = {name: i for i, name in enumerate(p)}
    failed: List[List[str]] = []
    checked = 0
    for pair in ordered_pairs or []:
        if len(pair) < 2:
            continue
        a, b = normalize_tool_name(pair[0]), normalize_tool_name(pair[1])
        if not a or not b:
            continue
        if a not in index or b not in index:
            continue
        checked += 1
        if index[a] > index[b]:
            failed.append([a, b])
    ok = not failed
    score = 1.0 if checked == 0 else (checked - len(failed)) / checked
    return {
        "metric": "tool_order",
        "ok": ok,
        "score": float(score),
        "checked": checked,
        "failed_pairs": failed,
    }


def score_forbid_tools(pred: Sequence[str], forbid: Sequence[str]) -> Dict[str, Any]:
    pset = {normalize_tool_name(x) for x in pred if normalize_tool_name(x)}
    hit = [normalize_tool_name(x) for x in forbid if normalize_tool_name(x) in pset]
    ok = not hit
    return {
        "metric": "forbid_tools",
        "ok": ok,
        "score": 1.0 if ok else 0.0,
        "hit": hit,
    }


def score_trajectory(
    tool_trace: Sequence[Dict[str, Any]] | None,
    expect: Dict[str, Any],
) -> Dict[str, Any]:
    """按用例 expect 字段打轨迹分。

    expect 可选键：
      - tools_exact: list[str]
      - tools_must: list[str]
      - tools_any_of: list[list[str]]
      - tools_order: list[[a,b], ...]
      - forbid_tools: list[str]
    """
    pred = extract_tool_names(tool_trace)
    checks: List[Dict[str, Any]] = []
    exp = expect or {}

    if exp.get("tools_exact") is not None:
        checks.append(score_tool_exact(pred, list(exp.get("tools_exact") or [])))
    if exp.get("tools_must") or exp.get("tools_any_of"):
        checks.append(
            score_tool_inclusion(
                pred,
                list(exp.get("tools_must") or []),
                any_of_groups=list(exp.get("tools_any_of") or []),
            )
        )
    if exp.get("tools_order"):
        checks.append(score_tool_order(pred, list(exp.get("tools_order") or [])))
    if exp.get("forbid_tools"):
        checks.append(score_forbid_tools(pred, list(exp.get("forbid_tools") or [])))

    if not checks:
        checks.append(
            {
                "metric": "no_tool_expect",
                "ok": True,
                "score": 1.0,
                "note": "用例未声明工具期望",
            }
        )

    ok = all(bool(c.get("ok")) for c in checks)
    score = sum(float(c.get("score") or 0.0) for c in checks) / max(1, len(checks))
    return {
        "ok": ok,
        "score": round(score, 4),
        "predicted_tools": pred,
        "checks": checks,
    }


def materialize_fixture_files(
    tmp: Path, files: Sequence[Dict[str, Any]] | None
) -> List[Path]:
    out: List[Path] = []
    for meta in files or []:
        if not isinstance(meta, dict):
            continue
        name = str(meta.get("name") or "").strip()
        if not name or "/" in name or "\\" in name or name in (".", ".."):
            continue
        path = tmp / name
        path.parent.mkdir(parents=True, exist_ok=True)
        text = meta.get("text")
        if isinstance(text, str):
            path.write_text(text, encoding="utf-8")
        else:
            size = int(meta.get("size") or 4096)
            size = max(1, min(size, 2_000_000))
            path.write_bytes(b"x" * size)
        out.append(path)
    return out


def build_live_expect(
    *,
    want_files: bool = False,
    exts: Sequence[str] = (),
    news: bool = False,
    is_scan: bool = False,
    is_analyze: bool = False,
    forbid_tools: Sequence[str] | None = None,
) -> Dict[str, Any]:
    """由桥接层已有意图信号拼出软期望（不重写路由逻辑）。"""
    expect: Dict[str, Any] = {
        "want_files": bool(want_files),
        "news": bool(news),
    }
    if exts:
        expect["exts"] = [str(x).lower() if str(x).startswith(".") else f".{x}" for x in exts]
    must: List[str] = []
    any_of: List[List[str]] = []
    if is_scan:
        must.extend(SCAN_TOOLS)
    if is_analyze:
        must.append(ANALYZE_TOOLS[0])
    if news and not want_files:
        any_of.append(list(NEWS_TOOLS))
    if want_files and not is_scan:
        # 扫描另有 must；一般导出要求命中任一导出工具
        any_of.append(list(EXPORT_TOOLS))
    if must:
        expect["tools_must"] = must
    if any_of:
        expect["tools_any_of"] = any_of
    if forbid_tools:
        expect["forbid_tools"] = [normalize_tool_name(x) for x in forbid_tools]
    if is_analyze and want_files:
        expect["tools_order"] = [[ANALYZE_TOOLS[0], "md_to_docx"]]
    return expect


def score_live(
    *,
    question: str,
    reply: str,
    tool_trace: Sequence[Dict[str, Any]] | None,
    expect: Dict[str, Any],
    verify: Optional[Dict[str, Any]] = None,
    workspace: Optional[Path] = None,
    new_files: Sequence[Path] | None = None,
    run_verify: bool = False,
) -> Dict[str, Any]:
    """对真实一轮执行打影子分。默认复用已有 verify，不二次验收。"""
    traj = score_trajectory(tool_trace, expect)
    result: Dict[str, Any] = {
        "id": "live",
        "suite": "shadow",
        "ok": bool(traj.get("ok")),
        "score": float(traj.get("score") or 0.0),
        "trajectory": traj,
        "verify": None,
        "expect": expect,
        "question": (question or "")[:200],
    }

    ver_summary: Optional[Dict[str, Any]] = None
    if verify is not None:
        ver_summary = {
            "ok": bool(verify.get("ok")),
            "level": verify.get("level"),
            "blocking": [
                (i.get("code") if isinstance(i, dict) else i)
                for i in (verify.get("blocking") or [])
            ],
            "issues": [
                (i.get("code") if isinstance(i, dict) else i)
                for i in (verify.get("issues") or [])
            ],
        }
    elif run_verify and workspace is not None:
        from services import cosight_verify as V

        raw = V.verify_delivery(
            question=question,
            reply=reply,
            workspace=workspace,
            new_files=list(new_files or []),
            tool_trace=list(tool_trace or []),
            want_files=bool(expect.get("want_files")),
            exts=tuple(expect.get("exts") or ()),
            news=bool(expect.get("news")),
        )
        ver_summary = {
            "ok": bool(raw.get("ok")),
            "level": raw.get("level"),
            "blocking": [i.get("code") for i in (raw.get("blocking") or [])],
            "issues": [i.get("code") for i in (raw.get("issues") or [])],
        }

    if ver_summary is not None:
        result["verify"] = ver_summary
        result["ok"] = bool(result["ok"] and ver_summary.get("ok"))
        result["score"] = round(
            0.5 * float(traj.get("score") or 0.0)
            + 0.5 * (1.0 if ver_summary.get("ok") else 0.0),
            4,
        )
    return result


def shadow_event(result: Dict[str, Any]) -> Dict[str, Any]:
    """SSE 旁路事件：前端可忽略；供编排观测与回归。"""
    traj = result.get("trajectory") or {}
    ver = result.get("verify") or {}
    return {
        "type": "eval_shadow",
        "ok": bool(result.get("ok")),
        "score": float(result.get("score") or 0.0),
        "traj_ok": bool(traj.get("ok")),
        "verify_ok": None if not ver else bool(ver.get("ok")),
        "predicted_tools": list(traj.get("predicted_tools") or [])[:20],
        "blocking": list(ver.get("blocking") or [])[:8],
        "mode": "cosight",
    }


def maybe_shadow_score(
    *,
    question: str,
    reply: str,
    tool_trace: Sequence[Dict[str, Any]] | None,
    want_files: bool,
    exts: Sequence[str],
    news: bool,
    is_scan: bool = False,
    is_analyze: bool = False,
    verify: Optional[Dict[str, Any]] = None,
    user_id: Optional[int] = None,
    persist: bool = True,
) -> Optional[Dict[str, Any]]:
    """开关关闭返回 None；异常吞掉，永不影响主路径。"""
    if not shadow_enabled():
        return None
    try:
        expect = build_live_expect(
            want_files=want_files,
            exts=exts,
            news=news,
            is_scan=is_scan,
            is_analyze=is_analyze,
        )
        result = score_live(
            question=question,
            reply=reply,
            tool_trace=tool_trace,
            expect=expect,
            verify=verify,
        )
        if persist and result is not None:
            persist_shadow(result, user_id=user_id)
        return result
    except Exception as e:  # noqa: BLE001 - 影子旁路
        logger.warning("agent_eval shadow failed: %s", e)
        return None


def score_case(
    case: Dict[str, Any],
    *,
    workspace: Optional[Path] = None,
    run_verify: bool = True,
) -> Dict[str, Any]:
    """对单条离线用例打分（轨迹 + 可选 L0 交付）。"""
    from services import cosight_verify as V

    cid = str(case.get("id") or case.get("name") or "case")
    suite = str(case.get("suite") or "regression")
    question = str(case.get("question") or "")
    expect = dict(case.get("expect") or {})
    fixture = dict(case.get("fixture") or {})
    tool_trace = list(fixture.get("tool_trace") or [])
    reply = str(fixture.get("reply") or "")
    expect_fail = bool(case.get("expect_fail"))

    traj = score_trajectory(tool_trace, expect)
    result: Dict[str, Any] = {
        "id": cid,
        "suite": suite,
        "ok": bool(traj.get("ok")),
        "score": float(traj.get("score") or 0.0),
        "trajectory": traj,
        "verify": None,
        "expect_fail": expect_fail,
    }

    if run_verify and workspace is not None:
        files = materialize_fixture_files(workspace, fixture.get("files"))
        want_files = bool(expect.get("want_files"))
        exts = tuple(expect.get("exts") or ())
        verify = V.verify_delivery(
            question=question,
            reply=reply,
            workspace=workspace,
            new_files=files,
            tool_trace=tool_trace,
            want_files=want_files,
            exts=exts,
            news=bool(expect.get("news")),
        )
        result["verify"] = {
            "ok": bool(verify.get("ok")),
            "level": verify.get("level"),
            "blocking": [i.get("code") for i in (verify.get("blocking") or [])],
            "issues": [i.get("code") for i in (verify.get("issues") or [])],
        }
        result["ok"] = bool(result["ok"] and verify.get("ok"))
        # 轨迹与交付各半
        result["score"] = round(
            0.5 * float(traj.get("score") or 0.0)
            + 0.5 * (1.0 if verify.get("ok") else 0.0),
            4,
        )
    return result


def load_cases(path: Path) -> List[Dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".jsonl":
        cases: List[Dict[str, Any]] = []
        for i, line in enumerate(text.splitlines(), 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError(f"{path}:{i} 需要 JSON object")
            cases.append(obj)
        return cases
    data = json.loads(text)
    if isinstance(data, list):
        return [x for x in data if isinstance(x, dict)]
    if isinstance(data, dict) and isinstance(data.get("cases"), list):
        return [x for x in data["cases"] if isinstance(x, dict)]
    raise ValueError(f"无法解析用例文件: {path}")


def iter_suite_files(suite: str = "regression") -> List[Path]:
    base = EVALS_DIR / suite
    if not base.is_dir():
        return []
    files = sorted(base.glob("*.jsonl")) + sorted(base.glob("*.json"))
    return [p for p in files if p.name.lower() != "readme.md"]


def run_suite(
    suite: str = "regression",
    *,
    case_ids: Optional[Iterable[str]] = None,
    tmp_root: Optional[Path] = None,
) -> Dict[str, Any]:
    want = {str(x) for x in (case_ids or []) if str(x)}
    files = iter_suite_files(suite)
    if not files:
        return {
            "suite": suite,
            "ok": False,
            "error": f"未找到用例目录 evals/{suite}",
            "results": [],
        }

    import tempfile

    results: List[Dict[str, Any]] = []
    for fp in files:
        for case in load_cases(fp):
            cid = str(case.get("id") or "")
            if want and cid not in want:
                continue
            if tmp_root is not None:
                ws = tmp_root / (cid or "case")
                ws.mkdir(parents=True, exist_ok=True)
                results.append(score_case(case, workspace=ws, run_verify=True))
            else:
                with tempfile.TemporaryDirectory(prefix="agent_eval_") as td:
                    results.append(
                        score_case(case, workspace=Path(td), run_verify=True)
                    )

    n = len(results)
    n_ok = sum(1 for r in results if r.get("ok"))
    # expect_fail：故意失败样例 —— 实际 FAIL 才算闸门生效；误 PASS 则套件失败
    gate_ok = True
    unexpected_pass: List[str] = []
    unexpected_fail: List[str] = []
    for r in results:
        ef = bool(r.get("expect_fail"))
        if ef and r.get("ok"):
            gate_ok = False
            unexpected_pass.append(str(r.get("id")))
        elif not ef and not r.get("ok"):
            gate_ok = False
            unexpected_fail.append(str(r.get("id")))
    avg = (sum(float(r.get("score") or 0.0) for r in results) / n) if n else 0.0
    return {
        "suite": suite,
        "ok": n > 0 and gate_ok,
        "total": n,
        "passed": n_ok,
        "failed": n - n_ok,
        "avg_score": round(avg, 4),
        "unexpected_pass": unexpected_pass,
        "unexpected_fail": unexpected_fail,
        "results": results,
    }


def summarize(report: Dict[str, Any]) -> str:
    lines = [
        f"suite={report.get('suite')} ok={report.get('ok')} "
        f"passed={report.get('passed')}/{report.get('total')} "
        f"avg_score={report.get('avg_score')}",
    ]
    if report.get("unexpected_fail"):
        lines.append(f"  unexpected_fail={report['unexpected_fail']}")
    if report.get("unexpected_pass"):
        lines.append(f"  unexpected_pass={report['unexpected_pass']}")
    for r in report.get("results") or []:
        ef = " expect_fail" if r.get("expect_fail") else ""
        mark = "PASS" if r.get("ok") else "FAIL"
        lines.append(f"  [{mark}] {r.get('id')} score={r.get('score')}{ef}")
        if not r.get("ok") and not r.get("expect_fail"):
            traj = r.get("trajectory") or {}
            for c in traj.get("checks") or []:
                if not c.get("ok"):
                    lines.append(f"    - traj.{c.get('metric')}: {c}")
            ver = r.get("verify") or {}
            if ver and not ver.get("ok"):
                lines.append(f"    - verify.blocking={ver.get('blocking')}")
    return "\n".join(lines)
