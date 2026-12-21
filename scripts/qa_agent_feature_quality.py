# -*- coding: utf-8 -*-
"""智能体「非文档类功能」输出质量全面检测（批量、可重复）。

文档处理链路（模板填写 / 简历改写 / 版式保留）已由
``scripts/qa_agent_fill_quality.py`` 单测。本脚本负责**其余全部功能**：
资讯、知识库、深度搜索、导师问答、图片生成/转换、音频/模型转换、
数据集、工作区/沙箱、知识整理等。

检测方式
--------
每个功能跑一个**最小真实样例**，然后对「返回结果」做机检打分。
判定维度（都可机检，不做主观发挥）：

1. **可调用**       工具能被 registry 找到并成功调用，不抛异常
2. **返回结构**     返回是 dict 且带 ``ok``/业务字段；错误也要结构化（不是裸异常）
3. **内容有效**     核心字段非空、非占位符、长度/数量合理
4. **产物落盘**     声称产出文件的，文件真实存在且非空（体积 > 0）
5. **错误处理**     非法入参返回**结构化错误**而不是崩溃
6. **性能**         单次调用耗时在阈值内（默认 120s，联网类放宽）

用法
----
    python scripts/qa_agent_feature_quality.py                # 全部
    python scripts/qa_agent_feature_quality.py --only news tutor
    python scripts/qa_agent_feature_quality.py --offline      # 跳过联网/调模型
    python scripts/qa_agent_feature_quality.py --json out.json
    python scripts/qa_agent_feature_quality.py --strict       # 有 P0 则非零退出

安全
----
本脚本把 ``AGENT_WORKSPACE`` 指向**临时目录**（在 import config 之前设置），
绝不触碰真实 workspace 的上传目录 / 数据库 / 知识库。
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# ---- 隔离：必须在 import config / app 之前设置 ----
_TMP_WS = Path(tempfile.mkdtemp(prefix="toolstack_feature_qa_"))
os.environ["AGENT_WORKSPACE"] = str(_TMP_WS)
os.environ.setdefault("AGENT_ATTACH_EXTRACT", "1")
_TMP_WS.mkdir(parents=True, exist_ok=True)

try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env", override=False)
except Exception:  # noqa: BLE001
    pass

# 临时工作区里的常用子目录，供工具落盘
for _sub in ("uploads", "downloads", "workspace", "zsk", "outputs"):
    (_TMP_WS / _sub).mkdir(parents=True, exist_ok=True)


# --------------------------------------------------------------------------
# 结果模型
# --------------------------------------------------------------------------
@dataclass
class Defect:
    level: str  # P0 / P1 / P2
    kind: str
    detail: str


@dataclass
class FeatureReport:
    name: str
    title: str = ""
    called: bool = False
    elapsed: float = 0.0
    skipped: bool = False
    skip_reason: str = ""
    ok: bool = False
    fields: list = field(default_factory=list)
    defects: list = field(default_factory=list)
    score: int = 100
    raw_head: str = ""

    def add(self, level: str, kind: str, detail: str) -> None:
        self.defects.append(Defect(level, kind, detail))


# --------------------------------------------------------------------------
# 判定助手
# --------------------------------------------------------------------------
_PLACEHOLDER_TOKENS = (
    "todo", "tbd", "placeholder", "占位", "待填", "示例文本",
    "lorem ipsum",
)
# 明显是「整串同一个字符重复」的填充（xxx / \\\\\\ / ....），才判占位符；
# 不能用裸 "xxx" 子串匹配 —— 会把含 "xxxx" 的正常文本（如探针串）误杀。
_REPEAT_FILL_RE = None  # 延迟编译（见 _is_placeholder）


def _is_placeholder(s: str) -> bool:
    global _REPEAT_FILL_RE
    t = (s or "").strip().lower()
    if not t:
        return True
    if _REPEAT_FILL_RE is None:
        import re as _re

        _REPEAT_FILL_RE = _re.compile(r"^(x{3,}|\.{3,}|-{3,}|_{3,}|\\{3,}|·{3,}|。{3,})$")
    if _REPEAT_FILL_RE.match(t):
        return True
    return any(tok in t for tok in _PLACEHOLDER_TOKENS)


def _blob_len(v: Any) -> int:
    """粗略衡量「内容量」：字符串取长度，容器取元素数，其他按 str 长度。"""
    if v is None:
        return 0
    if isinstance(v, str):
        return len(v.strip())
    if isinstance(v, (list, tuple, dict, set)):
        return len(v)
    return len(str(v).strip())


def _find_first(node: Any, keys: tuple[str, ...], depth: int = 0) -> tuple[str, Any] | None:
    """在嵌套 dict 里按 key 名找第一个命中的字段（用于兼容不同返回结构）。"""
    if depth > 4 or not isinstance(node, dict):
        return None
    for k, v in node.items():
        if k in keys:
            return k, v
    for v in node.values():
        if isinstance(v, dict):
            r = _find_first(v, keys, depth + 1)
            if r:
                return r
    return None


def _nonzero_artifact(paths: list[Path]) -> tuple[int, int]:
    """返回 (存在且非空的数量, 总数)。"""
    ok = 0
    for p in paths:
        try:
            if p.is_file() and p.stat().st_size > 0:
                ok += 1
        except OSError:
            pass
    return ok, len(paths)


# --------------------------------------------------------------------------
# 功能用例
# --------------------------------------------------------------------------
@dataclass
class Case:
    name: str
    title: str
    category: str
    # 真实调用：返回结果 dict
    run: Callable[[], Any]
    # 该用例要求的「至少有一个内容字段非空」的候选字段名
    content_keys: tuple[str, ...] = ()
    # 期望结果里带 ok=True（成功路径）
    expect_ok: bool = True
    # 需要落盘的产物路径（调用后检查）
    artifacts: Callable[[], list[Path]] | None = None
    # 耗时阈值（秒）
    budget: float = 120.0
    # 需要联网 / 调模型（--offline 时跳过）
    online: bool = False
    # 错误路径用例：期望返回结构化错误（不崩溃）
    negative: bool = False
    # 依赖本机环境（如 bwrap/unshare/ffmpeg）：缺依赖导致的失败降级为 P2 备注
    env_dependent: bool = False
    # 语义校验：坐实「结果确实做对了事」而不只是「没报错」。
    # 返回 (是否通过, 失败说明)；返回 None 表示跳过。
    verify: Callable[[Any], "tuple[bool, str] | None"] | None = None


def _workdir() -> Path:
    return _TMP_WS


def _bind_ctx() -> None:
    """绑定「当前用户 + 创作空间」，否则工作区类工具会拒绝服务
    （``config.current_request_user_id`` / ``current_request_project_id`` 为空）。

    ``services.user_project.load_meta`` 只要 ``projects/<uid>/<pid>/`` 目录存在
    就返回有效 meta，因此这里直接把该目录建出来。
    """
    try:
        from config import bind_request_project, bind_request_user
        from services.user_project import project_dir

        bind_request_user(1)
        bind_request_project("qa_probe")
        project_dir(1, "qa_probe").mkdir(parents=True, exist_ok=True)
    except Exception:  # noqa: BLE001
        pass


def _user_dir(kind: str) -> Path:
    from config import user_download_dir, user_upload_dir

    d = user_upload_dir() if kind == "uploads" else user_download_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _probe_root() -> Path:
    """创作空间（projects/<uid>/<pid>）的根目录 —— 工作区文件的真实落点。"""
    from services.user_project import project_dir

    d = project_dir(1, "qa_probe")
    d.mkdir(parents=True, exist_ok=True)
    return d


def _verify_news(res: Any) -> tuple[bool, str]:
    """news：必须有真实条目，且每条含标题与非空 URL。"""
    if not isinstance(res, dict):
        return False, "返回不是 dict"
    items = res.get("items")
    if not isinstance(items, list) or not items:
        return False, "items 为空（没有拉到任何资讯）"
    need = 0
    for it in items:
        if not isinstance(it, dict):
            need += 1
            continue
        if not (it.get("title") or "").strip():
            need += 1
        elif not (it.get("url") or "").strip().startswith("http"):
            need += 1
    if need:
        return False, f"{need}/{len(items)} 条资讯缺标题或缺合法 URL"
    return True, ""


def _verify_kb_monitor(res: Any) -> tuple[bool, str]:
    """kb_monitor：要么真入库，要么给出结构化原因（不能静默无事发生）。"""
    if not isinstance(res, dict):
        return False, "返回不是 dict"
    ingested = int(res.get("ingested") or 0)
    skipped = int(res.get("skipped") or 0)
    errors = res.get("errors") or []
    if ingested == 0 and skipped == 0:
        return False, f"既未入库也未跳过任何条目（errors={len(errors)}），疑似静默失败"
    return True, ""


def _verify_tutor(res: Any) -> tuple[bool, str]:
    """tutor：答案要成篇、不是占位/报错文案，且命中知识库时应带来源。"""
    if not isinstance(res, dict):
        return False, "返回不是 dict"
    ans = (res.get("answer") or "").strip()
    if len(ans) < 40:
        return False, f"答案过短（{len(ans)} 字），疑似未真正作答"
    if _is_placeholder(ans):
        return False, "答案是占位/模板文案"
    hits = int(res.get("kb_hit_count") or 0)
    srcs = res.get("sources") or []
    if hits > 0 and not srcs:
        return False, f"命中知识库 {hits} 条却未返回任何 sources"
    return True, ""


# ---- 语义校验器 ----
def _verify_kb_lint(res: Any) -> tuple[bool, str]:
    """kb_lint：播下的坏样本必须被检出（thin / missing_fm）。"""
    if not isinstance(res, dict):
        return False, "返回不是 dict"
    stats = res.get("stats") or {}
    issues = res.get("issues") or []
    bad_hit = any("qa_thin" in json.dumps(i, ensure_ascii=False) for i in issues)
    thin = int(stats.get("thin") or 0)
    missing_fm = int(stats.get("missing_fm") or 0)
    if not bad_hit and thin == 0 and missing_fm == 0:
        return False, (
            f"未检出预设的缺陷样本（thin={thin}, missing_fm={missing_fm}, "
            f"issues={len(issues)}）"
        )
    return True, ""


# ---- 工作区 / 沙箱（离线） ----
def _case_workspace() -> list[Case]:
    def _roundtrip() -> dict:
        """写文件 → 读回 → 列表 → 删除，端到端。

        注意：产物校验必须在**删除之前**完成 —— 所以用例返回里带
        ``artifact_ok`` 表示「写入后确实落盘且非空」。
        """
        from tools import workspace_files as W

        p = "qa_probe/roundtrip.txt"
        content = "AgentForge 质量检测探针 " + "x" * 40
        w = W.write_workspace_file(path=p, content=content, mode="overwrite")
        target = _probe_root() / "qa_probe" / "roundtrip.txt"
        artifact_ok = target.is_file() and target.stat().st_size > 0
        r = W.read_workspace_file(path=p)
        ls = W.list_project_workspace(kind="project")
        fcount = len((ls or {}).get("files") or (ls or {}).get("items") or [])
        d = W.delete_workspace_file(path=p)
        read_back = ""
        if isinstance(r, dict):
            read_back = str(r.get("content") or r.get("text") or "")
        return {
            "ok": bool(w and w.get("ok")) and bool(r and r.get("ok")),
            "write_bytes": (w or {}).get("bytes"),
            "artifact_ok": artifact_ok,
            "content": read_back,
            "listed_count": fcount,
            "deleted": d,
            "match": content.strip() in read_back,
        }

    def _sandbox() -> dict:
        from tools import workspace_files as W

        fn = getattr(W, "run_workspace_command", None)
        if fn is None:
            return {"ok": False, "error": "run_workspace_command 不存在"}
        # 沙箱白名单只有解释器（python/node/java/...），没有 echo/shell 内建
        out = fn(command="python -c \"print('toolstack-qa')\"")
        return out if isinstance(out, dict) else {"ok": True, "stdout": str(out)}

    return [
        Case(
            name="workspace_files",
            title="工作区文件读写（写入→读回→列表→删除）",
            category="system",
            run=_roundtrip,
            content_keys=("content", "match", "artifact_ok", "listed_count"),
            budget=30,
        ),
        Case(
            name="workspace_command",
            title="工作区沙箱命令执行",
            category="system",
            run=_sandbox,
            content_keys=("stdout", "output", "result"),
            budget=60,
            # 本地无 bwrap/unshare 时沙箱会「拒绝执行」——这是安全设计，
            # 属环境限制而非工具缺陷，检出时降级为 P2 备注。
            env_dependent=True,
        ),
    ]


# ---- 图片 / 音频 / 模型转换（离线，本地文件） ----
def _make_png(path: Path, color=(200, 60, 60)) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (240, 160), color).save(path)
    return path


def _make_wav(path: Path) -> Path:
    """生成 1 秒正弦波 WAV（不依赖 ffmpeg 生成源）。"""
    import math
    import struct
    import wave

    path.parent.mkdir(parents=True, exist_ok=True)
    rate, dur = 16000, 1.0
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = b"".join(
            struct.pack("<h", int(16000 * math.sin(2 * math.pi * 440 * i / rate)))
            for i in range(int(rate * dur))
        )
        w.writeframes(frames)
    return path


def _case_media_offline() -> list[Case]:
    def _img_convert() -> dict:
        from tools.image_convert import convert_image

        src = _make_png(_user_dir("uploads") / "qa_in.png")
        out = convert_image(file_path=str(src), output_format="jpg", requirement="转 JPG")
        return out if isinstance(out, dict) else {"ok": True, "result": str(out)}

    def _audio_convert() -> dict:
        from tools.audio_convert import convert_audio

        src = _make_wav(_user_dir("uploads") / "qa_in.wav")
        out = convert_audio(
            file_path=str(src), output_format="mp3", requirement="转 MP3"
        )
        return out if isinstance(out, dict) else {"ok": True, "result": str(out)}

    def _dataset_split() -> dict:
        import zipfile

        from tools.dataset_split import split_dataset

        z = _user_dir("uploads") / "qa_ds.zip"
        with zipfile.ZipFile(z, "w") as zf:
            for i in range(6):
                zf.writestr(f"cat_{i}.jpg", b"\xff\xd8\xff\xe0" + bytes([i]) * 32)
        out = split_dataset(file_path=str(z), train=0.5, val=0.5, name="qa_split")
        return out if isinstance(out, dict) else {"ok": True, "result": str(out)}

    def _batch_zip() -> dict:
        from tools.batch_zip import make_batch_zip

        d = _user_dir("uploads")
        a, b = d / "a.txt", d / "b.txt"
        a.write_text("alpha", encoding="utf-8")
        b.write_text("beta", encoding="utf-8")
        out = make_batch_zip(file_paths=f"{a},{b}", zip_name="qa_batch")
        return out if isinstance(out, dict) else {"ok": True, "result": str(out)}

    return [
        Case(
            name="image_convert",
            title="图片格式转换（PNG→JPG）",
            category="media",
            run=_img_convert,
            content_keys=("download_path", "output_path", "path", "filename", "result"),
            budget=60,
        ),
        Case(
            name="audio_convert",
            title="音频格式转换（WAV→MP3，走 ffmpeg）",
            category="media",
            run=_audio_convert,
            content_keys=("download_path", "filename", "output_path", "path", "result"),
            budget=90,
        ),
        Case(
            name="dataset_split",
            title="数据集切分（ZIP → train/val）",
            category="dataset",
            run=_dataset_split,
            content_keys=("download_path", "output_path", "zip_path", "filename", "message", "result"),
            budget=90,
        ),
        Case(
            name="batch_zip",
            title="批量打包 ZIP",
            category="files",
            run=_batch_zip,
            content_keys=("download_path", "output_path", "path", "zip_path", "filename", "message"),
            budget=30,
        ),
    ]


# ---- 资讯 / 知识库 / 深度搜索 / 导师（联网或调模型） ----
def _case_online() -> list[Case]:
    def _news_daily() -> dict:
        from tools.research import get_today_news

        # 主通道：ai-news-daily（GitHub 静态聚合）
        return get_today_news(limit=5, topic="ai_news_daily")

    def _kb_monitor() -> dict:
        from tools.research import monitor_ai_knowledge

        return monitor_ai_knowledge(limit_per_source=2)

    def _kb_lint() -> dict:
        """先播下「一个问题样本 + 一个正常样本」，再质检 ——
        这样能验证 lint 是否**真的检出**已知缺陷，而不是只看它有没有报错。"""
        from config import KB_DOCS_DIR
        from tools.research import lint_ai_knowledge

        wiki = Path(KB_DOCS_DIR) / "wiki"
        good = wiki / "concepts" / "qa_good.md"
        bad = wiki / "concepts" / "qa_thin.md"
        good.parent.mkdir(parents=True, exist_ok=True)
        good.write_text(
            "---\ntitle: 质量检测正常样本\nurl: https://example.com/qa-good\n"
            "updated: 2026-10-08\n---\n\n"
            "## 摘要\n\n" + "这是用于质量检测的正常内容段落。" * 12 + "\n",
            encoding="utf-8",
        )
        # 故意「过薄 + 缺 frontmatter」——lint 应当报出来
        bad.write_text("太短了。\n", encoding="utf-8")

        out = lint_ai_knowledge()
        out["_probe_good"] = str(good)
        out["_probe_bad"] = str(bad)
        return out

    def _tutor() -> dict:
        from tools.research import ai_tutor_answer

        return ai_tutor_answer(question="什么是注意力机制？请用三句话解释。", top_k=4)

    return [
        Case(
            name="news_today",
            title="今日 AI 资讯（ai-news-daily 聚合）",
            category="news",
            run=_news_daily,
            content_keys=("items", "digest", "report", "text", "message"),
            online=True,
            budget=90,
            verify=lambda res: _verify_news(res),
        ),
        Case(
            name="kb_lint",
            title="知识库质检（含预设缺陷样本检出）",
            category="knowledge",
            run=_kb_lint,
            content_keys=("issues", "stats", "summary"),
            budget=60,
            verify=lambda res: _verify_kb_lint(res),
        ),
        Case(
            name="kb_monitor",
            title="AI 知识监测入库（本地 zsk）",
            category="knowledge",
            run=_kb_monitor,
            content_keys=("message", "ingested", "source_catalog", "sources"),
            online=True,
            budget=300,
            verify=lambda res: _verify_kb_monitor(res),
        ),
        Case(
            name="tutor_answer",
            title="AI 导师问答（检索知识库后作答）",
            category="tutor",
            run=_tutor,
            content_keys=("answer",),
            online=True,
            budget=180,
            verify=lambda res: _verify_tutor(res),
        ),
    ]


# ---- 错误路径（每个都期望「结构化错误」，不是崩溃） ----
#
# 重要：**必须走 `registry.call`** —— 这才是生产路径
# （`app.py` 里 `registry.call(tool_name, data)`）。直接调 handler 会绕过
# registry 的统一异常兜底，把「本来会被包成 {"ok": false, "error": ...} 的
# 参数校验异常」误判成崩溃。
def _call_registry(name: str, args: dict) -> dict:
    from core.registry import registry

    raw = registry.call(name, args)
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": f"结果不是合法 JSON: {raw[:120]}"}


def _case_negative() -> list[Case]:
    def _tutor_empty() -> dict:
        return _call_registry("ai_tutor_answer", {"question": ""})

    def _img_bad_format() -> dict:
        from tools.image_convert import convert_image  # noqa: F401

        src = _make_png(_user_dir("uploads") / "qa_in2.png")
        return _call_registry(
            "convert_image", {"file_path": str(src), "output_format": "notaformat"}
        )

    def _read_missing() -> dict:
        return _call_registry(
            "read_workspace_file", {"path": "qa_probe/definitely_missing_file.txt"}
        )

    def _text_bad_mode() -> dict:
        return _call_registry(
            "process_text", {"text": "正文", "mode": "不存在的模式"}
        )

    return [
        Case(
            name="neg_tutor_empty",
            title="导师问答：空问题应结构化报错",
            category="tutor",
            run=_tutor_empty,
            negative=True,
            budget=30,
        ),
        Case(
            name="neg_image_format",
            title="图片转换：非法格式应结构化报错",
            category="media",
            run=_img_bad_format,
            negative=True,
            budget=30,
        ),
        Case(
            name="neg_read_missing",
            title="读文件：不存在路径应结构化报错",
            category="system",
            run=_read_missing,
            negative=True,
            budget=20,
        ),
        Case(
            name="neg_text_mode",
            title="文稿处理：非法 mode 应结构化报错",
            category="docs",
            run=_text_bad_mode,
            negative=True,
            budget=30,
        ),
    ]


def all_cases() -> list[Case]:
    return _case_workspace() + _case_media_offline() + _case_online() + _case_negative()


# --------------------------------------------------------------------------
# 执行单个用例
# --------------------------------------------------------------------------
def run_case(c: Case, *, offline: bool) -> FeatureReport:
    rep = FeatureReport(name=c.name, title=c.title)
    if offline and c.online:
        rep.skipped = True
        rep.skip_reason = "联网/调模型用例（--offline）"
        rep.score = -1
        return rep

    # 每个用例开始前重建 probe 目录，避免互相污染
    _bind_ctx()
    probe = _probe_root() / "qa_probe"
    if probe.exists():
        shutil.rmtree(probe, ignore_errors=True)
    probe.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    try:
        result = c.run()
        rep.called = True
    except Exception as e:  # noqa: BLE001
        rep.elapsed = time.time() - t0
        rep.called = True
        detail = f"{type(e).__name__}: {e}"
        if c.negative:
            # 错误路径：直接抛异常也算「结构化错误的一种」，但不理想
            rep.add("P1", "错误处理", f"非法入参直接抛异常（未走结构化错误）：{detail}")
        else:
            rep.add("P0", "可调用", f"调用抛异常：{detail}")
            rep.add("P2", "调用栈", traceback.format_exc(limit=3).splitlines()[-1][:160])
        rep.score = 100 - sum({"P0": 40, "P1": 12, "P2": 0}[d.level] for d in rep.defects)
        rep.score = max(0, rep.score)
        return rep

    rep.elapsed = time.time() - t0

    # ---- 2) 返回结构 ----
    if not isinstance(result, dict):
        rep.add("P1", "返回结构", f"返回类型 {type(result).__name__}，期望 dict")
        rep.raw_head = str(result)[:200]
    else:
        rep.raw_head = json.dumps(result, ensure_ascii=False, default=str)[:400]
        for k in list(result.keys())[:12]:
            rep.fields.append(k)

    ok_flag = result.get("ok") if isinstance(result, dict) else None
    err = result.get("error") if isinstance(result, dict) else None
    rep.ok = bool(ok_flag)

    # ---- 错误路径用例：期望 ok=False 且有 error ----
    if c.negative:
        if isinstance(result, dict):
            if ok_flag is False and err:
                pass  # 理想：结构化错误
            elif ok_flag is False:
                rep.add("P1", "错误处理", "返回 ok=False 但缺少 error 说明")
            else:
                rep.add("P1", "错误处理", f"非法入参竟然返回成功：{str(result)[:120]}")
        rep.score = 100 - sum({"P0": 40, "P1": 12, "P2": 0}[d.level] for d in rep.defects)
        rep.score = max(0, rep.score)
        return rep

    # ---- 成功路径 ----
    if ok_flag is False:
        err_txt = str(err or "")
        env_hit = c.env_dependent and any(
            k in err_txt for k in ("bwrap", "unshare", "网络隔离", "环境", "ffmpeg", "未找到")
        )
        if env_hit:
            rep.add(
                "P2", "环境依赖",
                f"因本机缺少运行依赖而拒绝执行（非工具缺陷）：{err_txt[:150]}",
            )
        else:
            rep.add("P0", "可调用", f"工具返回 ok=False：{err_txt[:160]}")

    # ---- 3) 内容有效 ----
    if ok_flag is False and c.env_dependent:
        pass  # 环境依赖导致的失败已在上面记 P2，不再叠加「内容为空」
    elif c.content_keys:
        found = _find_first(result, c.content_keys) if isinstance(result, dict) else None
        if not found:
            rep.add(
                "P1", "内容有效",
                f"返回里找不到内容字段（候选 {list(c.content_keys)}）",
            )
        else:
            key, val = found
            size = _blob_len(val)
            if size == 0:
                rep.add("P0", "内容有效", f"内容字段 `{key}` 为空")
            elif isinstance(val, str) and _is_placeholder(val):
                rep.add("P1", "内容有效", f"内容字段 `{key}` 疑似占位符：{val[:60]}")
            elif isinstance(val, str) and len(val.strip()) < 8:
                rep.add("P2", "内容有效", f"内容字段 `{key}` 过短（{len(val.strip())} 字）：{val[:40]}")

    # ---- 4) 产物落盘 ----
    if c.artifacts:
        try:
            paths = c.artifacts()
            got, total = _nonzero_artifact(paths)
            if got == 0:
                rep.add("P0", "产物落盘", f"声称产出的文件不存在或为空（{total} 个候选）")
            elif got < total:
                rep.add("P2", "产物落盘", f"仅 {got}/{total} 个产物文件存在且非空")
        except Exception as e:  # noqa: BLE001
            rep.add("P2", "产物落盘", f"产物检查跳过：{e}")

    # ---- 5) 语义校验（结果是否真的做对了事）----
    if c.verify and not (ok_flag is False and c.env_dependent):
        try:
            verdict = c.verify(result)
            if verdict is not None and not verdict[0]:
                rep.add("P0", "语义正确性", verdict[1])
        except Exception as e:  # noqa: BLE001
            rep.add("P2", "语义校验", f"校验器异常：{type(e).__name__}: {e}")

    # ---- 6) 性能 ----
    if rep.elapsed > c.budget:
        rep.add("P1", "性能", f"耗时 {rep.elapsed:.1f}s 超过阈值 {c.budget:.0f}s")

    pen = {"P0": 40, "P1": 12, "P2": 0}
    rep.score = max(0, min(100, 100 - sum(pen.get(d.level, 0) for d in rep.defects)))
    return rep


# --------------------------------------------------------------------------
# 主流程
# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description="智能体非文档功能输出质量检测")
    ap.add_argument("--only", nargs="*", help="只跑指定用例名（子串匹配）")
    ap.add_argument("--offline", action="store_true", help="跳过联网/调模型用例")
    ap.add_argument("--json", help="结果写入 JSON")
    ap.add_argument("--strict", action="store_true", help="存在 P0 缺陷时返回非零码")
    ap.add_argument("--quiet", action="store_true", help="不打印逐条明细")
    args = ap.parse_args()

    cases = all_cases()
    if args.only:
        cases = [
            c for c in cases
            if any(o.lower() in c.name.lower() or o in c.title for o in args.only)
        ]
    if not cases:
        print("没有匹配的用例")
        return 2

    reports: list[FeatureReport] = []
    for c in cases:
        rep = run_case(c, offline=args.offline)
        reports.append(rep)
        flag = "⏭️ " if rep.skipped else ("✅" if rep.score >= 85 else ("⚠️" if rep.score >= 60 else "❌"))
        took = "" if rep.skipped else f"{rep.elapsed:6.1f}s"
        print(f"{flag} {c.name:20} {c.title[:40]:42} {took:>8}", flush=True)

    # 汇总
    scored = [r for r in reports if not r.skipped]
    W = 84
    print()
    print("=" * W)
    print("智能体非文档功能输出质量检测报告")
    print("=" * W)
    p0 = p1 = p2 = 0
    for r in reports:
        for d in r.defects:
            p0 += d.level == "P0"
            p1 += d.level == "P1"
            p2 += d.level == "P2"
    if scored:
        avg = sum(r.score for r in scored) / len(scored)
        print(f"用例 {len(scored)} 个（跳过 {len(reports) - len(scored)}）  "
              f"平均分 {avg:.1f}  |  P0 {p0}  P1 {p1}  P2 {p2}")
    print("-" * W)
    for r in reports:
        if r.skipped:
            print(f"⏭️  {r.name:20} 跳过：{r.skip_reason}")
            continue
        flag = "✅" if r.score >= 85 else ("⚠️" if r.score >= 60 else "❌")
        print(f"{flag} {r.name:20} {r.score:>4}  {r.title}")

    if not args.quiet:
        for r in reports:
            if r.skipped or not r.defects:
                continue
            print()
            print(f"### {r.name} —— {r.title}（{r.score} 分）")
            if r.fields:
                print(f"    返回字段：{r.fields}")
            for d in sorted(r.defects, key=lambda x: x.level):
                print(f"    [{d.level}] {d.kind}：{d.detail}")

    if args.json:
        payload = {
            "average": round(avg, 1) if scored else None,
            "summary": {"P0": p0, "P1": p1, "P2": p2},
            "cases": [
                {**asdict(r), "defects": [asdict(d) for d in r.defects]}
                for r in reports
            ],
        }
        Path(args.json).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        print(f"\nJSON → {args.json}")

    if args.strict and p0:
        return 1
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        shutil.rmtree(_TMP_WS, ignore_errors=True)
