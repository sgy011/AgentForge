# -*- coding: utf-8 -*-
"""PushPlus 微信推送（舆情最终简报）。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Optional
from urllib.parse import urljoin

import requests

from app.common.logger_util import logger

PUSHPLUS_SEND_URL = os.getenv("PUSHPLUS_SEND_URL", "https://www.pushplus.plus/send")
PUSHPLUS_TOKEN = os.getenv("PUSHPLUS_TOKEN", "").strip()
PUSHPLUS_TOPIC = os.getenv("PUSHPLUS_TOPIC", "").strip()
FARMER_PUBLIC_BASE_URL = os.getenv("FARMER_PUBLIC_BASE_URL", "").strip().rstrip("/")
_ROOT = Path(__file__).resolve().parent.parent
_DEDUPE_STATE_PATH = _ROOT / "work_space" / "opinion_schedule" / "push_dedupe.json"

_RISK_LEVEL_ORDER = {
    "low": 0,
    "medium": 1,
    "med": 1,
    "mid": 1,
    "high": 2,
    "critical": 3,
    "crit": 3,
}

_RISK_LEVEL_LABEL = {
    "low": "低",
    "medium": "中",
    "med": "中",
    "mid": "中",
    "high": "高",
    "critical": "极高",
    "crit": "极高",
}


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return str(raw).strip().lower() in ("1", "true", "yes", "on")


def pushplus_enabled() -> bool:
    if not PUSHPLUS_TOKEN:
        return False
    if os.getenv("PUSHPLUS_ENABLED") is None:
        return True
    return _env_bool("PUSHPLUS_ENABLED", True)


def normalize_risk_level(raw: str) -> str:
    text = (raw or "").strip().lower()
    if not text:
        return "unknown"
    for key in ("critical", "crit", "high", "medium", "med", "mid", "low"):
        if key in text:
            return "critical" if key in ("critical", "crit") else (
                "high" if key == "high" else (
                    "medium" if key in ("medium", "med", "mid") else "low"
                )
            )
    return text


def risk_level_rank(level: str) -> int:
    return _RISK_LEVEL_ORDER.get(normalize_risk_level(level), -1)


def extract_risk_level(report_text: str) -> str:
    if not report_text:
        return "unknown"
    patterns = (
        r"预警等级[:：\s*]*\*{0,2}([A-Za-z\u4e00-\u9fff]+)\*{0,2}",
        r"综合风险等级[:：\s*]*\*{0,2}([A-Za-z\u4e00-\u9fff]+)\*{0,2}",
        r"综合风险[:：\s*]*\*{0,2}([A-Za-z\u4e00-\u9fff]+)\*{0,2}",
    )
    for pat in patterns:
        match = re.search(pat, report_text, re.IGNORECASE)
        if match:
            return normalize_risk_level(match.group(1))
    return "unknown"


def _should_push_for_level(risk_level: str) -> bool:
    min_level = normalize_risk_level(os.getenv("OPINION_PUSH_MIN_LEVEL", "low"))
    actual = normalize_risk_level(risk_level)
    if actual == "unknown":
        return True
    return risk_level_rank(actual) >= risk_level_rank(min_level)


def _abs_url(path: str) -> str:
    if not path:
        return ""
    if path.startswith("http://") or path.startswith("https://"):
        return path
    if FARMER_PUBLIC_BASE_URL:
        return urljoin(FARMER_PUBLIC_BASE_URL + "/", path.lstrip("/"))
    return path


def _find_opinion_report_md(workspace: str) -> tuple[str, str]:
    if not workspace or not os.path.isdir(workspace):
        return "", ""
    candidates: list[tuple[int, float, str]] = []
    for name in os.listdir(workspace):
        if not name.endswith(".md"):
            continue
        lower = name.lower()
        if any(k in name for k in ("Step", "步骤", "扫描结果", "检索结果", "搜索结果")):
            continue
        if not any(k in name for k in ("舆情", "简报", "监测", "预警")):
            continue
        score = 0
        if "简报" in name:
            score += 3
        if "预警" in name:
            score += 2
        if "监测" in name:
            score += 1
        path = os.path.join(workspace, name)
        candidates.append((score, os.path.getmtime(path), path))
    if not candidates:
        return "", ""
    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    best = candidates[0][2]
    try:
        with open(best, encoding="utf-8") as f:
            return best, f.read()
    except Exception as exc:
        logger.warning("PushPlus: read report failed %s: %s", best, exc)
        return best, ""


def _extract_section(text: str, heading: str) -> str:
    if not text or not heading:
        return ""
    pattern = rf"(##\s*{re.escape(heading)}[\s\S]*?)(?=\n##\s|\Z)"
    match = re.search(pattern, text)
    return match.group(1).strip() if match else ""


def build_opinion_push_content(
    query: str,
    report_text: str,
    risk_level: str,
    saved_files: Optional[list[dict]] = None,
) -> str:
    max_chars = int(os.getenv("PUSHPLUS_MAX_CONTENT_CHARS", "18000"))
    level = normalize_risk_level(risk_level)
    level_label = _RISK_LEVEL_LABEL.get(level, level.upper())

    title_line = ""
    for line in report_text.splitlines():
        if line.startswith("# "):
            title_line = line.lstrip("# ").strip()
            break

    parts = [
        f"## {title_line or '舆情监测与预警简报'}",
        f"**监测主题**：{query[:120]}",
        f"**综合风险等级**：{level_label}（{level.upper()}）",
        "",
    ]

    for section in ("三、风险评估结论", "五、预警与处置建议", "二、近24小时新发热点"):
        block = _extract_section(report_text, section)
        if block:
            parts.append(block)
            parts.append("")

    if len("\n".join(parts)) < 800:
        parts.append(report_text[: max_chars // 2])

    links: list[str] = []
    for item in saved_files or []:
        if not item.get("is_final"):
            continue
        if item.get("word_url"):
            links.append(f"- Word 下载：{_abs_url(item['word_url'])}")
        if item.get("preview_url"):
            links.append(f"- 在线预览：{_abs_url(item['preview_url'])}")
        break
    if links:
        parts.extend(["", "### 报告文件", *links])

    parts.append("")
    parts.append("*由智城通自动生成，仅供值班研判参考。*")

    content = "\n".join(parts).strip()
    if len(content) > max_chars:
        content = content[: max_chars - 20].rstrip() + "\n\n...(内容已截断)"
    return content


def send_pushplus(
    title: str,
    content: str,
    *,
    template: str = "markdown",
    topic: str = "",
) -> dict[str, Any]:
    if not PUSHPLUS_TOKEN:
        return {"ok": False, "error": "PUSHPLUS_TOKEN 未配置"}
    payload = {
        "token": PUSHPLUS_TOKEN,
        "title": (title or "智城通通知")[:100],
        "content": content,
        "template": template or "markdown",
        "channel": os.getenv("PUSHPLUS_CHANNEL", "wechat"),
    }
    if topic or PUSHPLUS_TOPIC:
        payload["topic"] = topic or PUSHPLUS_TOPIC
    timeout = float(os.getenv("PUSHPLUS_TIMEOUT", "15"))
    try:
        resp = requests.post(
            PUSHPLUS_SEND_URL,
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        ok = str(data.get("code")) in ("200", "0") or data.get("success") is True
        if not ok:
            logger.warning("PushPlus rejected: %s", data)
        return {"ok": ok, "response": data}
    except Exception as exc:
        logger.warning("PushPlus send failed: %s", exc)
        return {"ok": False, "error": str(exc)}


def report_fingerprint(report_text: str, risk_level: str) -> str:
    """用于定时监测推送去重：风险等级 + 前几条热点标题。"""
    titles = re.findall(r"\*\*(.+?)\*\*", report_text or "")
    titles = [t.strip() for t in titles if t.strip()][:5]
    blob = f"{normalize_risk_level(risk_level)}|{'|'.join(titles)}"
    return hashlib.md5(blob.encode("utf-8")).hexdigest()


def _load_dedupe_state() -> dict:
    try:
        if _DEDUPE_STATE_PATH.is_file():
            return json.loads(_DEDUPE_STATE_PATH.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _save_dedupe_state(state: dict) -> None:
    try:
        _DEDUPE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _DEDUPE_STATE_PATH.write_text(
            json.dumps(state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as exc:
        logger.warning("PushPlus dedupe state save failed: %s", exc)


def _is_duplicate_push(fingerprint: str, risk_level: str) -> bool:
    hours = float(os.getenv("OPINION_PUSH_DEDUPE_HOURS", "6"))
    if hours <= 0:
        return False
    state = _load_dedupe_state()
    last_fp = state.get("fingerprint") or ""
    last_ts = float(state.get("pushed_at") or 0)
    last_level = normalize_risk_level(state.get("risk_level") or "")
    cur_level = normalize_risk_level(risk_level)
    # 风险升高时始终推送
    if risk_level_rank(cur_level) > risk_level_rank(last_level):
        return False
    if last_fp != fingerprint:
        return False
    return (time.time() - last_ts) < hours * 3600


def maybe_push_opinion_report(
    query: str,
    workspace: str,
    saved_files: Optional[list[dict]] = None,
    report_text: str = "",
) -> dict[str, Any]:
    """舆情任务完成后，按综合风险等级将最终简报推送到微信。"""
    if not pushplus_enabled():
        return {"ok": False, "skipped": True, "reason": "pushplus_disabled"}

    text = report_text
    report_path = ""
    if not text:
        report_path, text = _find_opinion_report_md(workspace)
    if not text:
        return {"ok": False, "skipped": True, "reason": "no_report"}

    risk_level = extract_risk_level(text)
    if not _should_push_for_level(risk_level):
        return {
            "ok": False,
            "skipped": True,
            "reason": "below_min_level",
            "risk_level": risk_level,
        }

    if _env_bool("OPINION_PUSH_ONLY_ALERT", False):
        lower = text.lower()
        alert_hint = "建议发布预警：**是" in text or '"alert_recommended": true' in lower
        if not alert_hint and risk_level_rank(risk_level) < risk_level_rank("medium"):
            return {"ok": False, "skipped": True, "reason": "no_alert", "risk_level": risk_level}

    fp = report_fingerprint(text, risk_level)
    if _is_duplicate_push(fp, risk_level):
        logger.info("PushPlus skipped (dedupe), risk=%s fp=%s", risk_level, fp[:8])
        return {
            "ok": False,
            "skipped": True,
            "reason": "dedupe",
            "risk_level": risk_level,
            "fingerprint": fp,
        }

    level_label = _RISK_LEVEL_LABEL.get(normalize_risk_level(risk_level), risk_level.upper())
    title = os.getenv(
        "PUSHPLUS_OPINION_TITLE",
        f"【智城通·舆情】综合风险{level_label}",
    )
    content = build_opinion_push_content(query, text, risk_level, saved_files)
    result = send_pushplus(title, content)
    result.update({
        "risk_level": risk_level,
        "report_path": report_path,
        "fingerprint": fp,
    })
    if result.get("ok"):
        _save_dedupe_state({
            "fingerprint": fp,
            "risk_level": risk_level,
            "pushed_at": time.time(),
            "title": title,
        })
        logger.info("PushPlus opinion report sent, risk=%s path=%s", risk_level, report_path)
    return result
