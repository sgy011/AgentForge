"""百度图片爬取：Playwright 浏览器自动化抓取。"""
from __future__ import annotations

import asyncio
import logging
import multiprocessing as mp
import os
import random
import sys
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Set, Tuple
from urllib.parse import quote

logger = logging.getLogger(__name__)

_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)


@dataclass(frozen=True)
class ScrapedImage:
    url: str
    source: str  # e.g. "baidu"


def _ensure_playwright_loop_policy() -> None:
    """
    Windows + uvicorn 常把策略设成 SelectorEventLoop，无法 create_subprocess，
    Playwright 启动 Chromium 会 NotImplementedError。抓取前强制 Proactor。
    不主动 new_event_loop，避免留下未关闭的 loop（ResourceWarning）。
    """
    if sys.platform != "win32":
        return
    try:
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    except Exception:
        pass
    # 若当前线程挂着 Selector loop，清掉引用让 Playwright 自建 Proactor
    try:
        loop = asyncio.get_event_loop_policy().get_event_loop()
    except Exception:
        loop = None
    if loop is None:
        return
    name = type(loop).__name__
    if "Selector" not in name:
        return
    try:
        if not loop.is_closed():
            loop.close()
    except Exception:
        pass
    try:
        asyncio.set_event_loop(None)
    except Exception:
        pass


def _sleep_jitter(base_ms: int, *, jitter_ms: int = 250) -> None:
    base = max(0, int(base_ms))
    j = max(0, int(jitter_ms))
    t = (base + random.randint(0, j)) / 1000.0
    time.sleep(t)


def _baidu_search_url(query: str) -> str:
    return (
        "https://image.baidu.com/search/index?"
        "tn=baiduimage&ipn=r&word=" + quote(query, safe="")
    )


def _harvest_page_urls(page: Any, seen: Set[str], urls: List[ScrapedImage]) -> None:
    candidates = page.evaluate(
        """() => {
          const full = [];
          const thumb = [];
          const imgs = Array.from(document.querySelectorAll('img'));
          for (const im of imgs) {
            const obj = im.getAttribute('data-objurl') || im.getAttribute('data-imgurl') || '';
            if (obj) {
              full.push(obj);
              continue;
            }
            const u = im.getAttribute('data-src') || im.getAttribute('src') || '';
            if (u) thumb.push(u);
          }
          const links = [];
          const as = Array.from(document.querySelectorAll('a'));
          for (const a of as) {
            const u = a.getAttribute('href') || '';
            if (u && (u.startsWith('http://') || u.startsWith('https://'))) links.push(u);
          }
          return { full, thumb, links };
        }"""
    )
    if not isinstance(candidates, dict):
        return
    ordered: list[str] = []
    for key in ("full", "thumb", "links"):
        group = candidates.get(key)
        if isinstance(group, list):
            ordered.extend(group)
    for u in ordered:
        if not isinstance(u, str):
            continue
        t = u.strip()
        if not t or t.startswith("data:"):
            continue
        if not (t.startswith("http://") or t.startswith("https://")):
            continue
        if t in seen:
            continue
        seen.add(t)
        urls.append(ScrapedImage(url=t, source="baidu"))


def _goto_with_retries(
    page: Any,
    url: str,
    *,
    query: str,
    goto_retries: int,
) -> None:
    last_err = None
    for attempt in range(1, goto_retries + 1):
        try:
            page.goto(url, wait_until="domcontentloaded")
            return
        except Exception as exc:
            last_err = exc
            if attempt < goto_retries:
                wait_s = attempt * 2
                logger.warning(
                    "baidu goto attempt %d/%d failed: %s, retrying in %ds",
                    attempt,
                    goto_retries,
                    exc,
                    wait_s,
                )
                time.sleep(wait_s)
            else:
                logger.error(
                    "baidu goto all %d attempts failed for query=%r",
                    goto_retries,
                    query,
                )
                raise last_err


def _scrape_on_page(
    page: Any,
    query: str,
    *,
    count: int,
    max_links: int = 800,
    scroll_rounds: int = 50,
    delay_ms: int = 150,
    goto_retries: int = 3,
) -> List[ScrapedImage]:
    q = (query or "").strip()
    if not q:
        return []
    want = max(1, int(count))
    max_links = max(want, int(max_links))

    urls: List[ScrapedImage] = []
    seen: Set[str] = set()
    search_url = _baidu_search_url(q)

    _goto_with_retries(page, search_url, query=q, goto_retries=goto_retries)
    _harvest_page_urls(page, seen, urls)
    if len(urls) >= want:
        return urls[:max_links]

    fast_rounds = int(scroll_rounds * 0.6)
    for round_idx in range(int(scroll_rounds)):
        if len(urls) >= max_links or len(urls) >= want:
            break
        if round_idx < fast_rounds:
            scroll_dist = 3000
            current_delay = max(50, delay_ms // 2)
        else:
            scroll_dist = 1800
            current_delay = delay_ms

        page.mouse.wheel(0, scroll_dist)
        _sleep_jitter(current_delay, jitter_ms=max(80, delay_ms))
        _harvest_page_urls(page, seen, urls)

    return urls[:max_links]


class BaiduImageScraperSession:
    """复用同一 Chromium 实例，避免每条查询都启动/关闭浏览器。"""

    def __init__(
        self,
        *,
        headless: bool = True,
        timeout_sec: int = 30,
    ) -> None:
        self._headless = headless
        self._timeout_sec = timeout_sec
        self._playwright: Any = None
        self._browser: Any = None
        self._ctx: Any = None
        self._page: Any = None

    def __enter__(self) -> BaiduImageScraperSession:
        try:
            from playwright.sync_api import sync_playwright  # type: ignore
        except Exception as e:
            raise RuntimeError(
                "未安装 Playwright：请执行 pip install playwright && playwright install chromium"
            ) from e

        _ensure_playwright_loop_policy()
        try:
            self._playwright = sync_playwright().start()
        except NotImplementedError as e:
            raise RuntimeError(
                "Playwright 无法在当前 Windows 事件循环中启动浏览器（SelectorEventLoop）。"
                "已尝试切换 Proactor；若仍失败请重启服务或检查 playwright 安装。"
            ) from e
        # 服务器常以 root / 无沙箱命名空间运行，缺这些参数会直接起不来
        launch_args = [
            "--no-sandbox",
            "--disable-dev-shm-usage",
            "--disable-gpu",
        ]
        self._browser = self._playwright.chromium.launch(
            headless=self._headless,
            args=launch_args,
        )
        self._ctx = self._browser.new_context(user_agent=_USER_AGENT)
        self._page = self._ctx.new_page()
        self._page.set_default_timeout(self._timeout_sec * 1000)
        return self

    def scrape(
        self,
        query: str,
        *,
        count: int,
        max_links: int = 800,
        scroll_rounds: int = 50,
        delay_ms: int = 150,
        goto_retries: int = 3,
    ) -> List[ScrapedImage]:
        if self._page is None:
            raise RuntimeError("BaiduImageScraperSession 未启动，请使用 with 语句")
        urls = _scrape_on_page(
            self._page,
            query,
            count=count,
            max_links=max_links,
            scroll_rounds=scroll_rounds,
            delay_ms=delay_ms,
            goto_retries=goto_retries,
        )
        logger.info("baidu scrape query=%r got=%d", (query or "").strip(), len(urls))
        return urls

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        for obj in (self._page, self._ctx, self._browser):
            if obj is None:
                continue
            try:
                obj.close()
            except Exception:
                pass
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
        self._page = None
        self._ctx = None
        self._browser = None
        self._playwright = None


def _scrape_baidu_in_process(
    query: str,
    *,
    count: int,
    max_links: int = 800,
    scroll_rounds: int = 50,
    delay_ms: int = 150,
    timeout_sec: int = 30,
    headless: bool = True,
    goto_retries: int = 3,
) -> List[ScrapedImage]:
    """同进程内抓取（调用方已处理好事件循环策略）。"""
    with BaiduImageScraperSession(headless=headless, timeout_sec=timeout_sec) as session:
        return session.scrape(
            query,
            count=count,
            max_links=max_links,
            scroll_rounds=scroll_rounds,
            delay_ms=delay_ms,
            goto_retries=goto_retries,
        )


def _baidu_scrape_spawn_entry(query: str, options: Dict[str, Any], conn: Any) -> None:
    """独立子进程入口：避开 uvicorn SelectorEventLoop。"""
    try:
        os.environ["BAIDU_SCRAPE_CHILD"] = "1"
        _ensure_playwright_loop_policy()
        items = _scrape_baidu_in_process(query, **options)
        conn.send(("ok", [(i.url, i.source) for i in items]))
    except Exception as e:
        conn.send(("err", f"{type(e).__name__}: {e}"))
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _scrape_baidu_in_subprocess(
    query: str,
    *,
    count: int,
    max_links: int = 800,
    scroll_rounds: int = 50,
    delay_ms: int = 150,
    timeout_sec: int = 30,
    headless: bool = True,
    goto_retries: int = 3,
) -> List[ScrapedImage]:
    options = {
        "count": int(count),
        "max_links": int(max_links),
        "scroll_rounds": int(scroll_rounds),
        "delay_ms": int(delay_ms),
        "timeout_sec": int(timeout_sec),
        "headless": bool(headless),
        "goto_retries": int(goto_retries),
    }
    ctx = mp.get_context("spawn")
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    proc = ctx.Process(
        target=_baidu_scrape_spawn_entry,
        args=(query, options, child_conn),
        name="baidu-image-scrape",
        daemon=True,
    )
    proc.start()
    child_conn.close()
    # 滚动抓取可能较久：timeout_sec * scroll 量级
    join_timeout = max(120, int(timeout_sec) * 6 + int(scroll_rounds) * 2)
    proc.join(timeout=join_timeout)
    if proc.is_alive():
        proc.terminate()
        proc.join(5)
        raise TimeoutError(f"百度图片抓取超时（>{join_timeout}s）")
    if not parent_conn.poll(1):
        raise RuntimeError("百度图片抓取进程无返回（可能未安装 chromium：playwright install chromium）")
    status, payload = parent_conn.recv()
    parent_conn.close()
    if status != "ok":
        raise RuntimeError(str(payload))
    return [ScrapedImage(url=u, source=s) for u, s in payload]


def scrape_baidu_image_urls(
    query: str,
    *,
    count: int,
    max_links: int = 800,
    scroll_rounds: int = 50,
    delay_ms: int = 150,
    timeout_sec: int = 30,
    headless: bool = True,
    goto_retries: int = 3,
) -> List[ScrapedImage]:
    """返回尽量多的图片 URL（未下载）。单次查询会启动并关闭浏览器。"""
    q = (query or "").strip()
    if not q:
        return []

    opts = dict(
        count=count,
        max_links=max_links,
        scroll_rounds=scroll_rounds,
        delay_ms=delay_ms,
        timeout_sec=timeout_sec,
        headless=headless,
        goto_retries=goto_retries,
    )

    # 默认优先进程内（Proactor）；子进程仅作兜底，避免先空等数分钟再 fallback
    force_sub = (os.getenv("BAIDU_SCRAPE_SUBPROCESS") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if force_sub and os.getenv("BAIDU_SCRAPE_CHILD") != "1":
        return _scrape_baidu_in_subprocess(q, **opts)

    _ensure_playwright_loop_policy()
    try:
        return _scrape_baidu_in_process(q, **opts)
    except (NotImplementedError, RuntimeError) as e:
        msg = str(e)
        if (
            isinstance(e, NotImplementedError)
            or "SelectorEventLoop" in msg
            or "无法在当前 Windows 事件循环" in msg
        ):
            logger.warning("in-process Playwright failed (%s), retry via subprocess", e)
            return _scrape_baidu_in_subprocess(q, **opts)
        raise

