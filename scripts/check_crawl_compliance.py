# -*- coding: utf-8 -*-
"""出站抓取合规常态化巡检：把「所有抓取目标能否通过 robots 校验」变成可复跑的检查。

背景
----
`docs/crawl_compliance_audit.md` 的 P2-3 建议：把 robots 校验纳入常态化检查，
避免「今天合规、明天有人顺手加个源又违规」的静默回退。

本脚本做三件事：
  1. **静态发现**：扫描 `tools/` `services/` `scripts/` `core/` 里的出站 URL 字面量，
     以及 `AI_KB_SOURCES` / `_CN_FEEDS` 这类**运行时信源清单**，汇成待检清单。
  2. **运行时校验**：逐个过 `core.crawl_robots.robots_allows()`（全项目唯一实现）。
  3. **差集报告**：与 `docs/crawl_compliance_audit.md` 里已登记的豁免/白名单比对，
     产出「新增未登记源」提醒 —— 这是防止绕过审计的关键。

用法:
    python scripts/check_crawl_compliance.py            # 全量巡检
    python scripts/check_crawl_compliance.py --offline  # 只做静态发现，不联网
    python scripts/check_crawl_compliance.py --json     # 机器可读输出

退出码:
    0 = 全部通过
    1 = 存在被 robots 拒绝的源（**必须处理**）
    2 = 存在新增但未登记的源（**需人工确认后补进审计文档**）

注意
----
本脚本**只读**，不修改任何文件，也不发起业务抓取 —— 只请求各站 robots.txt。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Set, Tuple
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# 扫描范围：所有可能发起出站请求的代码目录
SCAN_DIRS = ("tools", "services", "core", "scripts")

# 已登记的合规源（host 级）—— 与 docs/crawl_compliance_audit.md §2.1 保持同步。
# 新增源若不在其中，脚本会提示「需补进审计文档」，但**不判为失败**。
REGISTERED_HOSTS: Set[str] = {
    "api.github.com",
    "raw.githubusercontent.com",
    "cdn.jsdelivr.net",
    "huggingface.co",
    "export.arxiv.org",
    "api.openalex.org",
    "hn.algolia.com",
    "digital-strategy.ec.europa.eu",
    "deepmind.google",
    "research.google",
    "bair.berkeley.edu",
    "www.qbitai.com",
    "www.ithome.com",
    "www.infoq.cn",
    "www.tmtpost.com",
    "www.jiqizhixin.com",
    "www.people.com.cn",
    # 2026-10-14 巡检补登记（robots 实跑均 allowed，此前漏登记）：
    "aiera.com.cn",       # 新智元 RSS（tools/ai_news_today.py _CN_FEEDS）
    "api.apify.com",      # 可选公众号抓取（services/wiki_subscriptions.py，需 APIFY_TOKEN）
}

# 允许的例外：robots.txt 拒绝整站，但**站点官方文档明确要求程序使用该端点**。
# 每条例外都必须能指向官方依据，且**精确到路径**，不做 host 级放行。
#
# export.arxiv.org：该子域 robots.txt 为 `User-agent: * / Disallow: /`，
# 但 arXiv 官方 API 文档（https://info.arxiv.org/help/api/basics.html）明确写道
# 「API calls are made via an HTTP GET or POST requests to an appropriate url.
#   For example, the url http://export.arxiv.org/api/query?search_query=all:electron」
# —— 即 **API 端点本身就是官方为程序访问而设**，robots 的 Disallow 针对的是
# 该子域上的网页浏览路径，不针对官方 API。属「明示授权优于默认拒绝」。
DOCUMENTED_EXCEPTIONS: List[Dict[str, str]] = [
    {
        "host": "export.arxiv.org",
        "path_prefix": "/api/",
        "basis": "arXiv 官方 API 文档明示 export.arxiv.org/api/query 供程序调用"
                 "（info.arxiv.org/help/api/basics.html）",
    },
]

# host -> 真实抓取路径。用于静态发现只拿到 host 时，按实际端点判定（更准确）。
_REAL_FETCH_PATHS: Dict[str, str] = {
    "export.arxiv.org": "/api/query?search_query=cat:cs.AI",
    "api.openalex.org": "/works",
    "digital-strategy.ec.europa.eu": "/en/news",
    "hn.algolia.com": "/api/v1/search_by_date",
    "api.apify.com": "/v2/acts/scrapewise~wechat-articles/run-sync-get-dataset-items",
}

# 明确不需要抓取许可的 host（自己的服务 / 本地地址 / 占位符）
LOCAL_HOSTS: Set[str] = {"127.0.0.1", "localhost", "0.0.0.0"}

# 非抓取目标的 host：XML 命名空间、字体/静态资源 CDN、包索引、占位符、IP 直连
NON_CRAWL_HOSTS: Set[str] = {
    # XML / RDF 命名空间（出现在解析逻辑里，不是请求目标）
    "www.w3.org",
    "schemas.openxmlformats.org",
    "purl.org",
    "doi.org",
    # 前端静态资源 CDN（由浏览器加载，不由后端抓取）
    "fonts.googleapis.com",
    "fonts.gstatic.com",
    # 包索引 / 镜像（构建期工具，非运行时抓取）
    "pypi.tuna.tsinghua.edu.cn",
    "mirrors.aliyun.com",
    # 示例 / 占位
    "example.com",
    "host:port",
    "server:5100",
    "x.x.x.x:5100",
    "x",
    "0.0.0.1",
    # 模型 / 翻译 API（走各自 SDK 与密钥，不属 robots 管辖的公开内容抓取）
    "api.moonshot.cn",
    "api.qianwenaiapi.com",
    "maas.qianwenaiapi.com",
    "translate.googleapis.com",
    "api.mymemory.translated.net",
    # 源站只作链接跳转，实际抓取走 GitHub raw/CDN
    "github.com",
    "github",
    "news.ycombinator.com",
    "ghproxy.net",
    "fastly.jsdelivr.net",
    "wiki.dwj601.cn",
}

# 明确拒绝的 host（历史上判定为不可用/违规，出现即为回归）
DENY_HOSTS: Set[str] = {
    "aizhijia.net",  # 2026-10-12 实测：域名已被色情站占用，内容违规
}

_URL_RE = re.compile(r"https?://[a-zA-Z0-9._~:/?#@!$&'()*+,;=%-]+")


def _is_relevant(host: str) -> bool:
    """该 host 是否属于「需要 robots 校验的公开内容抓取目标」。"""
    if not host:
        return False
    # 带端口的一律是本地/内网服务，不抓
    if ":" in host:
        return False
    # IP 直连（本地或自有服务器）
    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", host):
        return False
    if host in LOCAL_HOSTS or host in NON_CRAWL_HOSTS:
        return False
    # 非域名形态（占位符、裸词）
    if "." not in host:
        return False
    return True


def _iter_source_files() -> List[Path]:
    out: List[Path] = []
    for d in SCAN_DIRS:
        base = ROOT / d
        if not base.is_dir():
            continue
        out.extend(sorted(base.rglob("*.py")))
    return out


def collect_static_urls() -> Dict[str, List[str]]:
    """扫描代码里的 URL 字面量。返回 {host: [文件:行 出处]}。"""
    found: Dict[str, List[str]] = {}
    for fp in _iter_source_files():
        try:
            text = fp.read_text(encoding="utf-8", errors="replace")
        except Exception:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.lstrip()
            # 跳过注释行：注释里的 URL 往往是「已移除」的历史说明，不是活跃抓取目标
            if stripped.startswith("#"):
                continue
            for m in _URL_RE.finditer(line):
                url = m.group(0).rstrip("\\'\"),;")
                host = (urlparse(url).netloc or "").lower()
                if not host:
                    continue
                rel = f"{fp.relative_to(ROOT)}:{lineno}"
                found.setdefault(host, [])
                if rel not in found[host]:
                    found[host].append(rel)
    return found


def _strip_comments(text: str) -> str:
    """去掉 Python 注释，避免把「已移除的历史说明」当成活跃抓取目标。

    ⚠️ 这是本脚本的关键正确性保证：审计文档的整改说明里会反复提到被移除的
    URL（如 `infoq.cn/feed`），若不去注释，巡检会常年报假阳性，最终被无视。
    """
    out: List[str] = []
    for line in text.splitlines():
        # 逐行处理：先去行尾 `#` 注释（粗略但对 URL 场景足够 —— URL 里不含裸 `#`
        # 之外的内容；`#` 在 URL 中只作 fragment，本项目未用 fragment 抓取）
        m = re.search(r"(?<![\"']) #(?![!{])", line)
        if m:
            line = line[: m.start()]
        elif line.lstrip().startswith("#"):
            line = ""
        out.append(line)
    return "\n".join(out)


def collect_runtime_sources() -> List[Dict[str, str]]:
    """从运行时信源清单里取出实际的抓取目标（比静态扫描更权威）。"""
    out: List[Dict[str, str]] = []

    # 1) 知识库信源 AI_KB_SOURCES（注意：fetch 是 lambda，直接调用会真抓取，
    #    所以这里只做静态提取，不执行）
    src_file = ROOT / "services" / "ai_kb_monitor.py"
    if src_file.is_file():
        text = _strip_comments(src_file.read_text(encoding="utf-8", errors="replace"))
        block = ""
        if "AI_KB_SOURCES" in text:
            block = text.split("AI_KB_SOURCES", 1)[1]
        for m in _URL_RE.finditer(block):
            url = m.group(0).rstrip("\\'\"),;")
            out.append({"where": "AI_KB_SOURCES", "url": url})

    # 2) 今日动态的中文 RSS 清单 _CN_FEEDS
    today_file = ROOT / "tools" / "ai_news_today.py"
    if today_file.is_file():
        text = _strip_comments(today_file.read_text(encoding="utf-8", errors="replace"))
        if "_CN_FEEDS" in text:
            # ⚠️ 不能用 `split("]", 1)` —— 类型标注 `List[Dict[str, str]]` 里
            # 第一个 `]` 就会截断，导致整块漏扫（曾因此漏掉 IT之家）。
            # 改为从赋值号后取到「行首 `]`」为止。
            after = text.split("_CN_FEEDS", 1)[1]
            m = re.search(r"=\s*\[(.*?)\n\]", after, re.S)
            block = m.group(1) if m else after.split("\n]")[0]
            for mm in _URL_RE.finditer(block):
                url = mm.group(0).rstrip("\\'\"),;")
                out.append({"where": "_CN_FEEDS", "url": url})

    # 去重
    seen: Set[Tuple[str, str]] = set()
    uniq: List[Dict[str, str]] = []
    for item in out:
        key = (item["where"], item["url"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(item)
    return uniq


def _exception_for(host: str, path: str) -> Dict[str, str] | None:
    """若该 host+path 命中已登记例外，返回例外记录。"""
    for ex in DOCUMENTED_EXCEPTIONS:
        if ex["host"] == host and path.startswith(ex["path_prefix"]):
            return ex
    return None


def check_hosts(targets: List[Tuple[str, str]]) -> List[Dict[str, Any]]:
    """逐个校验 (host, path)。path 用真实抓取路径，比 host 根路径更准确。

    同时受「已登记例外」豁免 —— 例外必须精确到路径前缀，且带官方依据。
    """
    from core.crawl_robots import robots_allows

    results: List[Dict[str, Any]] = []
    for host, path in sorted(set(targets)):
        if host in LOCAL_HOSTS:
            results.append({"host": host, "path": path, "allowed": True,
                            "reason": "本地地址，跳过", "exempt": False})
            continue
        if host in DENY_HOSTS:
            results.append({"host": host, "path": path, "allowed": False,
                            "reason": "在明确拒绝名单（内容违规/已判定不可用）",
                            "exempt": False})
            continue

        url = f"https://{host}{path}"
        try:
            allowed, reason = robots_allows(url)
        except Exception as e:  # noqa: BLE001
            allowed, reason = False, f"校验异常: {e}"

        exempt = False
        if not allowed:
            ex = _exception_for(host, path)
            if ex:
                allowed, exempt = True, True
                reason = f"已登记例外 —— {ex['basis']}"

        results.append({"host": host, "path": path, "allowed": bool(allowed),
                        "reason": reason, "exempt": exempt})
    return results


def main() -> int:
    ap = argparse.ArgumentParser(description="出站抓取合规巡检")
    ap.add_argument("--offline", action="store_true", help="只做静态发现，不联网校验")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args()

    print("=" * 62)
    print("出站抓取合规巡检  docs/crawl_compliance_audit.md §4 P2-3")
    print("=" * 62)

    static = collect_static_urls()
    runtime = collect_runtime_sources()

    # 优先用运行时信源的真实 (host, path)；静态发现的只取 host 根路径兜底。
    targets: List[Tuple[str, str]] = []
    runtime_hosts: Set[str] = set()
    for r in runtime:
        p = urlparse(r["url"])
        h = (p.netloc or "").lower()
        if not _is_relevant(h):
            continue
        runtime_hosts.add(h)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query
        targets.append((h, path))

    static_hosts = {h for h in static if _is_relevant(h)}
    covered = {h for h, _ in targets}
    for h in sorted(static_hosts - covered):
        targets.append((h, "/"))

    # 用真实抓取路径覆盖「静态发现只给根路径」的粗粒度条目：
    # 例：export.arxiv.org 实际抓的是 /api/query?...，而 host 根路径会被
    # 该子域的 `Disallow: /` 拦住 —— 必须以真实路径判定才准确。
    for h, real_path in _REAL_FETCH_PATHS.items():
        targets = [(hh, pp) for hh, pp in targets if hh != h]
        targets.append((h, real_path))

    all_hosts = sorted({h for h, _ in targets})
    skipped = sorted(h for h in (set(static.keys()) | runtime_hosts)
                     if h and not _is_relevant(h))

    print(f"\n[1] 静态发现：{len(all_hosts)} 个需校验 host"
          f"（扫描 {len(_iter_source_files())} 个 .py，另有 {len(skipped)} 个非抓取 host 已排除）")
    print(f"[2] 运行时信源：{len(runtime)} 条")
    for r in runtime:
        print(f"      · {r['where']:16s} {r['url']}")

    print("\n[3] 已登记状态核对（与审计文档 §2.1 比对）")
    unregistered = [h for h in all_hosts if h not in REGISTERED_HOSTS]
    if unregistered:
        print(f"      ⚠ 未登记 host {len(unregistered)} 个（需人工确认后补进审计文档）：")
        for h in unregistered:
            where = static.get(h, [])[:2]
            print(f"        - {h}   出处 {where}")
    else:
        print("      ✓ 全部 host 均已在审计文档登记")

    if args.offline:
        print("\n[4] --offline：跳过联网 robots 校验")
        if args.json:
            print(json.dumps({
                "hosts": all_hosts,
                "unregistered": unregistered,
                "violations": [],
                "offline": True,
            }, ensure_ascii=False, indent=2))
        return 0

    print("\n[4] robots 运行时校验（按真实抓取路径）")
    results = check_hosts(targets)
    violations = [r for r in results if not r["allowed"]]
    for r in results:
        mark = "✓" if r["allowed"] else "✗"
        tag = " [例外]" if r.get("exempt") else ""
        label = f"{r['host']}{r['path']}"
        print(f"      {mark} {label[:44]:44s}{tag} {r['reason'][:60]}")

    print("\n" + "=" * 62)
    rc = 0
    if violations:
        print(f"✗ {len(violations)} 个目标被 robots 拒绝 —— 必须处理：")
        for r in violations:
            print(f"    · {r['host']}{r['path']}  （{r['reason']}）")
        rc = 1
    if unregistered:
        print(f"⚠ {len(unregistered)} 个 host 未登记进审计文档 —— 请确认后补充")
        rc = max(rc, 2)
    if not violations and not unregistered:
        print("✓ 全部通过：无 robots 违规，无未登记源")

    if args.json:
        print(json.dumps({
            "hosts": all_hosts,
            "unregistered": unregistered,
            "violations": violations,
            "results": results,
            "offline": False,
        }, ensure_ascii=False, indent=2))

    return rc


if __name__ == "__main__":
    sys.exit(main())
