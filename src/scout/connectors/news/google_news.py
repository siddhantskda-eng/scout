"""Google News RSS search queries.

As of December 2026 news.google.com's robots.txt disallows /rss/ for generic crawlers, so
this connector is blocked by the robots check and raises RobotsBlocked. It stays here so
it works again if that policy changes; nothing works around robots.txt.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from urllib.parse import quote_plus

from scout.connectors.base import Http, NewsItem, RobotsBlocked
from scout.connectors.news.rss import parse_feed


class GoogleNews:
    name = "google_news"

    def __init__(self, http: Http, query: str, *, hl: str = "en", gl: str = "SG") -> None:
        self.http = http
        self.query = query
        self.hl, self.gl = hl, gl

    def url(self, since: date) -> str:
        days = max(1, (datetime.now(UTC).date() - since).days)
        q = quote_plus(f"{self.query} when:{days}d")
        return f"https://news.google.com/rss/search?q={q}&hl={self.hl}&gl={self.gl}" \
               f"&ceid={self.gl}:{self.hl}"

    async def items(self, since: date) -> list[NewsItem]:
        url = self.url(since)
        resp = await self.http.request("GET", url)
        if resp is None:
            raise RobotsBlocked(url)
        resp.raise_for_status()
        return parse_feed(resp.content, f"google_news:{self.query}", since)
