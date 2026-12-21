#!/usr/bin/env python
# coding=utf-8
"""
城市舆情预警 — 性能对比基准脚本

对比：
  1. 传统人工监测（来自 opinion_kb baseline_metrics）
  2. 基线：单次 scan + 无融合（模拟）
  3. Co-Sight 完整 DAG：三源采集 → 融合 → 评估 → 验证 → 报告

用法：
    cd Co-Sight-master
    python tools/opinion_benchmark.py
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

KB_PATH = ROOT / "data" / "opinion_kb" / "chengdu" / "opinion_kb.json"


def _load_baseline() -> dict:
    if not KB_PATH.is_file():
        return {}
    return json.loads(KB_PATH.read_text(encoding="utf-8")).get("baseline_metrics") or {}


def _run_opinion_pipeline(query: str = "成都 地铁 水质") -> dict:
    """同步调用 opinion MCP 工具链（不经 LLM，测工具链耗时）。"""
    import asyncio
    from tools import opinion_mcp_server as op

    async def _pipeline():
        t0 = time.perf_counter()
        news = await op.scan_news_feeds(query=query, city="成都", hours=24, limit=5)
        social = await op.scan_social_signals(query=query, city="成都", hours=24, limit=5)
        gov = await op.scan_gov_platform(query=query, city="成都", limit=5)
        t1 = time.perf_counter()
        merged = await op.merge_opinion_signals(news_json=news, social_json=social, gov_json=gov)
        t2 = time.perf_counter()
        risk = await op.assess_opinion_risk(merged_json=merged, city="成都")
        t3 = time.perf_counter()
        verify = await op.verify_opinion_claims(
            risk_json=risk,
            official_sources="成都轨道集团、水务局已发布官方通报摘要",
            web_evidence="联网检索补充证据",
        )
        t4 = time.perf_counter()
        report = await op.generate_opinion_alert_report(
            topic="舆情监测基准测试",
            merged_json=merged,
            risk_json=risk,
            verify_json=verify,
            city="成都",
        )
        t5 = time.perf_counter()
        risk_data = json.loads(risk)
        merged_data = json.loads(merged)
        return {
            "collect_sec": round(t1 - t0, 3),
            "merge_sec": round(t2 - t1, 3),
            "assess_sec": round(t3 - t2, 3),
            "verify_sec": round(t4 - t3, 3),
            "report_sec": round(t5 - t4, 3),
            "total_sec": round(t5 - t0, 3),
            "signal_count": merged_data.get("merged_count", 0),
            "risk_level": risk_data.get("risk_level"),
            "report_chars": json.loads(report).get("char_count", 0),
        }

    return asyncio.run(_pipeline())


def main():
    baseline = _load_baseline()
    print("=" * 60)
    print("智城通 · 城市舆情预警 性能对比基准")
    print("=" * 60)

    print("\n【1】传统人工监测（baseline_metrics）")
    print(f"  日报编制耗时：约 {baseline.get('manual_report_hours', 4)} 小时")
    print(f"  监测在岗：约 {baseline.get('manual_monitoring_hours_per_day', 16)} 小时/天")
    print(f"  误报率（示意）：{baseline.get('manual_false_positive_rate', 0.28):.0%}")

    print("\n【2】基线模型：单次新闻扫描（无融合/无验证）")
    t0 = time.perf_counter()
    import asyncio
    from tools import opinion_mcp_server as op
    asyncio.run(op.scan_news_feeds("成都 舆情", "成都", 24, 5))
    single_sec = time.perf_counter() - t0
    print(f"  耗时：{single_sec:.3f}s")
    print(f"  覆盖：仅新闻单源，无风险规则、无交叉验证")

    print("\n【3】Co-Sight 舆情 DAG 工具链（三源+融合+评估+验证+报告）")
    result = _run_opinion_pipeline()
    for k, v in result.items():
        print(f"  {k}: {v}")

    cosight_min = baseline.get("cosight_avg_minutes", 3.5)
    print("\n【对比摘要】")
    print(f"  工具链纯执行：{result['total_sec']}s（不含 Planner/LLM 推理）")
    print(f"  含 LLM 端到端（日志均值）：约 {cosight_min} min")
    print(f"  误报率（示意）：人工 {baseline.get('manual_false_positive_rate', 0.28):.0%} "
          f"→ Co-Sight {baseline.get('cosight_false_positive_rate', 0.12):.0%}")
    print(f"  多源信号数：{result['signal_count']} | 风险等级：{result['risk_level']}")
    print("\n完整 UseCase：docs/智城通-城市舆情预警-UseCase.md")
    print("=" * 60)


if __name__ == "__main__":
    main()
