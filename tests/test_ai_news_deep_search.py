# -*- coding: utf-8 -*-
"""``tools/ai_news_search.py`` 与 ``tools/ai_news_summary.py`` 的回归测试。

这两个模块是 2026-10-12「今日 AI 动态」改版的核心：
信源从 Hacker News 换成**深度搜索**（Tavily + 百度），并为每条生成 150 字总结。

重点守住的是**踩过的具体坑**，而非泛泛的接口存在性：
- Tavily 必须带 `topic="news"`（否则返回无日期的常青页，不是「今日动态」）
- 百度结果里广告跳转占比极高，必须严格过滤
- 摘要必须在句子边界收尾，不能截出半句话
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


# --------------------------------------------------------------------------- #
# ai_news_search
# --------------------------------------------------------------------------- #
def test_usable_url_rejects_baidu_ad_redirect():
    """百度广告跳转链接必须被拒（实测 5 条里 3 条是这种）。"""
    from tools.ai_news_search import _usable_url

    assert not _usable_url(
        "https://www.baidu.com/baidu.php?url=K00000K3Zd4fCW_uEW54ClMilnwos"
    )
    assert not _usable_url("http://www.baidu.com/link?url=abc123")
    assert not _usable_url("https://wappass.baidu.com/static/captcha/index.html")


def test_usable_url_accepts_real_article():
    from tools.ai_news_search import _usable_url

    assert _usable_url("https://www.qbitai.com/2026/10/502585.html")
    assert _usable_url("https://news.pedaily.cn/202610/569986.shtml")
    # 非 http(s)
    assert not _usable_url("ftp://x.com/a")
    assert not _usable_url("")


def test_usable_url_rejects_non_article_paths():
    """搜索页 / 标签页 / 首页不是文章。"""
    from tools.ai_news_search import _usable_url

    assert not _usable_url("https://www.example.com/search?q=ai")
    assert not _usable_url("https://www.example.com/tag/ai")
    assert not _usable_url("https://www.example.com/download")


def test_baidu_accept_rejects_empty_body():
    """百度结果 content 为 `(empty page)` 的一律不要。"""
    from tools.ai_news_search import _baidu_accept

    assert not _baidu_accept(
        "https://www.example.com/a", "(empty page)"
    )
    assert not _baidu_accept("https://www.example.com/a", "")
    assert not _baidu_accept("https://www.example.com/a", "太短")


def test_baidu_accept_rejects_fetch_errors():
    from tools.ai_news_search import _baidu_accept

    body = "x" * 300
    assert not _baidu_accept("https://a.com/x", "HTTP Error: 403")
    assert not _baidu_accept("https://a.com/x", "Request timed out")
    assert not _baidu_accept("https://a.com/x", "Error fetching content: xxx")


def test_baidu_accept_deny_host():
    """电商/汽车等广告落地页要拒。"""
    from tools.ai_news_search import _baidu_accept

    body = "这是一段足够长的中文正文内容。" * 20
    assert not _baidu_accept("https://www.taobao.com/item/1", body)
    assert not _baidu_accept("https://www.autohome.com.cn/news/1", body)


def test_baidu_accept_allow_list_is_enforced():
    """给了白名单就只放白名单内的域名。"""
    from tools.ai_news_search import _baidu_accept

    body = "这是一段足够长的中文正文内容，用于通过长度闸门。" * 10
    assert _baidu_accept("https://www.qbitai.com/2026/10/1.html", body, allowed=["qbitai.com"])
    assert not _baidu_accept(
        "https://unknown-site.xyz/a", body, allowed=["qbitai.com"]
    )


def test_baidu_accept_baike_allowed_despite_deny_host():
    """baike.baidu.com 在 deny 段里但应被单独放行。"""
    from tools.ai_news_search import _baidu_accept

    body = "人工智能（Artificial Intelligence）是研究、开发用于模拟。" * 10
    assert _baidu_accept("https://baike.baidu.com/item/人工智能", body)


def test_tavily_uses_news_topic():
    """⚠️ 核心回归：必须传 topic='news'。

    实测对比（2026-10-12）：
      topic=None  → 全部是无日期的常青页（「什么是 LLM」「大模型列表」「维基百科」）
      topic=news  → 带 published_date 的真实新闻（当天/近几天）
    这条一旦被改回默认，首页动态会立刻退化成「AI 百科合集」。
    """
    import inspect

    from tools import ai_news_search

    src = inspect.getsource(ai_news_search.fetch_tavily_ai)
    assert 'topic="news"' in src, "fetch_tavily_ai 必须显式传 topic='news'"


def test_queries_are_news_shaped():
    """检索词要含新闻式措辞；纯静态提问会捞回百科页。"""
    from tools.ai_news_search import DEEP_SEARCH_QUERIES

    joined = " ".join(DEEP_SEARCH_QUERIES)
    assert DEEP_SEARCH_QUERIES, "检索词不能为空"
    assert any(k in joined for k in ("最新", "发布", "新规", "融资", "更新")), (
        "检索词应包含新闻式措辞（最新/发布/新规/融资/更新）"
    )


def test_tavily_extracts_published_date():
    """tavily_util 必须把 published_date 透传出来（供新鲜度过滤）。"""
    import inspect

    from vendor.cosight.cosight_app.common import tavily_util

    src = inspect.getsource(tavily_util.tavily_search)
    assert "published_date" in src


def test_deep_search_ai_is_importable_and_callable():
    from tools.ai_news_search import fetch_deep_search_ai

    assert callable(fetch_deep_search_ai)


# --------------------------------------------------------------------------- #
# _clean_title：Tavily/百度返回的标题带站点后缀，展示在首页很脏
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "raw,want",
    [
        (
            "Automation Anywhere 同意收购对话式 AI 公司 Boost.ai – Unite.AI",
            "Automation Anywhere 同意收购对话式 AI 公司 Boost.ai",
        ),
        ("大模型长假静悄悄_投资界", "大模型长假静悄悄"),
        (
            "OpenAI全面上线GPT-6，AI大模型竞赛正式进入“赚钱能力”大考_投资者网_媒体广场_财经_证券之星",
            "OpenAI全面上线GPT-6，AI大模型竞赛正式进入“赚钱能力”大考",
        ),
        (
            "智眸可信GEO12日上线 湖南日报社携手三六零集团共建AI可信传播体系 - 要闻 - 湖南在线 - 华声在线",
            "智眸可信GEO12日上线 湖南日报社携手三六零集团共建AI可信传播体系",
        ),
        (
            "白线日报｜NVIDIA 洽购 Reflection AI，AI 债务融资较峰值下降 80% - 吴说区块链",
            "白线日报｜NVIDIA 洽购 Reflection AI，AI 债务融资较峰值下降 80%",
        ),
        (
            "英伟达正洽谈收购Reflection AI|美国|开发商|融资|交易|估值_手机新浪网",
            "英伟达正洽谈收购Reflection AI",
        ),
        (
            "英伟达洽谈收购Reflection AI，已投资8亿美元，后者估值达250亿美元_新浪财经_新浪网",
            "英伟达洽谈收购Reflection AI，已投资8亿美元，后者估值达250亿美元",
        ),
        ("可灵AI上市，最新进展！-电子工程专辑", "可灵AI上市，最新进展！"),
        (
            "人工智能监管：全球态势一览（截至2026年10月5日） — ActuIA",
            "人工智能监管：全球态势一览（截至2026年10月5日）",
        ),
        ("美中欧走不同路线 AI监管政策分歧加深 | 大紀元", "美中欧走不同路线 AI监管政策分歧加深"),
        (
            "全链条治理视角下韩国AI法治建设新进展与启示|人工智能|韩国人工智能行动计划|人工智能基本法",
            "全链条治理视角下韩国AI法治建设新进展与启示",
        ),
    ],
)
def test_clean_title_strips_site_suffix(raw, want):
    from tools.ai_news_search import _clean_title

    assert _clean_title(raw) == want


@pytest.mark.parametrize(
    "title",
    [
        "华为睿影 Z10 模块相机更多技术细节公开：集成红枫等多种传感器，代号“金刚”",
        "小米推出米家扫拖机器人 7 Max：50℃ 热水喷淋定点拖地，4999 元起",
        "马斯克回应“中国分马”：14 亿人里肯定有像我的，想请他一起上台跳舞",
        "DeepSeek Bot来了！民间版，DSH装个插件就能用",
    ],
)
def test_clean_title_keeps_normal_titles(title):
    """没有站点后缀的正常标题必须原样保留（含正文里的连字符/｜）。"""
    from tools.ai_news_search import _clean_title

    assert _clean_title(title) == title


def test_clean_title_preserves_hyphen_in_body():
    """⚠️ 实测坑：split 后 rejoin 会把「GPT-6」拼成「GPT - 6」。"""
    from tools.ai_news_search import _clean_title

    out = _clean_title(
        "OpenAI全面上线GPT-6，AI大模型竞赛正式进入“赚钱能力”大考_证券之星"
    )
    assert "GPT-6" in out, f"连字符被破坏：{out}"


# --------------------------------------------------------------------------- #
# ai_news_summary
# --------------------------------------------------------------------------- #
def test_summary_targets_about_150_chars():
    from tools.ai_news_summary import SUMMARY_CHARS, SUMMARY_MAX, SUMMARY_MIN

    assert SUMMARY_CHARS == 150
    assert SUMMARY_MIN < SUMMARY_CHARS < SUMMARY_MAX


def test_trim_to_sentence_keeps_full_short_text():
    from tools.ai_news_summary import _trim_to_sentence

    s = "这是一句完整的话。"
    assert _trim_to_sentence(s, 200) == s


def test_trim_to_sentence_cuts_at_sentence_boundary():
    """⚠️ 核心回归：超长时不能在句子中间截断。

    实测反例：模型写了 250 字，`[:200]` 截出「…传其正筹集800亿至1000亿」，
    句子没说完。正确行为是回退到最近的句末标点。

    ⚠️ 反向坑（2026-10-12）：最初门槛写成 `cut >= SUMMARY_MIN - 40`（=70），
    「第一句话讲清楚了核心事实。」这种 13 字合法收尾被判不合格 →
    白白退化成硬截。本条用例就是为了钉死这个回归。
    """
    from tools.ai_news_summary import _trim_to_sentence

    # 第 13 字就有句号，之后还有 350 字无句号 → 必须收在 13 字的句号处
    # （注意：总长必须 > n，否则函数会直接原样返回，测不到截断逻辑）
    s = "第一句话讲清楚了核心事实。" + "后续补充内容" * 60
    assert len(s) > 200, "用例前提：构造的文本必须超过上限"
    out = _trim_to_sentence(s, 200)
    assert len(out) <= 200
    assert out.endswith("。"), f"应在句末收尾，实际结尾：{out[-20:]}"
    assert out == "第一句话讲清楚了核心事实。", f"应回退到最早合法句末，实际：{out}"


def test_trim_to_sentence_falls_back_to_comma():
    """整段无句末标点时退到逗号/顿号收尾（总比断在词中间好）。"""
    from tools.ai_news_summary import _trim_to_sentence

    # 前 200 字里没有任何句末标点，但有逗号
    s = "很长的一段话" * 10 + "，" + "没有句号的补充内容" * 20
    out = _trim_to_sentence(s, 200)
    assert len(out) <= 200
    assert out.endswith("，"), f"应退到逗号收尾，实际结尾：{out[-10:]}"


def test_trim_to_sentence_hard_cuts_when_no_punctuation():
    """真·无标点的极端情况（如长串英文/数字）才用省略号硬截。"""
    from tools.ai_news_summary import _trim_to_sentence

    s = "abcdefghij" * 40  # 400 字符，零标点
    out = _trim_to_sentence(s, 200)
    assert len(out) <= 200
    assert out.endswith("…"), f"应硬截补省略号，实际结尾：{out[-10:]}"


def test_trim_to_sentence_never_exceeds_limit():
    from tools.ai_news_summary import _trim_to_sentence

    for n in (50, 150, 200):
        out = _trim_to_sentence("中文内容测试。" * 100, n)
        assert len(out) <= n, f"n={n} 时超出：{len(out)}"


def test_denav_strips_heavy_nav_prefix():
    """⚠️ 核心回归：重导航页的正文前缀会挤占 LLM 预算。

    实测：IT之家正文开头 ~250 字是「首页/IT圈/最会买/设置/…」，
    模型只看到导航 + 一句导语，写出 63~72 字的「一句话摘要」。
    `_denav` 要剥到稿件头（日期 + 来源/作者/评论）之后。
    """
    from tools.ai_news_summary import _denav

    body = (
        "标题 - IT之家\n首页\nIT圈\n最会买\n设置\n日夜间\n随系统\n浅色\n深色\n"
        "投稿\n订阅\nRSS订阅\n收藏IT之家\n软媒应用\nApp客户端\n要知App\n软媒魔方\n"
        "业界\n手机\n电脑\n测评\n视频\nAI\n苹果\niPhone\n鸿蒙\n软件\n智车\n数码\n"
        "2026/10/12 10:38:20\n来源：\nIT之家\n作者：\n归泷\n责编：\n归泷\n评论：\n"
        + "这是真正的正文内容，讲清楚了核心事实与关键数据。" * 12
    )
    out = _denav(body)
    assert "首页" not in out[:40], f"导航未被剥掉：{out[:40]}"
    assert out.startswith("这是真正的正文内容"), f"正文起点不对：{out[:30]}"
    assert len(out) < len(body)


def test_denav_keeps_normal_article():
    """正常文章（无导航块）不能被误剥。"""
    from tools.ai_news_summary import _denav

    body = "人工智能产业发展迅速。" * 60
    assert _denav(body) == body


def test_denav_ignores_short_body():
    from tools.ai_news_summary import _denav

    short = "太短的正文，不做处理。"
    assert _denav(short) == short


# --------------------------------------------------- 第二层噪声：编辑摘要块 / 栏目头
# ⚠️ 2026-10-12 线上实测两条真实失败（「今日 AI 动态」正文开头串进了版面元素）：
#   ① 投资界 pedaily.cn：剥完稿件头后还剩「· 微信公众号…/袁心玥/投资人解读/· 要点…/总结：…」，
#      模型把编辑摘要当成正文，写出「02 模型更新静悄悄…」（栏目序号+小标题）。
#   ② 21经济网 21jingji.com：剥完稿件头后开头是「霞光AI实验室×2 / 核心变化：…」，
#      模型从第一个小标题开始总结，丢掉导语。
# 下面两条用**真实正文结构**做回归，确保 `_strip_leading_noise` 一直有效。

def test_denav_strips_pedaily_editorial_digest_block():
    """投资界：稿件头之后是编辑摘要块，必须剥到真正的开篇句。"""
    from tools.ai_news_summary import _denav

    body = (
        "清科集团\n清科控股\n清科研究中心\n清科母基金\n新芽\n首页\n产业\nai\n正文\n"
        "大模型长假静悄悄\n"
        "今年十一假期，国内大模型厂商未推出新旗舰模型，一反此前长假扎堆上新的惯例。\n"
        "2026-10-09 17:49\n"
        "·\n微信公众号：字母榜\n袁心玥\n袁心玥\n投资人解读\n"
        "· 国内大模型厂商十一假期未扎堆发布旗舰模型，DeepSeek等厂商转向国产算力适配。\n"
        "· 海外模型迭代未停，国内模型若延迟迭代恐拉大技术差距。\n"
        "总结：国内大模型行业竞争重心向算力、工具链及商业化偏移，需关注节后落地节奏。\n"
        "这个十一，国内的大模型似乎也放了个长假。\n"
        + "DeepSeek、智谱、月之暗面等几家厂商难得集体安静了下来。" * 10
    )
    out = _denav(body)
    assert out.startswith("这个十一"), f"正文起点不对：{out[:40]}"
    assert "投资人解读" not in out[:80], f"摘要块未被剥掉：{out[:80]}"
    assert "微信公众号" not in out[:80], f"公众号行未被剥掉：{out[:80]}"
    assert "总结：" not in out[:80], f"自动摘要行未被剥掉：{out[:80]}"


def test_denav_strips_21jingji_section_head():
    """21经济网：稿件头之后是重复署名 + 栏目小标题，必须剥掉。"""
    from tools.ai_news_summary import _denav

    body = (
        "5亿美元砸向Manus；黄仁勋批AI末日论是胡扯 丨 AI周报 - 21经济网\n"
        "21财经APP\n南财号\n数字报\n首页\n宏观\n公司\n金融\n证券\n全球\n观点\n汽车\n"
        "首页\n全球\n正文\n"
        "5亿美元砸向Manus；黄仁勋批AI末日论是胡扯 丨 AI周报\n"
        "2026年10月09日 15:07\n"
        "霞光AI实验室\n霞光AI实验室\n"
        "核心变化：产品范式与行业叙事双升级\n"
        "马斯克宣布 SpaceXAI 更名为 SpaceXSI\n"
        "马斯克在 X 平台表示，“超级智能（SI）” 比 “AI” 更准确。\n"
        + "头部玩家主动从“人工智能”向“超级智能”叙事切换，为下一阶段投入铺路。" * 10
    )
    out = _denav(body)
    assert out.startswith("马斯克宣布"), f"正文起点不对：{out[:40]}"
    assert "霞光AI实验室" not in out[:60], f"重复署名未被剥掉：{out[:60]}"
    assert "核心变化" not in out[:60], f"栏目小标题未被剥掉：{out[:60]}"


def test_strip_leading_noise_keeps_body_when_too_short():
    """剥完噪声只剩很少正文时，必须原样返回（宁可不清理也不能吃掉正文）。"""
    from tools.ai_news_summary import _strip_leading_noise

    body = "首页\n公司\n金融\n正文\n短。" 
    assert _strip_leading_noise(body) == body


def test_strip_leading_noise_keeps_plain_article():
    """普通文章开头没有噪声行 → 原样返回。"""
    from tools.ai_news_summary import _strip_leading_noise

    body = "人工智能产业发展迅速。" * 40
    assert _strip_leading_noise(body) == body


def test_is_noise_line_classification():
    """噪声行判定：栏目/摘要/重复/名号 → True；真正文 → False。"""
    from tools.ai_news_summary import _is_noise_line

    seen: set = set()
    for noise in ("投资人解读", "核心变化：产品范式升级", "总结：这是一段自动摘要内容",
                  "· 要点一", "正文", "袁心玥", "霞光AI实验室"):
        assert _is_noise_line(noise, seen=seen) is True, f"应判为噪声：{noise}"
    for prose in ("这个十一，国内的大模型似乎也放了个长假。",
                  "马斯克在 X 平台表示，超级智能比 AI 更准确。",
                  "这是一段明显超过二十八个字符的正式正文内容，描述事实与数据。"):
        assert _is_noise_line(prose, seen=seen) is False, f"不应判为噪声：{prose}"
    # 重复出现的短行 → 第二次判定为噪声（用 seen 里的内容再问一次）
    assert _is_noise_line("袁心玥", seen=seen) is True


def test_normalize_summary_strips_prefix():
    from tools.ai_news_summary import _normalize_summary

    assert _normalize_summary("总结：这是一段内容") == "这是一段内容"
    assert _normalize_summary("摘要: 内容在这里") == "内容在这里"
    assert _normalize_summary("本文：正文") == "正文"
    # 引号包裹要去掉
    assert _normalize_summary("“被引号包住的内容”") == "被引号包住的内容"


def test_fallback_summary_truncates():
    from tools.ai_news_summary import SUMMARY_CHARS, _fallback_summary

    s = "原摘要内容" * 60
    out = _fallback_summary(s)
    assert len(out) <= SUMMARY_CHARS + 1  # +1 是省略号
    assert out.endswith("…")
    # 短内容原样返回
    assert _fallback_summary("很短") == "很短"
    assert _fallback_summary("") == ""


def test_summarize_articles_handles_empty():
    from tools.ai_news_summary import summarize_articles

    assert summarize_articles([]) == []


def test_retry_judges_on_trimmed_length_not_raw():
    """⚠️ 核心回归：重试必须看**截断后**的长度，而不是模型原始输出。

    实测（2026-10-12）：模型输出 216 字，但整段只有一个「。」在第 71 字，
    `_trim_to_sentence` 截完只剩 72 字 —— 原始长度达标、可交付长度不达标。
    若按原始长度判断（`len(out) < RETRY_BELOW`）就不会重试，用户看到 72 字。
    """
    import inspect

    from tools import ai_news_summary

    src = inspect.getsource(ai_news_summary._one_summary)
    assert "_trim_to_sentence(out" in src, "应先截断再判长度"
    assert "len(trimmed) < RETRY_BELOW" in src, "重试门槛必须基于 trimmed"


def test_prompt_demands_short_sentences():
    """提示词必须明确要求分句，否则模型爱写「逗号串到底」的长句。"""
    from tools.ai_news_summary import _RETRY_SYS_PROMPT, _SYS_PROMPT

    for p in (_SYS_PROMPT, _RETRY_SYS_PROMPT):
        assert "短句" in p, f"提示词未要求写短句：{p[:60]}"
        assert "。" in p


# --------------------------------------------------------------------------- #
# 集成：ai_news_today 已切到深度搜索
# --------------------------------------------------------------------------- #
def test_hn_is_no_longer_the_default_source():
    """Hacker News 不应再出现在 build_today_digest 的默认信源里。"""
    import inspect

    from tools import ai_news_today

    src = inspect.getsource(ai_news_today.build_today_digest)
    assert "fetch_deep_search_ai" in src, "应改用深度搜索信源"
    assert "fetch_hn_ai" not in src, "Hacker News 不应再挂在默认链路上"


def test_foreground_path_has_no_summary():
    """页面同步路径必须关掉摘要（否则阻塞首屏）。"""
    import inspect

    from tools import ai_news_daily

    sig = inspect.signature(ai_news_daily.fetch_latest)
    assert sig.parameters["with_summary"].default is False, (
        "fetch_latest 的 with_summary 默认必须为 False（同步路径要快）"
    )


def test_background_refresh_enables_summary():
    """后台刷新路径必须显式开启摘要。"""
    import inspect

    from services import ai_wiki_browse

    src = inspect.getsource(ai_wiki_browse._kick_background_refresh)
    assert "with_summary=True" in src, "后台刷新应生成 150 字总结"


def test_sync_network_path_does_not_enable_summary():
    """短超时同步拉网（18s）不能开摘要。"""
    import inspect

    from services import ai_wiki_browse

    src = inspect.getsource(ai_wiki_browse._fetch_daily_news_network)
    assert "with_summary=True" not in src
