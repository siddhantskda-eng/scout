"""RSS/Atom feeds (startup media such as Wamda and e27) via feedparser."""

from __future__ import annotations

import calendar
from datetime import UTC, date, datetime
from typing import Any

import feedparser  # type: ignore[import-untyped]

from scout.connectors.base import Http, NewsItem, RobotsBlocked
from scout.connectors.web.extract import html_to_text


def _entry_date(entry: Any) -> str | None:
    for key in ("published_parsed", "updated_parsed", "created_parsed"):
        st = entry.get(key)
        if st:
            return datetime.fromtimestamp(calendar.timegm(st), UTC).date().isoformat()
    return None


def parse_feed(content: bytes | str, source: str, since: date | None = None) -> list[NewsItem]:
    feed = feedparser.parse(content)
    out = []
    for e in feed.entries:
        link = e.get("link")
        title = (e.get("title") or "").strip()
        if not link or not title:
            continue
        published = _entry_date(e)
        if since and published and published < since.isoformat():
            continue
        raw = e.get("summary") or ""
        if not raw and e.get("content"):
            raw = e["content"][0].get("value", "")
        summary = html_to_text(f"<body>{raw}</body>") if raw else ""
        out.append(NewsItem(title=title, url=link, published_at=published, text=summary,
                            source=source))
    return out


class RSSFeed:
    name = "rss"

    def __init__(self, http: Http, url: str) -> None:
        self.http = http
        self.url = url

    async def items(self, since: date) -> list[NewsItem]:
        resp = await self.http.request(
            "GET", self.url,
            headers={"Accept": "application/rss+xml, application/atom+xml, application/xml;q=0.9"},
        )
        if resp is None:
            raise RobotsBlocked(self.url)
        resp.raise_for_status()
        return parse_feed(resp.content, self.url, since)
