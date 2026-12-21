"""Co-Sight 交付验收（方案 B：分层验收 + 定向返工）。

分三层，成本从零到高依次放开：

* **L0 确定性校验** —— 零 LLM 成本、毫秒级。只看事实：
  交付文件是否真的存在 / 非空 / 格式对不对 / 条数够不够、
  正文是不是空的或残留编排痕迹、工具调用是否报错、路径有没有越出工作目录。
* **L0R 确定性自愈** —— 能不靠模型补的就直接补（例如已有 HTML 缺 Word）。
* **L1 语义验收** —— 开关控制（``COSIGHT_L1_VERIFY``，默认关）：
  让模型按 rubric 判定「是否真的答了用户问的那件事」。

不通过时产出一份**验收报告**（缺什么、卡在哪），交给上层回灌执行层做**定向返工**（限次），
用完次数仍有阻塞问题则降级：照常出正文 + 如实告诉用户缺什么。

约束：本模块**不得** import ``services.cosight_bridge``（会循环导入），
所有与业务相关的判断参数（是否要文件、期望格式、是否新闻简报等）由调用方传入。
"""

from __future__ import annotations

import logging
import os
import re
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

BLOCKING = "blocking"
WARN = "warn"

# ---------------------------------------------------------------- 常量 / 开关

#: 执行层「跑完了但没说出话」时上层填的占位句，视为空回复
EMPTY_PLACEHOLDERS = (
    "（Co-Sight 已执行完毕，但未返回文本摘要。）",
)

#: 正文里残留的编排痕迹 —— 这些不应出现在面向用户的最终答案里
ORCH_MARKERS = (
    "step_status is",
    "step_notes is",
    "plan status:",
    "mark_step",
    "## 文件处理过程",
    "## 执行计划",
    "【下一步】",
    "progress:",
)

#: 明确表示「没做成」的文案
FAIL_MARKERS = (
    "已跳过",
    "被拦截",
    "无法完成",
    "未能生成",
    "生成失败",
    "execution error",
    "traceback (most recent call",
)

#: 各类交付文件的合理最小体积（字节）。低于此基本可判定为空壳/写坏了。
MIN_BYTES: Dict[str, int] = {
    ".docx": 3000,
    ".doc": 3000,
    ".pptx": 5000,
    ".xlsx": 3000,
    ".pdf": 2048,
    ".html": 1024,
    ".htm": 1024,
    ".md": 200,
    ".csv": 64,
    ".txt": 64,
}

#: 可交给用户下载的「成品」扩展名（含音视频转换产物）
DELIVERABLE_EXTS = (
    ".docx", ".doc", ".pdf", ".pptx", ".xlsx", ".html", ".htm",
    ".csv", ".zip", ".md", ".txt",
    ".mp3", ".m4a", ".aac", ".wav", ".flac", ".ogg", ".wma",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
)


def _env_flag(name: str, default: str = "0") -> bool:
    return (os.environ.get(name) or default).strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int((os.environ.get(name) or "").strip() or default)
    except Exception:
        return default


def l1_enabled() -> bool:
    """语义验收开关，默认关（有成本、有耗时）。"""
    return _env_flag("COSIGHT_L1_VERIFY", "0")


def rework_enabled() -> bool:
    """定向返工开关，默认开（只在验收不通过时才触发，不会拖慢正常任务）。"""
    return _env_flag("COSIGHT_VERIFY_REWORK", "1")


def rework_max() -> int:
    """定向返工最多几次。默认 1：一次补漏足够，再多就是烧钱。"""
    return max(0, min(3, _env_int("COSIGHT_VERIFY_REWORK_MAX", 1)))


# ---------------------------------------------------------------- 小工具

def _human_size(n: int) -> str:
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.1f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} B"


def _safe_size(p: Path) -> int:
    try:
        return int(p.stat().st_size)
    except Exception:
        return -1


def _row_count(p: Path) -> Optional[int]:
    """csv/tsv/xlsx 的有效数据行数，读不出来返回 None。"""
    ext = p.suffix.lower()
    try:
        if ext in (".csv", ".tsv", ".txt"):
            with p.open("r", encoding="utf-8", errors="ignore") as f:
                return sum(1 for line in f if line.strip())
        if ext == ".xlsx":
            from openpyxl import load_workbook  # type: ignore

            wb = load_workbook(str(p), read_only=True)
            ws = wb[wb.sheetnames[0]]
            n = sum(1 for row in ws.iter_rows(values_only=True) if any(c not in (None, "") for c in row))
            wb.close()
            return n
    except Exception:
        return None
    return None


def _issue(code: str, message: str, severity: str = BLOCKING) -> Dict[str, str]:
    return {"code": code, "message": message, "severity": severity}


# ---------------------------------------------------------------- L0 主校验

def verify_delivery(
    *,
    question: str,
    reply: str,
    workspace: Path,
    new_files: Sequence[Path],
    tool_trace: Sequence[Dict[str, Any]],
    want_files: bool,
    exts: Sequence[str] = (),
    project_id: Optional[str] = None,
    news: bool = False,
    semantic_judge: Optional[Callable[[str, str, List[str]], Tuple[bool, str]]] = None,
) -> Dict[str, Any]:
    """对一次 Co-Sight 执行结果做交付验收。

    :param new_files: 本轮新产出（或新修改）的文件，由调用方按 mtime 扫出来
    :param tool_trace: 本轮工具调用流水，元素里可有 ``ok`` / ``error`` 字段
    :param want_files: 用户是否明确要求导出文件
    :param exts: 期望的交付扩展名元组，如 ``(".docx", ".html")``
    :param semantic_judge: L1 语义验收回调 ``(question, reply, file_names) -> (ok, reason)``
    :return: 见下方结构
    """
    issues: List[Dict[str, str]] = []
    facts: Dict[str, Any] = {}

    text = (reply or "").strip()
    files: List[Path] = [p for p in (new_files or []) if isinstance(p, Path)]
    names: List[str] = [p.name for p in files]

    facts["reply_chars"] = len(text)
    facts["files"] = names[:20]
    facts["file_count"] = len(files)

    # --- A. 正文是否真的有东西 -------------------------------------------
    is_placeholder = any(text == ph for ph in EMPTY_PLACEHOLDERS)
    if not text or is_placeholder:
        issues.append(_issue("empty_reply", "执行层未产出任何面向用户的正文。"))
    elif len(text) < 40 and not files:
        issues.append(
            _issue("reply_too_short", f"正文仅 {len(text)} 字，且没有产出任何文件。")
        )

    # --- B. 正文里是否残留编排痕迹 ---------------------------------------
    low = text.lower()
    hit_orch = [m for m in ORCH_MARKERS if m.lower() in low]
    if hit_orch:
        # 「Progress:」等短标记允许出现在长正文脚注里，只在短正文时算阻塞
        sev = BLOCKING if len(text) < 1500 else WARN
        issues.append(
            _issue(
                "orchestration_leak",
                "正文残留执行编排痕迹：" + "、".join(hit_orch[:3]),
                sev,
            )
        )

    # --- C/D/E. 交付文件 ---------------------------------------------------
    expect = tuple(e.lower() for e in (exts or ()) if e)
    facts["expect_exts"] = list(expect)

    deliverables = [p for p in files if p.suffix.lower() in DELIVERABLE_EXTS]
    # 过程稿（.md 原始报告）不算成品，但缺成品时它是自愈的原料。
    # 例外：用户明确只要 .txt（代码执行探测等）时，.txt 本身就是成品。
    expect_set = {e.lower() for e in (exts or ()) if e}
    allow_txt_final = ".txt" in expect_set or (
        expect_set and expect_set <= {".txt", ".csv", ".json", ".py"}
    )
    finals = [
        p
        for p in deliverables
        if p.suffix.lower() not in (".md", ".txt")
        or (allow_txt_final and p.suffix.lower() == ".txt")
        or (".csv" in expect_set and p.suffix.lower() == ".csv")
        or (".json" in expect_set and p.suffix.lower() == ".json")
        or (".py" in expect_set and p.suffix.lower() == ".py")
    ]

    if expect:
        have = {p.suffix.lower() for p in finals}
        _fmt_need = (
            ".docx", ".html", ".htm", ".pdf", ".xlsx", ".pptx", ".zip",
            ".png", ".jpg", ".jpeg", ".txt", ".csv", ".json", ".py",
        )
        missing = [
            e for e in expect
            if e.lower() in _fmt_need and e.lower() not in have
        ]
        if not finals:
            issues.append(
                _issue(
                    "no_export_file",
                    f"用户要求导出 {'/'.join(expect)}，但本轮没有产出任何成品文件。",
                )
            )
        elif missing:
            issues.append(
                _issue(
                    "format_mismatch",
                    f"缺少要求的格式：{'、'.join(missing)}；实际只有 {'、'.join(sorted(have)) or '（无）'}。",
                )
            )
    elif want_files and not finals:
        issues.append(
            _issue("no_export_file", "用户要求导出文件，但本轮没有产出任何成品文件。")
        )
    elif project_id and not deliverables:
        issues.append(
            _issue(
                "no_project_file",
                "创作空间任务要求写入项目文件，但本轮没有新增/修改任何文件。",
                WARN,
            )
        )

    # 空壳文件
    for p in finals:
        ext = p.suffix.lower()
        size = _safe_size(p)
        min_b = MIN_BYTES.get(ext)
        if min_b is not None and 0 <= size < min_b:
            issues.append(
                _issue(
                    "file_too_small",
                    f"{p.name} 仅 {_human_size(max(size, 0))}，{ext} 成品不该这么小（疑似空壳）。",
                )
            )
            continue
        if ext in (".csv", ".xlsx", ".tsv"):
            rows = _row_count(p)
            if rows is not None and rows <= 1:
                issues.append(
                    _issue("too_few_rows", f"{p.name} 只有 {rows} 行有效数据。")
                )

    # --- F. 工具调用是否报错 ----------------------------------------------
    failed = [
        t for t in (tool_trace or [])
        if isinstance(t, dict) and t.get("ok") is False
    ]
    if failed:
        names_failed = sorted({str(t.get("tool") or "?") for t in failed})
        # 只提示不阻塞：工具报错很常见（重试/换路径），
        # 真没做成一定会在「交付文件缺失 / 正文为空」上暴露，不必在这里误杀
        issues.append(
            _issue(
                "tool_failed",
                f"{len(failed)} 次工具调用返回失败：" + "、".join(names_failed[:4]),
                WARN,
            )
        )
    facts["tool_calls"] = len(tool_trace or [])
    facts["tool_failed"] = len(failed)

    # --- G. 正文里的路径有没有越出工作目录 --------------------------------
    ws_str = str(workspace).replace("\\", "/").rstrip("/")
    outside: List[str] = []
    for m in re.findall(r"`([^`\n]{4,200})`", text):
        cand = m.strip()
        if not re.search(r"\.(docx?|html?|pdf|xlsx|csv|pptx|zip|md|txt)$", cand, flags=re.I):
            continue
        c = cand.replace("\\", "/")
        if c.startswith("/") and not c.startswith(ws_str) and "/downloads/" not in c:
            outside.append(cand)
        elif re.match(r"^[A-Za-z]:/", c) and ws_str.lower() not in c.lower():
            outside.append(cand)
    if outside:
        issues.append(
            _issue(
                "path_outside",
                "正文引用的文件路径不在当前工作目录内：" + "、".join(outside[:3]),
                WARN,
            )
        )

    # --- H. 正文本身就在说「没做成」 --------------------------------------
    hit_fail = [m for m in FAIL_MARKERS if m.lower() in low]
    if hit_fail and len(text) < 600 and not finals:
        issues.append(
            _issue(
                "failure_text",
                "正文自述未完成任务：" + "、".join(hit_fail[:3]),
            )
        )

    blocking = [i for i in issues if i["severity"] == BLOCKING]
    ok_l0 = not blocking

    # --- L1 语义验收（可选，默认关） --------------------------------------
    level = "L0"
    l1_note = ""
    if ok_l0 and semantic_judge is not None:
        level = "L1"
        try:
            passed, reason = semantic_judge(question or "", text, names)
            l1_note = (reason or "").strip()
            if not passed:
                issues.append(
                    _issue(
                        "semantic_miss",
                        l1_note or "语义验收判定：未真正满足用户需求。",
                    )
                )
        except Exception as e:  # 验收器自己炸了不能影响正常交付
            logger.warning("L1 semantic verify failed: %s", e)
            l1_note = f"语义验收异常已忽略：{e}"

    blocking = [i for i in issues if i["severity"] == BLOCKING]
    ok = not blocking

    summary = _summary(ok, level, text, finals, issues)
    return {
        "ok": ok,
        "level": level,
        "issues": issues,
        "blocking": blocking,
        "facts": facts,
        "summary": summary,
        "report": _report(question, issues, facts),
        "l1_note": l1_note,
    }


def _summary(
    ok: bool,
    level: str,
    text: str,
    finals: Sequence[Path],
    issues: Sequence[Dict[str, str]],
) -> str:
    parts: List[str] = []
    if text:
        parts.append(f"正文 {len(text)} 字")
    if finals:
        parts.append("成品 " + "、".join(p.name for p in finals[:3]))
    head = "验收通过" if ok else "验收未通过"
    tail = "" if ok else "：" + "；".join(i["message"] for i in issues[:2])
    body = " · ".join(parts) or "无正文无文件"
    return f"{head}（{level}）：{body}{tail}"


def _report(question: str, issues: Sequence[Dict[str, str]], facts: Dict[str, Any]) -> str:
    lines = [f"用户需求：{(question or '')[:600]}"]
    lines.append(
        f"事实：正文 {facts.get('reply_chars', 0)} 字，"
        f"新增/修改文件 {facts.get('file_count', 0)} 个"
        + (f"（{', '.join(facts.get('files', [])[:8])}）" if facts.get("files") else "")
    )
    if not issues:
        lines.append("结论：无问题。")
        return "\n".join(lines)
    lines.append("必须修掉的问题：")
    for i in issues:
        flag = "【阻塞】" if i["severity"] == BLOCKING else "【提示】"
        lines.append(f"- {flag}{i['code']}：{i['message']}")
    return "\n".join(lines)


# ---------------------------------------------------------------- L0R 自愈

def repair_delivery(
    *,
    workspace: Path,
    new_files: Sequence[Path],
    exts: Sequence[str] = (),
    question: str = "",
) -> List[str]:
    """确定性自愈：不调用模型，把能补的缺口直接补上。返回人可读的修复记录。

    注意：不得 import ``services.cosight_bridge``（循环依赖）。代码执行 .txt
    的落盘补写由 bridge 侧在验收循环里单独调用。
    """
    done: List[str] = []
    expect = {e.lower() for e in (exts or ())}
    if ".docx" not in expect:
        return done

    files: List[Path] = [p for p in (new_files or []) if isinstance(p, Path)]
    if any(p.suffix.lower() == ".docx" for p in files):
        return done

    md = next((p for p in files if p.suffix.lower() == ".md"), None)
    if md is None:
        # 工作目录里最新的 md 也算原料（Co-Sight 一般先写 md 再转换）
        try:
            cands = sorted(
                (p for p in Path(workspace).rglob("*.md") if p.is_file()),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            md = next((p for p in cands if _safe_size(p) >= MIN_BYTES[".md"]), None)
        except Exception:
            md = None
    if md is None:
        return done

    out = md.with_suffix(".docx")
    if out.exists() and _safe_size(out) >= MIN_BYTES[".docx"]:
        return done
    try:
        from tools.md_docx import markdown_to_docx_bytes

        raw = md.read_text(encoding="utf-8", errors="ignore")
        data = markdown_to_docx_bytes(raw, title=md.stem)
        if not data:
            return done
        out.write_bytes(data)
        done.append(f"已由 {md.name} 补生成 {out.name}（{_human_size(len(data))}）")
    except Exception as e:
        logger.warning("auto repair docx failed: %s", e)
    return done


# ---------------------------------------------------------------- 定向返工

def build_rework_question(
    question: str,
    report: str,
    existing: Sequence[str],
) -> str:
    """把验收报告回灌给执行层，只补缺口、禁止重做已完成部分。"""
    files = "\n".join(f"- {f}" for f in list(existing)[:20]) or "- （无）"
    return (
        "【验收未通过 · 定向返工】上一轮执行已被交付验收拦截。"
        "本轮只补下面列出的缺口，禁止重做已经做对的部分。\n\n"
        f"用户原始需求：\n{question}\n\n"
        f"验收报告（这些是必须修掉的问题）：\n{report}\n\n"
        f"当前工作目录已存在的文件（可直接复用，不要重复生成）：\n{files}\n\n"
        "执行要求：\n"
        "1. 只针对「必须修掉的问题」执行最少步骤，不要重新规划整个任务；\n"
        "2. 已存在且正确的文件不要重写；\n"
        "3. 完成后必须输出面向用户的最终正文，并按原始需求给出可下载文件路径；\n"
        "4. 禁止复述执行计划、步骤列表、Notes、Progress 与工具调用过程。"
    )


def degrade_note(result: Dict[str, Any]) -> str:
    """返工用尽后的降级附注。

    默认**不写入用户可见正文**（验收/返工是内部纠错，不应惊吓用户）。
    仅当设置 ``COSIGHT_VERIFY_SHOW_USER=1`` 时才拼进回复。
    """
    if not _env_flag("COSIGHT_VERIFY_SHOW_USER", "0"):
        return ""
    blocking = result.get("blocking") or []
    if not blocking:
        return ""
    lines = "\n".join(f"- {i['message']}" for i in blocking[:4])
    return (
        "\n\n---\n\n⚠️ 本次交付未通过自动验收：\n\n"
        f"{lines}\n\n"
        "以上为系统自动核对的结果（文件是否真实生成、格式是否匹配）。"
        "你可以回复「继续」让我针对缺口再补一次。"
    )
