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

import re
from typing import Tuple
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from cachetools import cached, TTLCache
from markdownify import markdownify as md  # noqa: F401

from vendor.cosight.cosight_app.common.logger_util import logger

_SKIP_HOST_SUFFIXES = (
    "x.com",
    "twitter.com",
    "facebook.com",
    "instagram.com",
    "linkedin.com",
    "tiktok.com",
)


class ContentFetcher:
    """基础网页内容获取器"""

    def __init__(self, proxy: str, timeout: int = 5):
        self.proxy = proxy
        self.timeout = timeout
        logger.info(f'ContentFetcher proxy====> {self.proxy}, timeout====> {self.timeout}')
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'
        }

    def _should_skip(self, url: str) -> bool:
        host = (urlparse(url).hostname or "").lower()
        return any(host == s or host.endswith("." + s) for s in _SKIP_HOST_SUFFIXES)

    @cached(cache=TTLCache(maxsize=100, ttl=600))
    def fetch(self, url: str) -> Tuple[bool, str]:
        logger.debug(f"开始获取 URL: {url}")
        if self._should_skip(url):
            logger.info("跳过难以抓取的站点，改用摘要: %s", url)
            return False, "skip_host"
        proxies = None
        if self.proxy:
            proxies = {
                "http": self.proxy,
                "https": self.proxy
            }
        try:
            response = requests.get(
                url,
                headers=self.headers,
                timeout=self.timeout,
                proxies=proxies,
                allow_redirects=True,
            )
            response.raise_for_status()
            html = response.content
            logger.debug(f"收到响应: {html[:100]}...")
        except requests.RequestException as e:
            logger.warning("请求失败: %s | %s", url, e)
            return False, str(e)

        text = BeautifulSoup(html, 'html.parser').get_text()
        cleaned_text = re.sub(r'\n+', '\n', text)
        logger.info(f"成功获取网页内容，URL: {url}")
        return True, cleaned_text