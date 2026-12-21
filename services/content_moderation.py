# -*- coding: utf-8 -*-
"""社区内容审核：发帖 / 回帖前的敏感内容检测（纯本地，无外部依赖）。

设计要点
- **零外部调用**：本地词表 + 正则规则，微秒级完成，不拖慢发布链路，也不泄露用户内容给第三方
- **抗绕过归一化**：全角→半角、大小写折叠、剔除零宽字符 / 空白 / 常见分隔符，
  可拦截「法 轮 功」「法x轮x功」这类插字变体
- **词表可热扩展**：`workspace/moderation_words.txt` 每行 `词` 或 `词|类别`，
  改词不必改代码；文件不存在也不影响启动
- **可追溯**：命中的类别与脱敏片段写入 `workspace/logs/moderation_audit.log`（不落原文）
- **可开关**：`COMMUNITY_MODERATION_ENABLED=0` 关闭（默认开启）
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from config import WORKSPACE

# —— 类别标签（对外提示用，不暴露具体词）——
CATEGORY_LABELS = {
    "politics": "涉政违规",
    "terror": "暴恐违法",
    "porn": "色情低俗",
    "gambling": "赌博博彩",
    "drugs": "毒品违禁",
    "fraud": "诈骗违法",
    "ad": "广告引流",
    "abuse": "辱骂攻击",
    "academic": "学术不端",
    "minor": "涉未成年人不良内容",
}

# —— 内置词表（可按需在 moderation_words.txt 扩展）——
_BUILTIN_WORDS: Dict[str, Tuple[str, ...]] = {
    "politics": (
        "颠覆国家政权", "分裂国家", "煽动颠覆", "推翻政府", "暴力革命",
        "台独", "港独", "疆独", "藏独", "一中一台", "法轮功",
        "六四事件", "反共", "反华", "打倒共产党", "国家主席下台",
    ),
    "terror": (
        "恐怖袭击", "制造爆炸", "自制炸弹", "炸弹制作", "枪支买卖", "买枪",
        "砍人", "灭门", "雇凶", "杀人教程", "暴恐视频",
    ),
    "porn": (
        "色情", "黄色视频", "成人影片", "裸聊", "约炮", "一夜情",
        "嫖娼", "卖淫", "情色", "h片", "黄片",
    ),
    "gambling": (
        "网络赌博", "博彩", "六合彩", "赌球", "赌场", "时时彩",
        "棋牌赌博", "下注平台", "私彩",
    ),
    "drugs": (
        "冰毒", "海洛因", "摇头丸", "大麻交易", "贩毒", "制毒",
        "吸毒教程", "麻醉药出售",
    ),
    "fraud": (
        "刷单兼职", "代开发票", "办假证", "买卖银行卡", "洗钱", "电信诈骗",
        "冒充客服退款", "刷流水", "跑分平台", "套现",
    ),
    "abuse": (
        "去死吧", "死全家", "傻逼", "你妈的", "操你", "滚出去死",
    ),
    "academic": (
        "代写论文", "论文代写", "代写作业", "代考试", "代考", "包过包毕业",
        "枪手代做", "花钱买证", "代课", "替课", "代上课", "代签到", "代答到", "替签到",
        # 买卖考试答案 / 替考类（补：此前「出售四六级答案」可绕开）
        "出售答案", "答案出售", "卖答案", "买答案", "四六级答案", "考研答案",
        "包过", "替考", "代做作业",
    ),
    "minor": (
        "未成年裸照", "萝莉裸", "儿童色情", "幼女性",
    ),
}

# —— 正则规则（归一化文本上匹配）——
_RULES: Tuple[Tuple[str, str, str], ...] = (
    # (类别, 正则, 说明)
    ("ad", r"(加|联系|添加|找)(我|客服)?.{0,4}(微信|weixin|vx|v信|威信|qq|扣扣|企鹅)", "引导加私聊联系方式"),
    ("ad", r"(微信|weixin|vx|v信|威信|qq)\s*[:：]?\s*\d{5,12}", "附带社交账号"),
    ("ad", r"(扫码|扫一扫).{0,6}(进群|入群|加群)", "扫码引流"),
    ("ad", r"(兼职|日结|月入过万|躺赚|轻松赚钱).{0,10}(加|联系|私聊)", "兼职引流话术"),
    ("fraud", r"(点击|打开).{0,6}(链接|网址).{0,10}(领取|中奖|返现)", "中奖返现诱导"),
    ("minor", r"(未成年|小学生|初中生).{0,8}(裸|色情|约)", "涉未成年人不良内容"),
    ("academic", r"(出售|贩卖|提供|求购|购买|买|卖).{0,4}(答案|试题|真题|原题|考题)", "买卖考试答案"),
    ("academic", r"(包|保)(过|通过).{0,4}(考试|四级|六级|雅思|托福|考研)", "考试包过承诺"),
)

_ZERO_WIDTH = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)
_SPLIT_CHARS = re.compile(r"[\s\u3000·・\-_—~*^`．。,，;；:：'\"“”‘’()（）\[\]【】<>《》/\\|+]+")


def is_enabled() -> bool:
    return (os.getenv("COMMUNITY_MODERATION_ENABLED") or "1").strip().lower() in ("1", "true", "yes", "on")


def _words_file() -> Path:
    raw = (os.getenv("MODERATION_WORDS_FILE") or "").strip()
    return Path(raw) if raw else (Path(WORKSPACE) / "moderation_words.txt")


_word_cache: Optional[Dict[str, List[Tuple[str, str]]]] = None
_word_cache_mtime: float = -1.0


def _norm(text: str) -> str:
    """归一化：NFKC 全角转半角 + 小写 + 去零宽 + 去分隔符。"""
    s = unicodedata.normalize("NFKC", text or "").lower().translate(_ZERO_WIDTH)
    return _SPLIT_CHARS.sub("", s)


def load_words(force: bool = False) -> Dict[str, List[Tuple[str, str]]]:
    """加载词表：内置 + 外部文件。返回 {类别: [(归一化词, 原词), ...]}。"""
    global _word_cache, _word_cache_mtime
    path = _words_file()
    try:
        mtime = path.stat().st_mtime if path.is_file() else 0.0
    except OSError:
        mtime = 0.0
    if _word_cache is not None and not force and mtime == _word_cache_mtime:
        return _word_cache

    table: Dict[str, List[Tuple[str, str]]] = {}
    for cat, words in _BUILTIN_WORDS.items():
        for w in words:
            n = _norm(w)
            if n:
                table.setdefault(cat, []).append((n, w))

    if mtime:
        try:
            for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                if "|" in line:
                    word, cat = (line.split("|", 1) + [""])[:2]
                    word, cat = word.strip(), cat.strip()
                else:
                    word, cat = line, "custom"
                if not word:
                    continue
                cat = cat or "custom"
                n = _norm(word)
                if n:
                    table.setdefault(cat, []).append((n, word))
        except OSError:
            pass

    # 长词优先，避免短词先命中导致提示笼统
    for cat in table:
        table[cat].sort(key=lambda x: len(x[0]), reverse=True)
    _word_cache, _word_cache_mtime = table, mtime
    return table


def _mask(word: str) -> str:
    w = (word or "").strip()
    if len(w) <= 1:
        return "*"
    if len(w) == 2:
        return w[0] + "*"
    return w[0] + "*" * (len(w) - 2) + w[-1]


def _audit(scene: str, uid: Any, hit: Dict[str, Any], texts: Sequence[str]) -> None:
    try:
        log_dir = Path(WORKSPACE) / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256("\n".join(texts).encode("utf-8", "ignore")).hexdigest()[:16]
        rec = {
            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
            "scene": scene,
            "uid": uid,
            "category": hit.get("category"),
            "matched": hit.get("matched"),
            "text_len": sum(len(t or "") for t in texts),
            "text_sha256_16": digest,
        }
        with open(log_dir / "moderation_audit.log", "a", encoding="utf-8") as fp:
            fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass  # 审计失败绝不影响主流程


def check_texts(texts: Iterable[str]) -> Dict[str, Any]:
    """检测若干文本，返回 {'allowed': bool, 'category'/'label'/'matched'/'reason'}。"""
    items = [str(t or "") for t in texts if t]
    if not is_enabled() or not items:
        return {"allowed": True}

    combined_raw = "\n".join(items)
    combined = _norm(combined_raw)

    table = load_words()
    for cat, entries in table.items():
        for n, original in entries:
            if n and n in combined:
                label = CATEGORY_LABELS.get(cat, "违规内容")
                return {
                    "allowed": False,
                    "category": cat,
                    "label": label,
                    "matched": _mask(original),
                    "reason": f"内容包含{label}信息（命中片段：{_mask(original)}），请修改后再发布。",
                }

    for cat, pattern, why in _RULES:
        m = re.search(pattern, combined, flags=re.I)
        if m:
            label = CATEGORY_LABELS.get(cat, "违规内容")
            return {
                "allowed": False,
                "category": cat,
                "label": label,
                "matched": _mask(m.group(0)[:8]),
                "reason": f"内容疑似{label}（{why}），请修改后再发布。",
            }

    return {"allowed": True}


def guard(texts: Iterable[str], scene: str = "post", uid: Any = None) -> Optional[Dict[str, Any]]:
    """审核入口：通过返回 None；命中返回可直接返回给前端的错误体。"""
    items = [str(t or "") for t in texts if t]
    result = check_texts(items)
    if result.get("allowed"):
        return None
    _audit(scene, uid, result, items)
    return {
        "ok": False,
        "success": False,
        "blocked": True,
        "category": result.get("category"),
        "label": result.get("label"),
        "error": result.get("reason") or "内容包含敏感信息，请修改后再发布",
    }
