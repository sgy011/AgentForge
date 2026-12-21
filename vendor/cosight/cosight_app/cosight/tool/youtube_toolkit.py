import os
import requests
from typing import Optional


class YouTubeToolkit:
    """提供 YouTube 视频信息查询的工具"""

    def __init__(self):
        self.api_key = os.getenv("YOUTUBE_API_KEY", "")
        self.base_url = "https://www.googleapis.com/youtube/v3"

    def _extract_video_id(self, url_or_id: str) -> str:
        """从 YouTube URL 或纯 ID 中提取视频 ID"""
        import re
        # 匹配常见 YouTube URL 格式
        patterns = [
            r'(?:youtube\.com/watch\?v=|youtu\.be/|youtube\.com/embed/|youtube\.com/v/)([a-zA-Z0-9_-]{11})',
            r'^([a-zA-Z0-9_-]{11})$'
        ]
        for pattern in patterns:
            match = re.search(pattern, url_or_id)
            if match:
                return match.group(1)
        return url_or_id  # 如果都不匹配，直接返回原输入作为 video ID 尝试

    def get_video_info(self, video_url_or_id: str) -> Optional[dict]:
        """
        获取视频信息：标题、描述、频道、标签等。
        参数：
            video_url_or_id: YouTube 视频链接或11位视频ID
        返回：
            dict 包含视频元数据，或 None 表示失败
        """
        video_id = self._extract_video_id(video_url_or_id)
        if not self.api_key:
            return {"error": "YOUTUBE_API_KEY not configured"}

        params = {
            'id': video_id,
            'key': self.api_key,
            'part': 'snippet,contentDetails,statistics'
        }
        try:
            resp = requests.get(f"{self.base_url}/videos", params=params, timeout=10)
            data = resp.json()
            if 'items' in data and len(data['items']) > 0:
                item = data['items'][0]
                snippet = item.get('snippet', {})
                return {
                    'title': snippet.get('title'),
                    'description': snippet.get('description'),
                    'channel_title': snippet.get('channelTitle'),
                    'published_at': snippet.get('publishedAt'),
                    'tags': snippet.get('tags', []),
                    'category_id': snippet.get('categoryId'),
                    'duration': item.get('contentDetails', {}).get('duration'),
                    'view_count': item.get('statistics', {}).get('viewCount')
                }
            else:
                return {"error": "Video not found"}
        except Exception as e:
            return {"error": f"YouTube API request failed: {str(e)}"}

    def search_video(self, query: str, max_results: int = 5) -> Optional[list]:
        """
        搜索 YouTube 视频。
        参数：
            query: 搜索关键词
            max_results: 返回结果数量（默认5）
        返回：
            list 视频列表，每个包含 videoId, title, description, channelTitle
        """
        if not self.api_key:
            return {"error": "YOUTUBE_API_KEY not configured"}
        params = {
            'q': query,
            'key': self.api_key,
            'part': 'snippet',
            'maxResults': max_results,
            'type': 'video'
        }
        try:
            resp = requests.get(f"{self.base_url}/search", params=params, timeout=10)
            data = resp.json()
            results = []
            for item in data.get('items', []):
                snippet = item['snippet']
                results.append({
                    'video_id': item['id']['videoId'],
                    'title': snippet['title'],
                    'description': snippet['description'],
                    'channel_title': snippet['channelTitle']
                })
            return results
        except Exception as e:
            return {"error": f"YouTube search failed: {str(e)}"}

    def get_captions(self, video_url_or_id: str) -> Optional[str]:
        """
        注意：获取字幕需要 OAuth 2.0 授权，API Key 无法直接获取字幕。
        这里仅提供实现框架，返回提示。
        """
        return "Captions retrieval requires OAuth 2.0 authentication, not available with API Key only."