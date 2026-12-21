# -*- coding: utf-8 -*-
from __future__ import annotations

import time
from pathlib import Path


def test_usage_record_and_aggregate(tmp_path, monkeypatch):
    db = tmp_path / "usage.db"
    monkeypatch.setenv("AGENT_USAGE_DB", str(db))
    from services import usage_meter

    usage_meter.init_usage_db()
    usage_meter.record(
        user_id=1,
        model="deepseek-flash",
        prompt_tokens=10,
        completion_tokens=20,
        source="test",
    )
    usage_meter.record(
        user_id=1,
        model="deepseek-flash",
        prompt_tokens=5,
        completion_tokens=5,
        source="test",
    )
    usage_meter.record(
        user_id=2,
        model="deepseek-flash",
        prompt_tokens=100,
        completion_tokens=0,
        total_tokens=100,
        source="test",
    )
    day = usage_meter._day_str()
    daily = usage_meter.daily_totals(day_from=day, day_to=day)
    assert daily
    assert daily[0]["total_tokens"] == 140
    assert daily[0]["calls"] == 3
    by_u = usage_meter.by_user(day=day)
    assert by_u[0]["user_id"] == 2
    assert by_u[0]["total_tokens"] == 100
    s = usage_meter.sum_tokens(day=day)
    assert s["total_tokens"] == 140


def test_record_from_usage_obj(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_USAGE_DB", str(tmp_path / "u2.db"))
    from services import usage_meter

    class U:
        prompt_tokens = 3
        completion_tokens = 7
        total_tokens = 10

    usage_meter.record_from_usage_obj(U(), model="m", source="t", user_id=9)
    rows = usage_meter.by_user(day=usage_meter._day_str())
    assert rows and rows[0]["user_id"] == 9
    assert rows[0]["total_tokens"] == 10


def test_turn_usage_across_threads(tmp_path, monkeypatch):
    """Cosight 多线程：主线程 begin，子线程 record，end 应汇总一次。"""
    import threading

    monkeypatch.setenv("AGENT_USAGE_DB", str(tmp_path / "u3.db"))
    from services import usage_meter

    usage_meter.begin_turn_usage(user_id=42)
    barrier = threading.Barrier(2)
    errs = []

    def worker(pt, ct):
        try:
            assert usage_meter.attach_turn_for_user(42)
            barrier.wait(timeout=5)
            usage_meter.record(
                user_id=42, model="m", prompt_tokens=pt, completion_tokens=ct, source="t"
            )
        except Exception as e:
            errs.append(e)

    threads = [
        threading.Thread(target=worker, args=(100, 20)),
        threading.Thread(target=worker, args=(50, 10)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)
    assert not errs
    snap = usage_meter.end_turn_usage()
    assert snap is not None
    assert snap["total_tokens"] == 180
    assert snap["calls"] == 2
