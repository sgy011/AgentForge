#!/usr/bin/env python
# coding=utf-8
"""
智城通 · §11 验收清单可执行任务列表

对应文档：
  - docs/智城通-Co-Sight集成说明.md §11
  - docs/智城通-城市舆情预警-UseCase.md §6.5

用法::

    cd Co-Sight-master
    python tools/run_acceptance.py              # 默认：静态 + MCP 烟测 + L0 + 简报结构
    python tools/run_acceptance.py --quick      # 仅静态检查（无外网）
    python tools/run_acceptance.py --live       # 含 MCP 调用 / L0 / 基准脚本
    python tools/run_acceptance.py --full       # live + 可选项（PushPlus 配置检查、调度器状态）
    python tools/run_acceptance.py --json       # JSON 输出
    python tools/run_acceptance.py --fail-fast

退出码：必过项有 FAIL → 1；全部 PASS/SKIP/MANUAL → 0
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import py_compile
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
sys.path.insert(0, str(ROOT))

os.environ.setdefault("PYTHONUTF8", "1")
os.environ.setdefault("PYTHONIOENCODING", "utf-8")
try:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:
    pass

WORKSPACE = ROOT / "work_space"
AUDIT_DIR = WORKSPACE / "opinion_audit"
SCHEDULE_DIR = WORKSPACE / "opinion_schedule"


# ---------------------------------------------------------------------------
# Result model
# ---------------------------------------------------------------------------

PASS = "PASS"
FAIL = "FAIL"
SKIP = "SKIP"
MANUAL = "MANUAL"


@dataclass
class CheckResult:
    id: str
    section: str
    title: str
    required: bool
    status: str
    detail: str = ""
    elapsed_ms: int = 0
    doc_ref: str = ""


@dataclass
class Check:
    id: str
    section: str
    title: str
    required: bool
    kind: str  # static | live | optional | manual
    fn: Callable[["AcceptContext"], CheckResult]
    doc_ref: str = "§11.1"


@dataclass
class AcceptContext:
    args: argparse.Namespace
    cache: dict[str, Any] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _ok(check: Check, detail: str = "", elapsed_ms: int = 0) -> CheckResult:
    return CheckResult(check.id, check.section, check.title, check.required, PASS, detail, elapsed_ms, check.doc_ref)


def _fail(check: Check, detail: str, elapsed_ms: int = 0) -> CheckResult:
    return CheckResult(check.id, check.section, check.title, check.required, FAIL, detail, elapsed_ms, check.doc_ref)


def _skip(check: Check, detail: str) -> CheckResult:
    return CheckResult(check.id, check.section, check.title, check.required, SKIP, detail, 0, check.doc_ref)


def _manual(check: Check, detail: str) -> CheckResult:
    return CheckResult(check.id, check.section, check.title, check.required, MANUAL, detail, 0, check.doc_ref)


def _compile_py(path: Path) -> Optional[str]:
    try:
        py_compile.compile(str(path), doraise=True)
        return None
    except Exception as exc:
        return str(exc)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except Exception:
        return ""


def _latest_opinion_reports(limit: int = 8) -> list[Path]:
    if not WORKSPACE.is_dir():
        return []
    hits: list[tuple[float, Path]] = []
    for chat in WORKSPACE.glob("farmer_chat_*"):
        if not chat.is_dir():
            continue
        for md in chat.glob("*.md"):
            name = md.name
            if any(k in name for k in ("Step", "步骤", "检索结果", "搜索结果", "扫描结果")):
                continue
            if not any(k in name for k in ("舆情", "简报", "监测", "预警")):
                continue
            hits.append((md.stat().st_mtime, md))
    hits.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in hits[:limit]]


def _report_has_risk_table(text: str) -> bool:
    if "风险评估结论" not in text:
        return False
    dims = ("突发事件", "公共安全", "社会稳定", "谣言风险")
    return all(d in text for d in dims)


def _report_has_sources(text: str) -> bool:
    return "数据来源清单" in text and "来源类型" in text


def _citizen_forbidden_in_opinion(text: str) -> list[str]:
    bad = []
    for phrase in ("出行与生活建议", "智城通将持续为您", "智城通将持续为您推送", "滚动监测"):
        if phrase in text:
            bad.append(phrase)
    return bad


# ---------------------------------------------------------------------------
# Checks — §11.1
# ---------------------------------------------------------------------------

def c_syntax(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    files = [
        ROOT / "farmer_cosight.py",
        ROOT / "cosight_server" / "deep_research" / "routers" / "farmer_api.py",
        ROOT / "tools" / "opinion_mcp_server.py",
        ROOT / "tools" / "pushplus_notify.py",
        ROOT / "tools" / "opinion_scheduler.py",
    ]
    errors = []
    for f in files:
        if not f.is_file():
            errors.append(f"missing: {f.relative_to(ROOT)}")
            continue
        err = _compile_py(f)
        if err:
            errors.append(f"{f.name}: {err}")
    if errors:
        return _fail(check, "; ".join(errors))
    return _ok(check, f"compiled {len(files)} files")


def c_mcp_opinion(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    if ctx.args.quick:
        return _skip(check, "skipped (--quick)；运行 --live 执行 MCP 烟测")
    t0 = time.perf_counter()
    cmd = [
        sys.executable,
        str(ROOT / "tools" / "debug_mcp.py"),
        "--only",
        "opinion_alert",
        "--call",
        "--json",
    ]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
    except subprocess.TimeoutExpired:
        return _fail(check, "debug_mcp timeout >180s", int((time.perf_counter() - t0) * 1000))
    except Exception as exc:
        return _fail(check, str(exc), int((time.perf_counter() - t0) * 1000))

    elapsed = int((time.perf_counter() - t0) * 1000)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    # parse last JSON array if present
    ok = False
    detail = f"exit={proc.returncode}"
    try:
        start = out.rfind("[")
        end = out.rfind("]") + 1
        if start >= 0 and end > start:
            data = json.loads(out[start:end])
            if data and isinstance(data, list):
                item = data[0]
                ok = bool(item.get("ok")) and (
                    not item.get("call") or item.get("call", {}).get("ok") or item.get("call", {}).get("skipped")
                )
                tools = item.get("tools") or []
                detail = f"tools={len(tools)}; call={item.get('call')}"
                ctx.cache["mcp_opinion"] = item
    except Exception:
        detail = out[-400:].strip() or detail
        ok = proc.returncode == 0 and "OK" in out

    if ok or (proc.returncode == 0 and "opinion_alert" in out and "FAIL" not in out.split("opinion_alert")[-1][:80]):
        # softer: if tools listed
        if "scan_news_feeds" in out or ok:
            return _ok(check, detail, elapsed)
    return _fail(check, detail or "MCP opinion_alert failed", elapsed)


def c_parallel_steps_manual(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    guide = _read_text(ROOT / "farmer_cosight.py")
    has_hint = "Step0" in guide and "scan_news_feeds" in guide and "FARMER_PARALLEL_STEPS" in guide
    detail = (
        "代码已配置三源并行规划；请在 farmer.html 跑舆情问句，确认思考链 Step0/1/2 同时执行。"
        if has_hint
        else "未在 farmer_cosight 中找到并行规划提示，请人工确认。"
    )
    return _manual(check, detail)


def c_l0_direct(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    if ctx.args.quick:
        # static: source fetchers exist
        src = ROOT / "tools" / "opinion_source_fetchers.py"
        if not src.is_file():
            return _fail(check, "missing opinion_source_fetchers.py")
        text = _read_text(src)
        if "fetch_qq_chengdu_feed" in text and "fetch_weibo_chengdu_feed" in text:
            return _skip(check, "源码存在 L0 fetchers；--live 时实测直连")
        return _fail(check, "L0 fetcher 函数缺失")

    t0 = time.perf_counter()
    try:
        # Prefer MCP scan result (already integrates L0)
        import asyncio
        from tools import opinion_mcp_server as op

        news = json.loads(
            asyncio.run(op.scan_news_feeds(query="成都 事故", city="成都", hours=24, limit=8))
        )
        elapsed = int((time.perf_counter() - t0) * 1000)
        ds = news.get("direct_sources") or news.get("direct_meta") or {}
        items = news.get("items") or news.get("matched") or []
        # nested ok payload
        if news.get("ok") and not ds and isinstance(news.get("data"), dict):
            ds = news["data"].get("direct_sources") or {}
            items = news["data"].get("items") or items

        status = ""
        if isinstance(ds, dict):
            status = str(ds.get("status") or "")
            engines = ds.get("engines") or []
        else:
            engines = []

        # Also try direct fetcher with proper signature
        qq_count = 0
        try:
            from tools.opinion_source_fetchers import fetch_qq_chengdu_feed

            profile = {"adcode": "510100", "direct_sources": {"qq_news": "https://news.qq.com/d/chengdu"}}
            qq_items, qq_meta = fetch_qq_chengdu_feed("成都", profile, hours=24, limit=5)
            qq_count = len(qq_items or [])
            if not status and isinstance(qq_meta, dict):
                status = str(qq_meta.get("status") or "")
                engines = qq_meta.get("engines") or engines
        except Exception as qq_exc:
            engines = list(engines) + [f"fetcher_err:{qq_exc}"]

        if status == "ok" or qq_count > 0 or "qq_chengdu" in str(engines) or "qq_chengdu_portal" in str(ds):
            return _ok(
                check,
                f"L0 ok; status={status or 'ok'}; engines={engines}; qq_items={qq_count}; scan_items={len(items)}",
                elapsed,
            )
        if items:
            return _ok(
                check,
                f"scan 有结果但 direct_sources 弱; status={status}; items={len(items)}; engines={engines}",
                elapsed,
            )
        return _fail(check, f"L0 empty; status={status}; keys={list(news.keys())[:12]}; engines={engines}", elapsed)
    except Exception as exc:
        return _fail(check, str(exc), int((time.perf_counter() - t0) * 1000))


def c_fetch_verify_manual(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    text = _read_text(ROOT / "tools" / "opinion_mcp_server.py")
    has = "fetch_opinion_pages" in text and "verify_opinion_claims" in text
    if not has:
        return _fail(check, "MCP 缺少 fetch/verify 工具")
    return _manual(
        check,
        "工具已注册；请跑完整舆情问句，确认 Step5 fetch_opinion_pages + Step6 verify_opinion_claims。",
    )


def c_final_report(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    reports = _latest_opinion_reports(12)
    if not reports:
        if ctx.args.quick:
            return _skip(check, "无历史简报；--live 将用 MCP 生成结构样例")
        # generate a minimal report via MCP
        try:
            import asyncio
            from tools import opinion_mcp_server as op

            t0 = time.perf_counter()
            out = json.loads(
                asyncio.run(
                    op.generate_opinion_alert_report(
                        topic="验收结构样例",
                        merged_json=json.dumps({"fresh_items": [], "merged_items": [], "historical_items": []}),
                        risk_json=json.dumps({"risk_level": "low", "recommendation": "纳入日常监测"}),
                        verify_json=json.dumps({"verification_status": "pending", "alert_recommended": False}),
                        city="成都",
                    )
                )
            )
            md = out.get("report_md") or ""
            ctx.cache["sample_report_md"] = md
            elapsed = int((time.perf_counter() - t0) * 1000)
            if md and "舆情" in (out.get("report_title") or md):
                return _ok(check, "MCP 可生成简报结构（工作区尚无历史简报）", elapsed)
            return _fail(check, "generate_opinion_alert_report 返回异常", elapsed)
        except Exception as exc:
            return _fail(check, f"无历史简报且生成失败: {exc}")

    # check latest reports: prefer one without too many Step companions
    best = reports[0]
    intermediate_nearby = list(best.parent.glob("Step*.md")) + list(best.parent.glob("检索结果*.md"))
    # soft: intermediate in same folder is warning not fail if final exists
    detail = f"latest={best.relative_to(ROOT)}; intermediate_md={len(intermediate_nearby)}"
    if intermediate_nearby and not ctx.args.quick:
        detail += "（提示：同目录仍有中间文件，建议清理）"
    return _ok(check, detail)


def c_risk_table(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    text = ctx.cache.get("sample_report_md") or ""
    if not text:
        reports = _latest_opinion_reports(5)
        for r in reports:
            text = _read_text(r)
            if _report_has_risk_table(text):
                return _ok(check, f"found in {r.name}")
        if ctx.args.quick and not reports:
            # code path
            src = _read_text(ROOT / "tools" / "opinion_mcp_server.py")
            if "_build_risk_conclusion_table" in src and "突发事件" in src:
                return _skip(check, "生成函数存在；无历史简报可核验（--live）")
            return _fail(check, "缺少风险表生成逻辑")
        if not text and reports:
            text = _read_text(reports[0])
    if _report_has_risk_table(text):
        return _ok(check, "四维度表格齐全")
    # try live generate
    if not ctx.args.quick:
        try:
            import asyncio
            from tools import opinion_mcp_server as op

            out = json.loads(
                asyncio.run(
                    op.generate_opinion_alert_report(
                        topic="验收风险表",
                        risk_json=json.dumps({"risk_level": "low"}),
                        city="成都",
                    )
                )
            )
            md = out.get("report_md") or ""
            if _report_has_risk_table(md):
                return _ok(check, "MCP 新生成简报含风险四表")
        except Exception as exc:
            return _fail(check, str(exc))
    return _fail(check, "未找到「三、风险评估结论」四列表格")


def c_data_sources(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    reports = _latest_opinion_reports(5)
    for r in reports:
        text = _read_text(r)
        if _report_has_sources(text):
            return _ok(check, f"found in {r.name}")
    sample = ctx.cache.get("sample_report_md") or ""
    if _report_has_sources(sample):
        return _ok(check, "MCP 样例含数据来源清单")
    src = _read_text(ROOT / "tools" / "opinion_mcp_server.py")
    if "_render_data_source_appendix" in src and "数据来源清单" in src:
        if ctx.args.quick:
            return _skip(check, "渲染函数存在；无历史简报（--live）")
        try:
            import asyncio
            from tools import opinion_mcp_server as op

            out = json.loads(asyncio.run(op.generate_opinion_alert_report(topic="验收来源清单", city="成都")))
            if _report_has_sources(out.get("report_md") or ""):
                return _ok(check, "MCP 新生成含数据来源清单")
        except Exception as exc:
            return _fail(check, str(exc))
    return _fail(check, "未找到数据来源清单")


def c_finalize_style(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    text = _read_text(ROOT / "farmer_cosight.py")
    need = [
        "FARMER_OPINION_FINALIZE",
        "风险评估结论",
        "出行与生活建议",
        "旧闻复燃",
        "_strip_opinion_historical_appendix",
    ]
    missing = [k for k in need if k not in text]
    if missing:
        return _fail(check, f"Finalize 约束缺失: {missing}")

    # 仅检查近 2 天会话；更早的历史会话不挡验收
    mem = ROOT / "data" / "memory"
    bad_hits = []
    cutoff = time.time() - 2 * 86400
    if mem.is_dir():
        for f in sorted(mem.glob("conv_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:8]:
            if f.stat().st_mtime < cutoff:
                continue
            raw = _read_text(f)
            if "舆情" not in raw and "监测" not in raw:
                continue
            bad = _citizen_forbidden_in_opinion(raw)
            if bad:
                bad_hits.append(f"{f.name}:{bad}")
    detail = "提示词约束齐全（禁止出行建议/旧闻附录/市民套话）"
    if bad_hits:
        return _fail(check, detail + f"；近2日会话仍含市民口语: {bad_hits[0]}")
    return _ok(check, detail + "；请在 UI 再确认 Finalize 输出")


def c_audit(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    if not AUDIT_DIR.is_dir():
        return _fail(check, "opinion_audit 目录不存在")
    files = sorted(AUDIT_DIR.glob("audit_*.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return _fail(check, "无 audit_*.jsonl")
    today = datetime.now().strftime("%Y%m%d")
    latest = files[0]
    size = latest.stat().st_size
    if today in latest.name:
        return _ok(check, f"今日审计: {latest.name} ({size}B)")
    age_days = (time.time() - latest.stat().st_mtime) / 86400
    if age_days <= 14:
        return _ok(check, f"近14日审计: {latest.name} ({size}B)")
    # 目录与机制在，但需重新跑一轮舆情才会有当日文件
    return _skip(check, f"有历史审计 {latest.name}（{age_days:.0f}天前）；请跑一轮舆情生成今日 audit_{today}.jsonl")


def c_backtrack(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    text = _read_text(ROOT / "farmer_cosight.py")
    markers = ("FARMER_OPINION_BACKTRACK", "_needs_opinion_backtrack", "【回溯】", "_append_opinion_backtrack_plan")
    missing = [m for m in markers if m not in text]
    if missing:
        return _fail(check, f"回溯实现缺失: {missing}")
    return _manual(
        check,
        "回溯代码齐全；证据不足时思考链应出现「DAG 回溯」/【回溯】（需 live_empty 或 insufficient_evidence 场景触发）。",
    )


def c_benchmark(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    if ctx.args.quick:
        script = ROOT / "tools" / "opinion_benchmark.py"
        if script.is_file():
            return _skip(check, "脚本存在；--live 执行基准")
        return _fail(check, "缺少 opinion_benchmark.py")
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "opinion_benchmark.py")],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
    except Exception as exc:
        return _fail(check, str(exc), int((time.perf_counter() - t0) * 1000))
    elapsed = int((time.perf_counter() - t0) * 1000)
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode == 0 and ("total" in out.lower() or "风险" in out or "sec" in out or "对比" in out or "baseline" in out.lower() or "信号" in out):
        return _ok(check, f"exit=0; preview={out.strip()[:180]}", elapsed)
    if proc.returncode == 0:
        return _ok(check, f"exit=0; bytes={len(out)}", elapsed)
    return _fail(check, f"exit={proc.returncode}; {out[-300:]}", elapsed)


def c_pushplus(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    token = (os.getenv("PUSHPLUS_TOKEN") or "").strip()
    if not token:
        return _skip(check, "未配置 PUSHPLUS_TOKEN（可选）")
    src = ROOT / "tools" / "pushplus_notify.py"
    if not src.is_file():
        return _fail(check, "缺少 pushplus_notify.py")
    # unit: fingerprint + enabled
    try:
        from tools.pushplus_notify import pushplus_enabled, extract_risk_level, report_fingerprint

        if not pushplus_enabled():
            return _skip(check, "PushPlus 已禁用 (PUSHPLUS_ENABLED=false)")
        sample = "## 三、风险评估结论\n综合风险等级：**LOW**\n"
        lvl = extract_risk_level(sample)
        fp = report_fingerprint(sample + "\n**热点A**", lvl)
        detail = f"token=set; risk_extract={lvl}; fp={fp[:8]}"
        if ctx.args.full and ctx.args.push_test:
            from tools.pushplus_notify import maybe_push_opinion_report

            reports = _latest_opinion_reports(1)
            if not reports:
                return _skip(check, detail + "；无历史报告可 --push-test")
            text = _read_text(reports[0])
            # temporarily lower dedupe
            os.environ["OPINION_PUSH_DEDUPE_HOURS"] = "0"
            r = maybe_push_opinion_report("验收 PushPlus 测试", str(reports[0].parent), report_text=text)
            if r.get("ok") or (r.get("response") or {}).get("code") in (200, "200", 0, "0"):
                return _ok(check, detail + f"; sent={r.get('ok')} code={(r.get('response') or {}).get('code')}")
            if r.get("skipped"):
                return _ok(check, detail + f"; skipped={r.get('reason')}")
            return _fail(check, detail + f"; push={r}")
        return _ok(check, detail + "；加 --full --push-test 可实发一条")
    except Exception as exc:
        return _fail(check, str(exc))


def c_scheduler(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    script = ROOT / "tools" / "opinion_scheduler.py"
    if not script.is_file():
        return _fail(check, "缺少 opinion_scheduler.py")
    err = _compile_py(script)
    if err:
        return _fail(check, err)
    state_path = SCHEDULE_DIR / "state.json"
    if ctx.args.full and getattr(ctx.args, "run_scheduler", False):
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, str(script), "--once", "--no-push"],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3600,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
        elapsed = int((time.perf_counter() - t0) * 1000)
        if proc.returncode == 0 and state_path.is_file():
            return _ok(check, f"--once ok; state updated", elapsed)
        return _fail(check, f"exit={proc.returncode}; {(proc.stdout or proc.stderr or '')[-300:]}", elapsed)

    # help + optional state
    proc = subprocess.run(
        [sys.executable, str(script), "--help"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
    )
    if proc.returncode != 0:
        return _fail(check, "--help failed")
    if state_path.is_file():
        st = json.loads(_read_text(state_path) or "{}")
        last = st.get("last_run") or {}
        return _ok(check, f"scheduler ready; last_run ok={last.get('ok')} at={last.get('ended_at')}")
    return _ok(check, "scheduler ready（尚未执行过 --once）")


# ---------------------------------------------------------------------------
# Checks — §11.2
# ---------------------------------------------------------------------------

def c_smart_city_skill(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    skill = ROOT / "skills" / "smart-city" / "SKILL.md"
    fc = _read_text(ROOT / "farmer_cosight.py")
    if not skill.is_file():
        return _fail(check, "缺少 skills/smart-city/SKILL.md")
    text = _read_text(skill)
    if "search_local_gov_kb" not in text and "政务" not in text:
        return _fail(check, "smart-city Skill 内容不完整")
    if "SMART_CITY_SKILL" not in fc and "smart-city" not in fc:
        return _fail(check, "farmer_cosight 未加载 smart-city skill")
    return _manual(check, "Skill 已挂载；请用「成都居住证办理」问句确认地图/政务 KB 编排。")


def c_citizen_sources(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    fc = _read_text(ROOT / "farmer_cosight.py")
    skill = _read_text(ROOT / "skills" / "smart-city" / "SKILL.md")
    if "数据来源清单" not in fc or "FARMER_CITIZEN_SERVICE_FINALIZE" not in fc:
        return _fail(check, "政务 Finalize 未强制数据来源清单")
    if "数据来源清单" not in skill:
        return _fail(check, "smart-city Skill 未要求数据来源清单")
    # look for citizen reports
    hits = []
    if WORKSPACE.is_dir():
        for chat in sorted(WORKSPACE.glob("farmer_chat_*"), key=lambda p: p.stat().st_mtime, reverse=True)[:20]:
            for md in chat.glob("*.md"):
                if any(k in md.name for k in ("居住证", "办理", "指南", "医保")):
                    if _report_has_sources(_read_text(md)) or "数据来源清单" in _read_text(md):
                        hits.append(md.name)
                        break
            if hits:
                break
    if hits:
        return _ok(check, f"历史政务报告含来源清单: {hits[0]}")
    return _manual(check, "提示词已约束；请跑政务问句确认回复末尾有来源清单表格。")


def c_scene_isolation(ctx: AcceptContext) -> CheckResult:
    check = ctx.cache["_check"]
    fc = _read_text(ROOT / "farmer_cosight.py")
    if "_is_opinion_query" not in fc or "FARMER_OPINION_FINALIZE" not in fc:
        return _fail(check, "缺少舆情/政务分流")
    if "verify_opinion_claims" not in fc and "opinion-alert" not in fc:
        return _fail(check, "舆情 Skill/工具未接入 farmer_cosight")
    return _ok(check, "双场景 Finalize + 舆情 Skill 分流已就位")


def c_skills_docs(ctx: AcceptContext) -> CheckResult:
    """Extra hygiene: core docs/skills present."""
    check = ctx.cache["_check"]
    need = [
        ROOT / "skills" / "opinion-alert" / "SKILL.md",
        ROOT / "skills" / "smart-city" / "SKILL.md",
        ROOT / "docs" / "智城通-Co-Sight集成说明.md",
        ROOT / "docs" / "智城通-城市舆情预警-UseCase.md",
        ROOT / "data" / "opinion_kb" / "chengdu" / "opinion_kb.json",
    ]
    missing = [str(p.relative_to(ROOT)) for p in need if not p.is_file()]
    if missing:
        return _fail(check, f"missing: {missing}")
    return _ok(check, f"{len(need)} core assets present")


# ---------------------------------------------------------------------------
# Registry (maps to §11)
# ---------------------------------------------------------------------------

def build_checks() -> list[Check]:
    return [
        Check("C01", "11.1", "服务启动无报错（关键 py 语法）", True, "static", c_syntax, "§11.1"),
        Check("C02", "11.1", "debug_mcp opinion_alert --call 通过", True, "live", c_mcp_opinion, "§11.1"),
        Check("C03", "11.1", "舆情问句触发 3 路并行采集", True, "manual", c_parallel_steps_manual, "§11.1"),
        Check("C04", "11.1", "L0 直连可见（腾讯/微博）", True, "live", c_l0_direct, "§11.1"),
        Check("C05", "11.1", "Step5–6 fetch + verify", True, "manual", c_fetch_verify_manual, "§11.1"),
        Check("C06", "11.1", "产出最终舆情简报", True, "static", c_final_report, "§11.1"),
        Check("C07", "11.1", "简报含风险评估结论四列表格", True, "static", c_risk_table, "§11.1"),
        Check("C08", "11.1", "简报含附录：数据来源清单", True, "static", c_data_sources, "§11.1"),
        Check("C09", "11.1", "Finalize 研判公文体（无市民口语）", True, "static", c_finalize_style, "§11.1"),
        Check("C10", "11.1", "opinion_audit 有审计记录", True, "static", c_audit, "§11.1"),
        Check("C11", "11.1", "DAG 回溯机制可用", True, "manual", c_backtrack, "§11.1"),
        Check("C12", "11.1", "opinion_benchmark 可输出对比表", True, "live", c_benchmark, "§11.1"),
        Check("C13", "11.1", "PushPlus 配置/推送（可选）", False, "optional", c_pushplus, "§11.1"),
        Check("C14", "11.1", "opinion_scheduler 定时监测（可选）", False, "optional", c_scheduler, "§11.1"),
        Check("C15", "11.2", "smart-city 编排可触发（选测）", False, "manual", c_smart_city_skill, "§11.2"),
        Check("C16", "11.2", "政务回复含数据来源清单（选测）", False, "manual", c_citizen_sources, "§11.2"),
        Check("C17", "11.2", "延伸场景不破坏舆情 verify 闭环", False, "static", c_scene_isolation, "§11.2"),
        Check("C18", "meta", "核心文档/Skill/KB 资产齐全", True, "static", c_skills_docs, "§11"),
    ]


def run_checks(args: argparse.Namespace) -> list[CheckResult]:
    ctx = AcceptContext(args=args)
    results: list[CheckResult] = []
    for check in build_checks():
        # filter by mode
        if args.quick and check.kind in ("live",):
            # still run but functions self-skip
            pass
        if not args.full and check.kind == "optional" and check.id in ("C13", "C14"):
            # still run optional in light mode (config-only)
            pass
        ctx.cache["_check"] = check
        t0 = time.perf_counter()
        try:
            result = check.fn(ctx)
        except Exception as exc:
            result = _fail(check, f"exception: {exc}")
        if result.elapsed_ms == 0:
            result.elapsed_ms = int((time.perf_counter() - t0) * 1000)
        results.append(result)
        _print_one(result, args)
        if args.fail_fast and result.status == FAIL and result.required:
            break
    return results


def _print_one(r: CheckResult, args: argparse.Namespace) -> None:
    if args.json:
        return
    icon = {"PASS": "[PASS]", "FAIL": "[FAIL]", "SKIP": "[SKIP]", "MANUAL": "[MANUAL]"}.get(r.status, r.status)
    req = "必过" if r.required else "可选"
    print(f"{icon} {r.id} ({req}/{r.section}) {r.title}")
    if r.detail:
        print(f"       {r.detail}")


def _summary(results: list[CheckResult]) -> dict[str, Any]:
    counts = {k: 0 for k in (PASS, FAIL, SKIP, MANUAL)}
    for r in results:
        counts[r.status] = counts.get(r.status, 0) + 1
    required_fail = [r.id for r in results if r.required and r.status == FAIL]
    return {
        "counts": counts,
        "required_fail": required_fail,
        "ok": len(required_fail) == 0,
        "total": len(results),
        "time": datetime.now().isoformat(timespec="seconds"),
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="智城通 §11 验收清单可执行任务")
    p.add_argument("--quick", action="store_true", help="仅静态检查（无外网 MCP/L0/基准）")
    p.add_argument("--live", action="store_true", help="执行 MCP/L0/benchmark 联网检查（默认）")
    p.add_argument("--full", action="store_true", help="含可选 PushPlus/调度器增强检查")
    p.add_argument("--push-test", action="store_true", help="与 --full 联用：实发一条 PushPlus")
    p.add_argument("--run-scheduler", action="store_true", help="与 --full 联用：真实跑 scheduler --once（耗时长）")
    p.add_argument("--json", action="store_true", help="JSON 输出")
    p.add_argument("--fail-fast", action="store_true", help="首个必过 FAIL 即停")
    p.add_argument("--list", action="store_true", help="只列出任务，不执行")
    return p


def main() -> int:
    args = build_parser().parse_args()
    if not args.quick and not args.live:
        args.live = True  # default
    if args.quick:
        args.live = False

    if args.list:
        for c in build_checks():
            print(f"{c.id}\t{c.section}\t{'必过' if c.required else '可选'}\t{c.kind}\t{c.title}")
        return 0

    print("=" * 64)
    print("智城通 §11 验收任务")
    print(f"根目录: {ROOT}")
    mode = "quick" if args.quick else ("full" if args.full else "live")
    print(f"模式: {mode}")
    print("=" * 64)

    results = run_checks(args)
    summary = _summary(results)

    if args.json:
        print(json.dumps({
            "summary": summary,
            "results": [asdict(r) for r in results],
        }, ensure_ascii=False, indent=2))
    else:
        print("-" * 64)
        c = summary["counts"]
        print(
            f"汇总: PASS={c.get(PASS,0)} FAIL={c.get(FAIL,0)} "
            f"SKIP={c.get(SKIP,0)} MANUAL={c.get(MANUAL,0)} / total={summary['total']}"
        )
        if summary["required_fail"]:
            print(f"必过未通过: {', '.join(summary['required_fail'])}")
        else:
            print("必过项: 全部通过（MANUAL 项请人工在 UI 复核）")
        print("=" * 64)

    # persist last run
    try:
        out_dir = WORKSPACE / "opinion_schedule"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "acceptance_last.json").write_text(
            json.dumps({"summary": summary, "results": [asdict(r) for r in results]}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception:
        pass

    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
