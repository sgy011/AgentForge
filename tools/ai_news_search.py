# -*- coding: utf-8 -*-
"""今日 AI 动态的「深度搜索」信源（Tavily + 百度）。

背景（2026-10-12 用户要求）：
首页「今日 AI 发展动态」原先由 Hacker News 主导（30 条里 19 条，全英文），
中文用户看到的多是英文社区帖。改为**深度搜索**取材：

  - Tavily（主）—— 复用 `vendor.cosight...tavily_util`，带双 key 轮换 + 额度熔断。
    对本项目是「已授权第三方检索 API」，返回 snippet + 原始 URL。
  - 百度（辅）—— 复用 `vendor.cosight...search_util.search_baidu`，
    覆盖中文一手内容。⚠️ 百度结果里**广告跳转占比很高**（实测 5 条中 3 条是
    `baidu.php?url=` 跳转、正文为 `(empty page)`），必须严格过滤。

合规：两者都是**检索 API / 搜索引擎**，不是爬取站点内容 —— 我们只取标题、
摘要与**原始链接**，正文仅用于本地生成摘要、不对外搬运。百度结果经
`core.crawl_robots` 逐条校验后才抓正文（见 `_robots_ok`）。

本模块只负责「取回候选条目」，摘要生成在 `ai_news_today` 侧统一做。
"""
from __future__ import annotations

import logging
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

# 检索用的中文提问（覆盖「模型/产品/研究/政策/融资」几个面向）
# ⚠️ 用**新闻式**措辞（含「今日/最新/发布」），配合 Tavily `topic="news"` 才有效；
# 写成「什么是大模型」这类静态提问会捞回百科/教程页而非当日新闻。
DEEP_SEARCH_QUERIES: List[str] = [
    "人工智能 大模型 最新发布 进展",
    "AI 大模型 产品 发布 上线",
    "人工智能 监管 政策 新规",
    "AI 公司 融资 投资 收购",
    "大模型 开源 模型 更新",
]

# 单次检索取回条数
TAVILY_PER_QUERY = 6
BAIDU_PER_QUERY = 6

# --------------------------------------------------------------------------- #
# 链接质量闸门（百度的广告跳转是最大噪声源）
# --------------------------------------------------------------------------- #
# 百度广告/跳转链接特征：baidu.php?url= 、/link?url= 、wappass 验证页
_AD_URL_RE = re.compile(
    r"(?i)(baidu\.com/(?:baidu\.php|link)\?url=|wappass\.baidu\.com|/static/captcha/)"
)
# 抓不到正文的占位
_EMPTY_BODY = "(empty page)"
# 明显非内容页（搜索页 / 首页 / 标签页 / 下载页）
_NON_ARTICLE_RE = re.compile(
    r"(?i)/("
    r"s\?|search|tag|tags|category|categories|author|user|login|register|"
    r"download|app|about|contact|privacy|terms|rss|feed|sitemap"
    r")(/|$|\?)"
)

# 中文科技/AI 内容为主的白名单域名（百度结果据此提纯）
_BAIDU_ALLOW_HOSTS: List[str] = [
    "qbitai.com",           # 量子位
    "ithome.com",           # IT之家
    "jiqizhixin.com",       # 机器之心
    "36kr.com",             # 36 氪
    "tmtpost.com",          # 钛媒体
    "infoq.cn",             # InfoQ 中文
    "leiphone.com",         # 雷锋网
    "sina.com.cn", "sina.cn",
    "sohu.com",
    "163.com",
    "qq.com",
    "ifeng.com",
    "thepaper.cn",          # 澎湃
    "people.com.cn",        # 人民网
    "xinhuanet.com",        # 新华网
    "stdaily.com",          # 科技日报
    "cnbeta.com.tw", "cnbeta.com",
    "oschina.net",
    "csdn.net",
    "juejin.cn",
    "cloud.tencent.com",    # 腾讯云社区
    "developer.aliyun.com",
    "huaweicloud.com",
    "arxiv.org",
    "huggingface.co",
    "openai.com",
    "anthropic.com",
    "deepmind.google",
    "research.google",
    "microsoft.com",
    "nvidia.com",
    "baike.baidu.com",      # 百科（内容稳定、可读）
    "zhihu.com",
    "jianshu.com",
]

# 明确排除的域名（聚合/社交噪声、广告落地页）
_BAIDU_DENY_HOSTS: List[str] = [
    "baidu.com",            # 除 baike 外（在 allow 里已单独放行），首页/跳转一律不要
    "bitauto.com", "autohome.com.cn",   # 汽车广告
    "taobao.com", "tmall.com", "jd.com", "pinduoduo.com",   # 电商
]

_AI_TOKEN_RE = re.compile(
    r"(?i)\b(ai|a\.i\.|llm|gpts?|chatgpt|openai|anthropic|claude|gemini|deepseek|qwen|"
    r"llama|mistral|agent|agents|agentic|rag|mcp|diffusion|transformer|multimodal|"
    r"reinforcement|neural|machine\s*learning|deep\s*learning|nvidia|gpu|inference)\b"
)
_CN_AI_RE = re.compile(
    r"人工智能|大模型|智能体|多模态|深度学习|机器学习|神经网络|算法模型|训练|推理|"
    r"开源模型|语料|算力|具身智能|自动驾驶|生成式"
)


def _host(url: str) -> str:
    try:
        return (urlparse(url or "").netloc or "").lower().split(":")[0]
    except Exception:
        return ""


def _host_matches(host: str, patterns: List[str]) -> bool:
    return any(host == p or host.endswith("." + p) for p in patterns)


def _looks_ai(title: str, body: str = "") -> bool:
    blob = f"{title}\n{body}"
    return bool(_AI_TOKEN_RE.search(blob) or _CN_AI_RE.search(blob))


# 标题尾部的站点名后缀：Tavily/百度常把「标题 - 站点名」「标题_频道_站名」整条返回，
# 展示在首页会显得很脏（实测「大模型长假静悄悄_投资界」「…– Unite.AI」）。
#
# 策略：按分隔符（- – — _ | ｜）切段，**从右往左**逐段判断是不是「站点样」的段
# （段内无句末标点、无逗号、长度 ≤ 24、且不像正文句子），是就削掉，直到遇到正文段。
# 比「一个正则匹配后缀」稳得多 —— 层级数量、中英文混排都能处理。
_TITLE_SEP_RE = re.compile(r"\s*[-–—_|｜]\s*")
# 站点名里的常见词（中国媒体）
_SITE_WORDS = (
    "网", "报", "日报", "晚报", "时报", "周报", "在线", "新闻", "财经", "科技",
    "之家", "头条", "快讯", "专栏", "频道", "观察", "评论", "快报", "周刊", "月刊",
    "广播", "电视台", "传媒", "媒体", "客户端", "资讯", "门户", "金投", "观察者",
    "证券之星", "新浪", "搜狐", "网易", "腾讯", "凤凰", "澎湃", "界面", "第一财经",
    "投资者网", "媒体广场", "电子工程专辑", "华声在线", "湖南在线", "要闻", "吴说区块链",
    "Unite.AI", "TechCrunch", "VentureBeat", "The Verge", "Reuters", "Bloomberg",
    "App", "AI",
    # 繁体/海外华文媒体（实测 Tavily 会返回）
    "大紀元", "大纪元", "聯合報", "联合报", "自由時報", "自由时报",
    "中央社", "中時", "中时", "經濟日報", "经济日报", "工商時報",
)
# 中文媒体尾字/词（出现在段尾就基本可判为站点名）
_SITE_TAIL_RE = re.compile(
    r"(?:界|网|報|报|刊|社|台|在线|在線|之家|头条|頭條|资讯|資訊|财经|財經|"
    r"科技|观察|觀察|评论|評論|新闻|新聞|日报|日報|时报|時報|周刊|傳媒|传媒|"
    r"媒体|媒體|频道|頻道|专栏|專欄|快讯|快訊|客户端|用戶端|实验室|實驗室|研究院)$"
)
# 正文里常见的「频道/主题标签」段：出现在标题尾部且被分隔符切开时，多半是 SEO 关键词串
_TOPIC_TAG_RE = re.compile(
    r"^(?:人工智能|AI|大模型|人工智能法|人工智能基本法|韩国人工智能.*|"
    r"融资|估值|交易|开发商|美国|中国|韩国|日本|欧洲|监管|政策|"
    r"互联网|科技|财经|数码|手机|汽车|游戏|娱乐)$"
)


def _is_site_segment(seg: str) -> bool:
    """判断切出来的一段是不是「站点/频道名」而不是正文标题的一部分。"""
    s = (seg or "").strip()
    if not s or len(s) > 24:
        return False
    # 含句末标点/逗号/冒号 → 更像正文句子
    if re.search(r"[。！？；，、：,:;!?]", s):
        return False
    # 命中已知站点词
    if any(w in s for w in _SITE_WORDS):
        return True
    # 纯域名样（xxx.com / xxx.cn / xxx.io）
    if re.fullmatch(r"[A-Za-z0-9.\-]+\.(?:com|cn|net|org|io|co)", s):
        return True
    # 短英文/混合串（如「Unite.AI」「ActuIA」「Investor's Business Daily」）
    if len(s) <= 16 and not re.search(r"[\u4e00-\u9fff]", s):
        return True
    # 短中文段且以媒体尾字结尾（如「投资界」「量子位」「智东西」「大紀元」）
    if len(s) <= 10 and _SITE_TAIL_RE.search(s):
        return True
    return False


def _is_short_tag(seg: str) -> bool:
    """短标签段（SEO 关键词串里的一节，如「美国」「融资」「估值」）。

    只在右邻已确认是站点段时才用它继续左削，避免误伤正文。
    """
    s = (seg or "").strip()
    if not s:
        return False
    if _TOPIC_TAG_RE.match(s):
        return True
    if len(s) > 6:
        return False
    return not re.search(r"[。！？；，、：,:;!?]", s)


def _clean_title(title: str) -> str:
    """去掉标题尾部的站点/频道后缀。

    按分隔符切段后从右往左削掉「站点样」的段。

    ⚠️ 不能用「split 后重新 join」——会把正文里的连字符也规范化
    （实测「GPT-6」被拼成「GPT - 6」、「｜」被改成「-」）。
    这里只记录分隔符的**字符位置**，最后按位置切片，原样保留正文分隔符。
    """
    t = (title or "").strip()
    if not t:
        return t
    # 记录每个分隔符的 (起点, 终点, 分隔符后一段的正文范围)
    seps = [(m.start(), m.end()) for m in _TITLE_SEP_RE.finditer(t)]
    if not seps:
        return t

    def seg_of(i: int) -> str:
        """第 i 个分隔符之后那一段（到下一个分隔符或结尾）。"""
        start = seps[i][1]
        end = seps[i + 1][0] if i + 1 < len(seps) else len(t)
        return t[start:end]

    # 从右往左扫描。判定规则分三种：
    #   1) 该段是「站点样」→ 一定削
    #   2) 该段是「主题标签」且右边已经削过至少一段 → 削（SEO 关键词串）
    #   3) 该段是「短标签」且右边已经削过至少一段 → 削
    cut = len(t)
    removed = 0
    for i in range(len(seps) - 1, -1, -1):
        seg = seg_of(i)
        if _is_site_segment(seg):
            cut = seps[i][0]
            removed += 1
        elif removed and _is_short_tag(seg):
            cut = seps[i][0]
            removed += 1
        else:
            break

    # 特例：纯「主题标签串」标题（如「…新进展与启示|人工智能|韩国人工智能行动计划|人工智能基本法」），
    # 尾段全是短标签、一个站点名都没有 —— 只要**尾部连续 ≥2 段**都是标签就整体削掉。
    if removed == 0:
        run: List[int] = []
        for i in range(len(seps) - 1, -1, -1):
            if _is_short_tag(seg_of(i)):
                run.append(i)
            else:
                break
        if len(run) >= 2 and all(_TOPIC_TAG_RE.match(seg_of(i)) for i in run):
            cut = seps[min(run)][0]

    cand = t[:cut].strip(" \t-–—_|｜")
    if 6 <= len(cand) < len(t):
        return cand
    return t


def _usable_url(url: str) -> bool:
    """链接可用性闸门：剔广告跳转、非文章页、非 http(s)。"""
    u = (url or "").strip()
    if not u.startswith(("http://", "https://")):
        return False
    if _AD_URL_RE.search(u):
        return False
    path = urlparse(u).path or ""
    if _NON_ARTICLE_RE.search(path):
        return False
    return True


def _baidu_accept(url: str, body: str, *, allowed: Optional[List[str]] = None) -> bool:
    """百度结果的提纯闸门（严格模式：域名白名单 + 必须抓到正文）。

    ⚠️ 实测百度结果 5 条里 3 条是 `baidu.php?url=` 广告跳转、正文 `(empty page)`。
    只靠「有没有正文」还不够（广告页也可能有），故叠加域名白名单。
    """
    if not _usable_url(url):
        return False
    b = (body or "").strip()
    if not b or b == _EMPTY_BODY or len(b) < 120:
        return False
    if b.startswith(("HTTP Error", "Non-HTML content", "Error fetching", "Request timed out")):
        return False
    h = _host(url)
    if not h:
        return False
    if _host_matches(h, _BAIDU_DENY_HOSTS) and not h.startswith("baike."):
        return False
    if allowed is not None and not _host_matches(h, allowed):
        return False
    return True


# --------------------------------------------------------------------------- #
# 正文抓取（百度侧需要，用于过滤 + 供摘要）
# --------------------------------------------------------------------------- #
def _fetch_body(url: str, *, timeout: float = 20.0) -> str:
    """抓正文纯文本；失败返回空串（不抛）。"""
    try:
        from vendor.cosight.cosight_app.cosight.tool.search_util import fetch_url_content
    except Exception as e:  # noqa: BLE001
        logger.debug("fetch_url_content 不可用: %s", e)
        return ""
    import asyncio

    async def _run() -> str:
        try:
            return await asyncio.wait_for(fetch_url_content(url), timeout=timeout)
        except Exception:  # noqa: BLE001
            return ""

    try:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None:
            # 已在事件循环里（不应发生，本模块跑在线程池）：退化为独立线程
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                return ex.submit(lambda: asyncio.run(_run())).result(timeout=timeout + 5)
        return asyncio.run(_run())
    except Exception as e:  # noqa: BLE001
        logger.debug("fetch body failed %s: %s", url, e)
        return ""


# --------------------------------------------------------------------------- #
# Tavily
# --------------------------------------------------------------------------- #
def fetch_tavily_ai(
    *, queries: Optional[List[str]] = None, per_query: int = TAVILY_PER_QUERY, days: int = 3
) -> List[Dict[str, Any]]:
    """Tavily 深度检索（复用统一客户端：双 key 轮换 + 432 熔断）。

    ⚠️ **必须传 `topic="news"`**（实测关键差异）：
      - `topic=None` → Tavily 走通用索引，返回的是**无日期的常青页**
        （「什么是 LLM?」「大模型列表」「维基百科」），完全不是「今日动态」；
      - `topic="news"` → 返回带 `published_date` 的**真实新闻**（当天/近几天），
        且 Tavily 侧已按新鲜度排序。
    这是 2026-10-12 实测对比得出的结论，别改成默认 topic。
    """
    try:
        from vendor.cosight.cosight_app.common.tavily_util import (
            tavily_circuit_open,
            tavily_search,
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("tavily_util 不可用: %s", e)
        return []
    if tavily_circuit_open():
        # 仍走 tavily_search：内部会 DeepSeek Search 补位
        logger.warning("Tavily 熔断中，改用 DeepSeek Search 补位")

    qs = queries or DEEP_SEARCH_QUERIES
    out: List[Dict[str, Any]] = []
    seen: set = set()

    def _one(q: str) -> List[Dict[str, Any]]:
        try:
            return (
                tavily_search(
                    q, max_results=per_query, days=days, topic="news", timeout=25.0
                )
                or []
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("tavily query failed (%s): %s", q, e)
            return []

    ex = ThreadPoolExecutor(max_workers=min(4, len(qs)))
    try:
        futs = {ex.submit(_one, q): q for q in qs}
        try:
            for fut in as_completed(futs, timeout=40):
                try:
                    hits = fut.result(timeout=1) or []
                except Exception:
                    hits = []
                for h in hits:
                    url = (h.get("url") or "").strip()
                    title = _clean_title((h.get("title") or "").strip())
                    if not url or not title or not _usable_url(url):
                        continue
                    if not _looks_ai(title, h.get("snippet") or ""):
                        continue
                    key = url.lower().rstrip("/")
                    if key in seen:
                        continue
                    seen.add(key)
                    provider = (h.get("provider") or "tavily").strip().lower()
                    src = "DeepSeek 搜索" if provider == "deepseek" else "Tavily 深度搜索"
                    out.append(
                        {
                            "title": title,
                            "url": url,
                            "summary": (h.get("snippet") or "").strip()[:400],
                            # news topic 会带发布日期；用于新鲜度过滤
                            "published": (h.get("published_date") or "").strip(),
                            "source": src,
                            "heat": int(float(h.get("score") or 0) * 100),
                        }
                    )
        except Exception as e:  # noqa: BLE001
            logger.warning("tavily 部分查询超时/失败: %s", e)
    finally:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            ex.shutdown(wait=False)
    out.sort(key=lambda x: -int(x.get("heat") or 0))
    return out


def fetch_deepseek_ai(
    *, queries: Optional[List[str]] = None, per_query: int = TAVILY_PER_QUERY
) -> List[Dict[str, Any]]:
    """DeepSeek Search 直连（不经 Tavily），用于资讯深度聚合补源。"""
    try:
        from services.deepseek_tools_api import deepseek_search_enabled, search
    except Exception as e:  # noqa: BLE001
        logger.warning("deepseek_tools_api 不可用: %s", e)
        return []
    if not deepseek_search_enabled():
        return []

    qs = queries or DEEP_SEARCH_QUERIES
    out: List[Dict[str, Any]] = []
    seen: set = set()

    def _one(q: str) -> List[Dict[str, Any]]:
        try:
            return search(q, count=per_query, need_content=False) or []
        except Exception as e:  # noqa: BLE001
            logger.warning("deepseek search failed (%s): %s", q, e)
            return []

    ex = ThreadPoolExecutor(max_workers=min(4, len(qs)))
    try:
        futs = {ex.submit(_one, q): q for q in qs}
        try:
            for fut in as_completed(futs, timeout=45):
                try:
                    hits = fut.result(timeout=1) or []
                except Exception:
                    hits = []
                for h in hits:
                    url = (h.get("url") or "").strip()
                    title = _clean_title((h.get("title") or "").strip())
                    if not url or not title or not _usable_url(url):
                        continue
                    snippet = (h.get("summary") or h.get("snippet") or "").strip()
                    if not _looks_ai(title, snippet):
                        continue
                    key = url.lower().rstrip("/")
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        heat = int(float(h.get("rerank_score") or 1.5) / 3.0 * 100)
                    except (TypeError, ValueError):
                        heat = 50
                    out.append(
                        {
                            "title": title,
                            "url": url,
                            "summary": snippet[:400],
                            "published": str(h.get("date") or "").strip(),
                            "source": "DeepSeek 搜索",
                            "heat": heat,
                        }
                    )
        except Exception as e:  # noqa: BLE001
            logger.warning("deepseek 部分查询超时/失败: %s", e)
    finally:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            ex.shutdown(wait=False)
    out.sort(key=lambda x: -int(x.get("heat") or 0))
    return out


# --------------------------------------------------------------------------- #
# 百度
# --------------------------------------------------------------------------- #
def fetch_baidu_ai(
    *,
    queries: Optional[List[str]] = None,
    per_query: int = BAIDU_PER_QUERY,
    allow_list: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """百度检索（中文一手内容），严格过滤广告与低质结果。

    百度返回的每条都带正文（`search_baidu` 内部已抓），因此这里能直接做
    「正文存在性 + 域名白名单」双重提纯，无需再抓一次。
    """
    try:
        from vendor.cosight.cosight_app.cosight.tool.search_util import search_baidu
    except Exception as e:  # noqa: BLE001
        logger.warning("search_baidu 不可用: %s", e)
        return []

    qs = queries or DEEP_SEARCH_QUERIES
    out: List[Dict[str, Any]] = []
    seen: set = set()

    def _one(q: str) -> List[Dict[str, Any]]:
        try:
            return search_baidu(q, max_results=per_query) or []
        except Exception as e:  # noqa: BLE001
            logger.warning("baidu query failed (%s): %s", q, e)
            return []

    ex = ThreadPoolExecutor(max_workers=min(3, len(qs)))
    try:
        futs = {ex.submit(_one, q): q for q in qs}
        try:
            for fut in as_completed(futs, timeout=70):
                try:
                    rows = fut.result(timeout=1) or []
                except Exception:
                    rows = []
                for r in rows:
                    if not isinstance(r, dict):
                        continue
                    url = (r.get("url") or "").strip()
                    title = _clean_title((r.get("title") or "").strip())
                    body = (r.get("content") or "").strip()
                    if r.get("error"):
                        continue
                    if not title or not _baidu_accept(url, body, allowed=allow_list):
                        continue
                    if not _looks_ai(title, body):
                        continue
                    key = url.lower().rstrip("/")
                    if key in seen:
                        continue
                    seen.add(key)
                    out.append(
                        {
                            "title": title,
                            "url": url,
                            "summary": (r.get("description") or "").strip()[:400],
                            # 正文留给摘要环节复用，避免重复抓取
                            "_body": body[:6000],
                            "published": "",
                            "source": "百度搜索",
                            "heat": 0,
                        }
                    )
        except Exception as e:  # noqa: BLE001
            logger.warning("baidu 部分查询超时/失败: %s", e)
    finally:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            ex.shutdown(wait=False)
    return out


def fetch_deep_search_ai(
    *, limit: int = 24, allow_baidu_hosts: Optional[List[str]] = None
) -> List[Dict[str, Any]]:
    """深度搜索聚合入口：Tavily + DeepSeek + 百度 并行，Tavily/DeepSeek 优先。"""
    tv: List[Dict[str, Any]] = []
    ds: List[Dict[str, Any]] = []
    bd: List[Dict[str, Any]] = []
    ex = ThreadPoolExecutor(max_workers=3)
    try:
        futs = {
            ex.submit(fetch_tavily_ai): "tv",
            ex.submit(fetch_deepseek_ai): "ds",
            ex.submit(fetch_baidu_ai, allow_list=allow_baidu_hosts): "bd",
        }
        try:
            for fut in as_completed(futs, timeout=80):
                try:
                    got = fut.result(timeout=1) or []
                except Exception:
                    got = []
                tag = futs[fut]
                if tag == "tv":
                    tv = got
                elif tag == "ds":
                    ds = got
                else:
                    bd = got
        except Exception as e:  # noqa: BLE001
            logger.warning("深度搜索部分信源超时: %s", e)
    finally:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            ex.shutdown(wait=False)

    # Tavily → DeepSeek → 百度（检索质量与中文一手互补）
    merged = tv + ds + bd
    out: List[Dict[str, Any]] = []
    seen: set = set()
    for it in merged:
        key = (it.get("url") or "").lower().rstrip("/")
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(it)
        if len(out) >= limit:
            break
    logger.info(
        "深度搜索聚合：Tavily %s / DeepSeek %s / 百度 %s → 去重后 %s 条",
        len(tv),
        len(ds),
        len(bd),
        len(out),
    )
    return out
