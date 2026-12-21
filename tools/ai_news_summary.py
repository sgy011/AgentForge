# -*- coding: utf-8 -*-
"""为「今日 AI 动态」的每条文章生成 ~150 字中文总结。

上游（`tools.ai_news_search`）只给标题 + 短 snippet，不足以让用户判断内容。
本模块负责：**抓正文 → 调 LLM 总结 150 字**。

设计要点（都是踩过的坑）：
- 必须走 `analysis_completion_kwargs()`：deepseek 默认开思考，
  非流式短 `max_tokens` 会把额度全烧在 reasoning 上，导致 `content=''`。
- `max_tokens` 要给足（150 字中文 ≈ 300 token，留 4 倍余量给思考和格式）。
- 并发 + 总预算双重约束：30 条串行会拖到分钟级，必须并行且设总超时。
- 抓正文失败 / 模型失败 → **回退到原始 snippet 截断**，绝不因单条失败丢条目。
"""
from __future__ import annotations

import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

# 目标摘要长度（中文字符）
SUMMARY_CHARS = 150
# 允许的浮动区间（LLM 不可能精确卡在 150）
SUMMARY_MIN = 110
SUMMARY_MAX = 200
# 喂给模型的正文上限（太长浪费 token，也不提升质量）
BODY_FEED_CHARS = 2600
# 正文太短就不值得总结（多半是导航/占位）
MIN_BODY_FOR_LLM = 200
# 回退收尾后至少保留这么多字，否则整段几乎没有信息量（宁可硬截补省略号）
_MIN_KEEP = 12
# 摘要短于这个长度就认为「模型没好好答」，用更强的提示词重试一次。
# ⚠️ 实测（2026-10-12）：IT之家正文前 ~500 字全是导航（首页/IT圈/最会买/…），
# 模型只看得到导航+一句导语，写出 63 字的「一句话摘要」——内容其实完整、只是太短。
# 这种不是失败，但达不到 ~150 字要求，值得带着更强指令重试一次。
RETRY_BELOW = SUMMARY_MIN
# 重度导航页的正文前缀：命中则剥掉，否则会挤占 BODY_FEED_CHARS 预算。
# 稿件头形如「2026/10/12 10:38:20 · 来源：IT之家 · 作者：归泷 · 责编：归泷 · 评论：」，
# 关键词后面可能还有值，且会连续出现多个 —— 用「关键词 + 值」的循环去吃掉整段。
_BYLINE_DATE_RE = re.compile(
    r"(?:^|\n)\s*\d{4}\s*[/\-年]\s*\d{1,2}\s*[/\-月]\s*\d{1,2}\s*日?"
    # 可选的时间部分（10:38:20 / 10:38）。用 [\s ]* 而不是 \s+，
    # 否则正则会在「吃掉空格」后把时间组判为不匹配（回溯偏好最短匹配）。
    r"(?:[\s　]*\d{1,2}\s*[:：]\s*\d{2}(?:\s*[:：]\s*\d{2})?)?"
)
_BYLINE_KV_RE = re.compile(
    r"[\s　]*(?:来源|作者|责编|编辑|评论|审核|发布|时间|日期)"
    # 值：到行尾 / 下一个「关键词：」/ 句末标点 为止。不能太长，
    # 也不能吞掉正文（合成用例里「评论：」后面直接跟正文，无换行）。
    r"\s*[:：]\s*[^\n]{0,40}?"
    r"(?=[\n]|[\s　]*(?:来源|作者|责编|编辑|评论|审核|发布|时间|日期)\s*[:：]|$|[。！？；])",
)
# 稿件头之后允许的空白/分隔符
_BYLINE_TAIL_RE = re.compile(r"^[\s　|·/\\-]*")

# ---------------------------------------------------------------- 顶部噪声行清理
# 稿件头（日期+来源/作者）之后，正文之前，常常还有**第二层噪声**：
#   · 微信公号名 / 作者名（往往重复出现两遍）
#   · 栏目名（「投资人解读」「核心变化」「行业大事」…）
#   · 摘要块（「总结：…」/「AI 总结：…」/ 以「·」开头的要点）
# ⚠️ 实测（2026-10-12）两个真实失败样本：
#   投资界 pedaily.cn：剥完稿件头后开头是
#     「· 微信公众号：字母榜 / 袁心玥 / 袁心玥 / 投资人解读 / · 国内大模型厂商…」
#     → 模型只看到编辑摘要，写出「02 模型更新静悄悄…」（栏目序号 + 小标题）当正文。
#   21经济网 21jingji.com：开头是「霞光AI实验室 / 霞光AI实验室 / 核心变化：… / 马斯克宣布…」
#     → 模型从第一个小标题开始总结，丢了导语。
# 处理方式：从稿件头之后**逐行**向后扫，丢掉连续的噪声行，遇到第一行「正文」就停。
_NOISE_EXACT_RE = re.compile(
    r"^(?:正文|导读|摘要|核心要点|核心变化|要点|编者按|责任编辑|投资人解读|行业大事|"
    r"标签|相关推荐|热门推荐|推荐阅读|广告|免责声明|版权声明)$"
)
# 以「关键词：」起头的栏目/摘要行
_NOISE_KV_HEAD_RE = re.compile(
    r"^(?:总结|摘要|导读|编者按|来源|作者|编辑|责编|评论|审核|发布|时间|日期|"
    r"微信公众号|公众号|微信|原文链接|责任编辑)\s*[:：]"
)
# 「xxAI总结」这类署名式摘要标题
_NOISE_SUMMARY_HEAD_RE = re.compile(r"^[^\n]{0,12}总结\s*[:：]?\s*$")
# 栏目/摘要行的「关键词 + 内容」形态（关键词后有正文，如「核心变化：产品范式与行业叙事双升级」）
_NOISE_SECTION_HEAD_RE = re.compile(
    r"^(?:核心变化|核心要点|核心观点|导语|导读|摘要|编者按|投资人解读|行业大事|"
    r"行业动态|本周看点|本期看点|内容要点|关键信息|划重点)\s*[:：]"
)
# 「总结：…」这类结尾式摘要（编辑器自动生成，非原文）
_NOISE_TAIL_SUMMARY_RE = re.compile(r"^[^\n]{0,12}总结\s*[:：]\s*[^\n]{10,}$")
# 以项目符号起头的要点行（摘要块特征）
_NOISE_BULLET_RE = re.compile(r"^[·•▪◦\-–—*]\s*")
# 纯名号行：2~12 个 CJK/字母/Dot 字符（作者名、公号名、实验室名）
_NOISE_ORG_RE = re.compile(r"^[\u4e00-\u9fffA-Za-z0-9·]{2,12}$")
_ORG_TAIL_RE = re.compile(
    r"(?:实验室|研究院|研究所|工作室|编辑部|科技|传媒|日报|晚报|时报|网|社|中心)$"
)


def _is_noise_line(line: str, *, seen: set) -> bool:
    """判断顶部一行是否为噪声（非正文）。`seen` 用于识别「重复出现」的行。"""
    t = line.strip()
    if not t:
        return True
    # 项目符号起头的行 → 摘要要点（无论长短）
    if _NOISE_BULLET_RE.match(t):
        return True
    # 「xx总结：」自动摘要行 → 非原文
    if _NOISE_TAIL_SUMMARY_RE.match(t):
        return True
    # 「核心变化：xxx」栏目小标题
    if _NOISE_SECTION_HEAD_RE.match(t):
        return True
    # 太长的一律当正文（噪声行都很短）
    if len(t) > 28:
        return False
    if _NOISE_EXACT_RE.match(t):
        return True
    if _NOISE_KV_HEAD_RE.match(t):
        return True
    if _NOISE_SUMMARY_HEAD_RE.match(t):
        return True
    # 重复出现的短行：同一行第二次出现基本可判定是栏目标记而非正文
    if t in seen:
        return True
    # 纯名号行（作者/公号/实验室名）
    if _NOISE_ORG_RE.match(t) and (_ORG_TAIL_RE.search(t) or len(t) <= 6):
        return True
    # 含句末标点的行是正文（噪声行不带句号）
    if any(ch in t for ch in "。！？；"):
        return False
    return False


def _strip_leading_noise(text: str, cap: int = 900) -> str:
    """丢掉开头连续的噪声行，返回从第一行正文起的内容。

    只在**前 `cap` 字**内扫描，且要求后面还剩足够正文，否则原样返回
    —— 宁可不清理，也不能把正文开头吃掉。
    """
    s = (text or "").lstrip()
    if not s:
        return s
    lines = s.split("\n")
    seen: set = set()
    idx = 0
    consumed = 0
    while idx < len(lines):
        raw = lines[idx]
        if consumed > cap:
            break
        if _is_noise_line(raw, seen=seen):
            seen.add(raw.strip())
            consumed += len(raw) + 1
            idx += 1
            continue
        break
    if idx == 0:
        return s
    rest = "\n".join(lines[idx:]).lstrip("。！？；;，、·•▪◦-–—* \t　\n")
    # 至少要有 200 字正文才认为这次清理是安全的
    if len(rest) < MIN_BODY_FOR_LLM:
        return s
    return rest


def _denav(body: str) -> str:
    """剥掉正文开头的站点导航块。

    只在**前 1200 字内**出现稿件头（日期 + 来源/作者/评论）时才动手 ——
    导航块一般就这么多，而稿件头紧跟正文。剥不掉就原样返回。
    """
    s = (body or "").strip()
    if len(s) < 400:
        return s
    m = _BYLINE_DATE_RE.search(s, 0, 1200)
    if not m:
        # 没有稿件头也要清一次顶部噪声行：
        # ⚠️ 实测 21jingji 这类页面稿件头被 `_strip_before_date` 之外的结构挡住时，
        # 第二层噪声（重复的「霞光AI实验室」+ 栏目标题）仍在开头。
        return _strip_leading_noise(s)
    # 从日期往后连续吃掉「关键词：值」序列 + 分隔符
    pos = m.end()
    for _ in range(12):  # 防御性上限
        kv = _BYLINE_KV_RE.match(s, pos)
        if kv:
            pos = kv.end()
            continue
        tail = _BYLINE_TAIL_RE.match(s, pos)
        if tail and tail.end() > pos:
            pos = tail.end()
            continue
        break
    if len(s) - pos >= MIN_BODY_FOR_LLM and pos > m.start():
        # 剥完可能残留一个句末标点（稿件头与正文之间没有换行时）
        return _strip_leading_noise(s[pos:].lstrip("。！？；;，、 \t　").strip())
    return _strip_leading_noise(s)

_SYS_PROMPT = (
    "你是 AI 领域资讯编辑。请阅读给定的文章正文，用**简体中文**写一段"
    f"**{SUMMARY_CHARS} 字左右**（{SUMMARY_MIN}–{SUMMARY_MAX} 字，**不要超过 {SUMMARY_MAX} 字**）"
    "的客观总结。\n"
    "要求：\n"
    "1. 只陈述原文事实，不要加入你的评论、推测或背景补充；\n"
    "2. 说清「谁、做了什么、关键数据/结论」；\n"
    "3. 保留原文的关键数字、机构名、模型名；官方首发售价可以保留，"
    "**严禁写入促销广告**：不要写赠品、礼包、优惠券、京豆、满减、券后价、返利、"
    "下单立减、首销福利、晒单等电商推销内容；\n"
    "4. **必须写 3~5 个短句，每句 25~45 字，句末用「。」**；"
    "不要写成一句话用逗号串到底的长句；\n"
    "5. 最后一句必须以「。」完整收尾，不要写到一半；\n"
    "6. 直接输出总结正文，不要任何前缀（如「本文」「总结：」）、不要 markdown、不要换行。"
)

# 电商促销句：IT之家等站点常在产品稿末尾夹带礼包/京豆/券后价
_PROMO_SENT_RE = re.compile(
    r"[^。！？；]*?(?:"
    r"京豆|优惠券|满减|赠品|礼包|返利|券后|到手价|活动价|专属价|"
    r"下单立减|限时优惠|首销福利|下单即送|购买即送|预售赠|晒单|"
    r"以旧换新补贴|红包"
    r")[^。！？；]*[。！？；]?"
)


def _strip_promo(text: str) -> str:
    """去掉摘要/正文中的电商促销句，保留产品与技术事实。"""
    s = (text or "").strip()
    if not s:
        return s
    s = _PROMO_SENT_RE.sub("", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" ，、；;·")
    return s


def _clip(text: str, n: int) -> str:
    s = re.sub(r"\s+", " ", (text or "")).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


_SENT_END = "。！？!?；;"


def _trim_to_sentence(text: str, n: int) -> str:
    """超长时在**句子边界**收尾，避免把摘要截成半句话。

    ⚠️ 实测：模型常写到 250~300 字，直接 `[:200]` 会截出
    「…传其正筹集800亿至1000亿」这种断句残尾。这里回退到最近的句末标点收尾。

    阈值说明（2026-10-12 踩坑）：
    最初门槛是 `cut >= SUMMARY_MIN - 40`（=70），「第一句话讲清楚了核心事实。」
    这种 13 字的合法收尾被判不合格 → 白白退化成硬截。既然目标就是
    「不切在句子中间」，句中任何位置的句末标点都应接受；
    只有回退后短到几乎没有信息量（`< _MIN_KEEP`）时才宁可硬截补省略号。
    """
    s = re.sub(r"\s+", " ", (text or "")).strip()
    if len(s) <= n:
        return s
    head = s[:n]
    cut = max(head.rfind(ch) for ch in _SENT_END)
    if cut >= _MIN_KEEP:
        return head[: cut + 1]
    # 退而求其次：找逗号/顿号，总比断在词中间好
    cut2 = max(head.rfind("，"), head.rfind("、"), head.rfind(","))
    if cut2 >= _MIN_KEEP:
        return head[: cut2 + 1]
    return head[:-1] + "…"


def _fallback_summary(fallback_text: str) -> str:
    """模型/正文不可用时的兜底：截断已有 snippet。"""
    s = re.sub(r"\s+", " ", (fallback_text or "")).strip()
    if not s:
        return ""
    return s[:SUMMARY_CHARS] + ("…" if len(s) > SUMMARY_CHARS else "")


def _normalize_summary(text: str) -> str:
    s = (text or "").strip()
    # 去掉模型爱加的前缀与包裹
    s = re.sub(r"^\s*(?:总结|摘要|本文|文章|概要)\s*[:：]\s*", "", s)
    s = s.strip().strip("“”\"'《》")
    s = re.sub(r"\s+", " ", s)
    s = _strip_promo(s)
    return s


def _build_client():
    """复用项目统一的 OpenAI 兼容客户端配置。"""
    from openai import OpenAI

    from config import DASHSCOPE_API_KEY, LLM_BASE_URL, LLM_MODEL

    key = (DASHSCOPE_API_KEY or "").strip()
    if not key:
        raise RuntimeError("未配置大模型 API Key")
    timeout = float(os.getenv("AGENT_NEWS_SUMMARY_TIMEOUT", "45"))
    return OpenAI(api_key=key, base_url=LLM_BASE_URL, timeout=timeout), LLM_MODEL


def _call_llm(client, model, system: str, user: str, *, analysis_completion_kwargs, message_text) -> str:
    """一次 LLM 调用 → 规范化后的摘要文本（异常/空串返回 ""）。"""
    kwargs: Dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        # 150 字中文 + 思考余量；给足避免被截成空串
        "max_tokens": int(os.getenv("AGENT_NEWS_SUMMARY_MAX_TOKENS", "1200")),
    }
    if analysis_completion_kwargs is not None:
        try:
            kwargs.update(analysis_completion_kwargs(0.3))
        except Exception:  # noqa: BLE001
            pass
    resp = client.chat.completions.create(**kwargs)
    msg = resp.choices[0].message
    out = ""
    if message_text is not None:
        try:
            out = message_text(msg, allow_reasoning_fallback=False) or ""
        except Exception:  # noqa: BLE001
            out = ""
    if not out:
        out = getattr(msg, "content", None) or ""
    return _normalize_summary(out)


_RETRY_SYS_PROMPT = (
    "你是 AI 领域资讯编辑。上一版总结**太短了**，请重写一版。\n"
    f"这次的总结必须写满 **{SUMMARY_CHARS} 字左右**（{SUMMARY_MIN}–{SUMMARY_MAX} 字）。\n"
    "做法：从正文里把「背景、具体做法、关键数字、影响/意义」都交代清楚，"
    "通常需要 3~5 个完整句子。\n"
    "要求：\n"
    "1. **必须写 3~5 个短句，每句 25~45 字，句末用「。」**；"
    "上一版的问题就是「一句话用逗号串到底」，导致长度不够；\n"
    "2. 只陈述原文事实，不要评论、不要推测；\n"
    "3. 保留原文的关键数字、机构名、模型名、人名；官方售价可保留，"
    "**不要写赠品/优惠券/京豆/券后价等促销广告**；\n"
    "4. 最后一句以「。」完整收尾，不要写到一半被截断；\n"
    "5. 直接输出总结正文，不要任何前缀、不要 markdown、不要换行。"
)


def _one_summary(client, model: str, title: str, url: str, body: str, snippet: str) -> str:
    """单条总结：优先用正文；不行则回退 snippet。

    正文过短（<RETRY_BELOW 字）时**带着更强的指令重试一次** ——
    实测 IT之家这类重导航页会被模型总结成 60 多字的一句话，
    不是失败但达不到 ~150 字要求。
    """
    src = _strip_promo(_denav((body or "").strip()))
    if len(src) < MIN_BODY_FOR_LLM:
        src = _strip_promo((snippet or "").strip())
    if not src:
        return ""
    try:
        from vendor.openai_compat import analysis_completion_kwargs, message_text
    except Exception:  # noqa: BLE001
        analysis_completion_kwargs = None  # type: ignore
        message_text = None  # type: ignore

    user = f"标题：{title}\n\n正文：\n{_clip(src, BODY_FEED_CHARS)}"
    try:
        out = _call_llm(
            client, model, _SYS_PROMPT, user,
            analysis_completion_kwargs=analysis_completion_kwargs,
            message_text=message_text,
        )
        # 判长度要看**截断后**的结果，而不是模型原始输出。
        # ⚠️ 实测：模型输出 216 字，但整段只有一个「。」在第 71 字，
        # 截断后只剩 72 字 —— 原始长度达标、可交付长度不达标，必须重试。
        trimmed = _trim_to_sentence(out, SUMMARY_MAX) if out else ""
        if len(trimmed) < RETRY_BELOW:
            try:
                again = _call_llm(
                    client, model, _RETRY_SYS_PROMPT, user,
                    analysis_completion_kwargs=analysis_completion_kwargs,
                    message_text=message_text,
                )
                if again:
                    trimmed2 = _trim_to_sentence(again, SUMMARY_MAX)
                    if len(trimmed2) > len(trimmed):
                        trimmed = trimmed2
            except Exception as e:  # noqa: BLE001
                logger.debug("摘要重试失败 %s: %s", url, e)
        if len(trimmed) < 30:
            # 仍然太短 → 说明模型没好好答（或被截断），用兜底
            return _fallback_summary(snippet or body)
        return trimmed
    except Exception as e:  # noqa: BLE001
        logger.warning("摘要生成失败 %s: %s", url, e)
        return _fallback_summary(snippet or body)


def summarize_articles(
    items: List[Dict[str, Any]],
    *,
    workers: int = 6,
    budget_sec: float = 90.0,
    fetch_body: bool = True,
) -> List[Dict[str, Any]]:
    """就地补全每条 item 的 `summary`（~150 字）。

    - `fetch_body=True` 时先抓正文（item 已有 `_body` 则复用，如百度结果）
    - 任一条失败都回退 snippet，**保证条目数量不因摘要失败而减少**
    """
    if not items:
        return items
    try:
        client, model = _build_client()
    except Exception as e:  # noqa: BLE001
        logger.warning("无可用模型，摘要回退为截断：%s", e)
        for it in items:
            if not (it.get("summary") or "").strip():
                it["summary"] = _fallback_summary(it.get("_body") or "")
        return items

    # 1) 补齐正文（并发）
    if fetch_body:
        need = [it for it in items if not (it.get("_body") or "").strip()]
        if need:
            from tools.ai_news_search import _fetch_body

            ex = ThreadPoolExecutor(max_workers=min(8, max(2, workers)))
            try:
                futs = {ex.submit(_fetch_body, it.get("url") or ""): it for it in need}
                try:
                    for fut in as_completed(futs, timeout=budget_sec * 0.6):
                        it = futs[fut]
                        try:
                            it["_body"] = (fut.result(timeout=1) or "")[:6000]
                        except Exception:
                            it["_body"] = ""
                except Exception as e:  # noqa: BLE001
                    logger.warning("正文抓取部分超时: %s", e)
            finally:
                try:
                    ex.shutdown(wait=False, cancel_futures=True)
                except TypeError:
                    ex.shutdown(wait=False)

    # 2) 并发总结
    ex = ThreadPoolExecutor(max_workers=max(2, workers))
    try:
        futs = {
            ex.submit(
                _one_summary,
                client,
                model,
                it.get("title") or "",
                it.get("url") or "",
                it.get("_body") or "",
                it.get("summary") or "",
            ): it
            for it in items
        }
        try:
            for fut in as_completed(futs, timeout=max(20.0, budget_sec)):
                it = futs[fut]
                try:
                    s = fut.result(timeout=1) or ""
                except Exception:
                    s = ""
                if s:
                    it["summary"] = s
                elif not (it.get("summary") or "").strip():
                    it["summary"] = _fallback_summary(it.get("_body") or "")
        except Exception as e:  # noqa: BLE001
            logger.warning("摘要部分超时/失败，剩余条目用兜底: %s", e)
            for it in items:
                if not (it.get("summary") or "").strip():
                    it["summary"] = _fallback_summary(it.get("_body") or "")
    finally:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            ex.shutdown(wait=False)

    done = sum(1 for it in items if (it.get("summary") or "").strip())
    logger.info("摘要完成 %s/%s 条", done, len(items))
    return items
