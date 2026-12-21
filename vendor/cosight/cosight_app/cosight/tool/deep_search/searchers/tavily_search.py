# Copyright 2025 ZTE Corporation.
# All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

import asyncio
import json
from typing import Optional, List

from lagent.actions.bing_browser import DuckDuckGoSearch
from vendor.cosight.cosight_app.cosight.tool.deep_search.common.entity import SearchSource
from vendor.cosight.cosight_config.config import get_tavily_config
from vendor.cosight.cosight_app.common.logger_util import logger


class TavilySearch(DuckDuckGoSearch):
    """Tavily搜索引擎实现"""

    def __init__(self,
                 proxy: Optional[str] = None,
                 topk: int = 10,
                 black_list: Optional[List[str]] = None,
                 web_source: Optional[SearchSource] = None,
                 **kwargs):
        super().__init__(**kwargs)
        self.api_key = get_tavily_config()
        self.proxy = proxy
        self.topk = topk
        self.black_list = black_list or []
        self.api_url = "https://api.tavily.com/search"
        self.timeout = kwargs.get('timeout', 5)
        self.include_domains = []
        if web_source:
            urls = web_source.get('config', {}).get('urls', [])
            self.include_domains = urls

    def _call_ddgs(self, query: str, **kwargs) -> dict:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            response = loop.run_until_complete(
                self._async_call_ddgs(query, **kwargs))
            return response
        finally:
            loop.close()

    async def _async_call_ddgs(self, query: str, **kwargs) -> dict:
        """实现Tavily搜索接口（统一客户端：basic 降耗 + 432 熔断）。"""
        logger.info(f"开始Tavily搜索，查询内容: {query}")
        try:
            from vendor.cosight.cosight_app.common.tavily_util import tavily_search

            def _run():
                return tavily_search(
                    query,
                    max_results=self.topk,
                    include_domains=self.include_domains or None,
                    exclude_domains=["zhihu.com"],
                    include_images=True,
                    timeout=float(self.timeout or 20),
                    proxy=self.proxy,
                )

            hits = await asyncio.to_thread(_run)
            result = [
                {
                    "title": item.get("title", ""),
                    "href": item.get("url", ""),
                    "body": item.get("snippet", "")[:400],
                    "score": item.get("score", 0),
                }
                for item in hits
                if float(item.get("score") or 0) >= 0.4 or not item.get("score")
            ]
            images: list = []
            if hits and isinstance(hits[0].get("images"), list):
                images = hits[0].get("images") or []
            logger.info(f"Tavily搜索成功，返回结果数量: {len(result)}")
            return {"content": result, "images": images}
        except Exception as e:
            logger.error(f"Tavily搜索失败，详细错误: {str(e)}", exc_info=True)
            return []

    def _parse_response(self, response: dict) -> dict:
        raw_results = []
        for item in response.get('content', []):
            raw_results.append((item['href'], item['description'] if 'description' in item else item['body'],
                                item['title'], item['score']))
        results = self._filter_results(raw_results)
        images = response.get('images', [])
        return {
            'content': results,
            'images': images
        }

    def _filter_results(self, results: List[tuple]) -> dict:
        filtered_results = {}
        count = 0
        for url, snippet, title, score in results:
            if all(domain not in url for domain in self.black_list) and not url.endswith('.pdf'):
                filtered_results[count] = {
                    'url': url,
                    'summ': json.dumps(snippet, ensure_ascii=False)[1:-1],
                    'title': title,
                    'score': score
                }
                count += 1
                if count >= self.topk:
                    break
        return filtered_results