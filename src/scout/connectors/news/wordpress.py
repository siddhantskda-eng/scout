"""WordPress site search (`/wp-json/wp/v2/posts?search=`): funding news reaching back past
what an RSS feed holds. Used for startup media that allow it in robots.txt (checked
27 Dec 2026: e27, TechNode Global, Fintech News Singapore and Middle East, Vulcan Post).

Each post comes with its full content, so the article is not fetched again.
"""

from __future__ import annotations

import html as html_lib
import re
from datetime import date
from typing import Any
from urllib.parse import urlencode

from scout.connectors.base import Http, NewsItem, RobotsBlocked
from scout.connectors.web.extract import html_to_text

PER_PAGE = 100     # the WordPress maximum
MAX_PAGES = 10     # per query: at most 1,000 posts
FIELDS = "link,date,title,content"


def _plain(raw: str) -> str:
    return re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


def parse_posts(posts: list[dict[str, Any]], source: str) -> list[NewsItem]:
    out = []
    for p in posts:
        link = p.get("link")
        title = _plain(((p.get("title") or {}).get("rendered")) or "")
        body = ((p.get("content") or {}).get("rendered")) or ""
        if not link or not title:
            continue
        published = str(p.get("date") or "")[:10] or None
        out.append(NewsItem(title=title, url=str(link), published_at=published,
                            text=html_to_text(f"<body>{body}</body>"), source=source,
                            html=body))
    return out


class WordPressSearch:
    name = "wordpress"

    def __init__(self, http: Http, site: str, queries: list[str]) -> None:
        self.http = http
        self.site = site.strip().rstrip("/").removeprefix("https://").removeprefix("http://")
        self.queries = queries

    def url(self, query: str, since: date, page: int) -> str:
        params = {"search": query, "after": f"{since.isoformat()}T00:00:00",
                  "per_page": PER_PAGE, "page": page, "orderby": "date", "_fields": FIELDS}
        return f"https://{self.site}/wp-json/wp/v2/posts?{urlencode(params)}"

    async def items(self, since: date) -> list[NewsItem]:
        seen: dict[str, NewsItem] = {}
        for query in self.queries:
            for page in range(1, MAX_PAGES + 1):
                url = self.url(query, since, page)
                resp = await self.http.request("GET", url,
                                               headers={"Accept": "application/json"})
                if resp is None:
                    raise RobotsBlocked(url)
                if resp.status_code == 400 and page > 1:  # past the last page
                    break
                resp.raise_for_status()
                posts = resp.json()
                if not isinstance(posts, list) or not posts:
                    break
                for item in parse_posts(posts, f"wordpress:{self.site}"):
                    seen.setdefault(item.url, item)
                total_pages = int(resp.headers.get("x-wp-totalpages") or 1)
                if page >= total_pages:
                    break
        return list(seen.values())
