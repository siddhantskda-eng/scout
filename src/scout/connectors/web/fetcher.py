"""Website fetcher used by enrich and (from step 4) the founder agent.

- robots.txt checked per host (via Http), 1 req/s per host, 15 s timeout, generic UA;
- HTML and extracted text cached on disk under data/cache/pages/ for 14 days, ETag honoured;
- hosts in config fetch.js_hosts are rendered with Playwright if it is installed;
- with `render_empty` (config fetch.render_js_when_empty), a page whose plain HTML has
  under EMPTY_TEXT_CHARS of text but has scripts is rendered with Playwright too.
"""

from __future__ import annotations

import contextlib
import hashlib
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from scout.connectors.base import Http
from scout.connectors.web.extract import html_to_text
from scout.db.models import PageCache, utcnow
from scout.log import get_logger

CACHE_DAYS = 14
MAX_HTML_BYTES = 2_000_000
EMPTY_TEXT_CHARS = 200
_playwright_warned = False


@dataclass(frozen=True)
class Page:
    url: str
    final_url: str
    status: int
    html: str
    text: str
    from_cache: bool = False

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class Fetcher:
    def __init__(
        self,
        http: Http,
        engine: Engine,
        cache_dir: Path,
        *,
        js_hosts: list[str] | None = None,
        max_age_days: int = CACHE_DAYS,
        render_empty: bool = False,
    ) -> None:
        self.http = http
        self.engine = engine
        self.dir = cache_dir / "pages"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.js_hosts = set(js_hosts or [])
        self.max_age = timedelta(days=max_age_days)
        self.render_empty = render_empty
        self.log = get_logger(component="fetcher")

    def _paths(self, url: str) -> tuple[Path, Path]:
        key = hashlib.sha256(url.encode()).hexdigest()[:32]
        return self.dir / f"{key}.html", self.dir / f"{key}.txt"

    def _cached(self, url: str) -> tuple[PageCache | None, Page | None]:
        html_p, text_p = self._paths(url)
        with Session(self.engine) as s:
            row = s.exec(select(PageCache).where(PageCache.url == url)).first()
        if row is None or not html_p.exists() or not text_p.exists():
            return row, None
        page = Page(
            url=url, final_url=url, status=row.status or 0,
            html=html_p.read_text(encoding="utf-8", errors="replace"),
            text=text_p.read_text(encoding="utf-8", errors="replace"), from_cache=True,
        )
        return row, page

    def _store(self, url: str, status: int, etag: str | None, html: str, text: str) -> None:
        html_p, text_p = self._paths(url)
        html_p.write_text(html, encoding="utf-8")
        text_p.write_text(text, encoding="utf-8")
        with Session(self.engine) as s:
            row = s.exec(select(PageCache).where(PageCache.url == url)).first() or PageCache(
                url=url
            )
            row.status, row.etag, row.text_path = status, etag, str(text_p)
            row.fetched_at = utcnow()
            s.add(row)
            s.commit()

    def _touch(self, url: str) -> None:
        with Session(self.engine) as s:
            row = s.exec(select(PageCache).where(PageCache.url == url)).first()
            if row:
                row.fetched_at = utcnow()
                s.add(row)
                s.commit()

    async def get(self, url: str) -> Page | None:
        """Page (possibly a cached or non-2xx one), or None if blocked or unreachable."""
        row, cached = self._cached(url)
        if row and cached:
            age = datetime.now(UTC) - datetime.fromisoformat(row.fetched_at)
            if age < self.max_age:
                if self.render_empty and cached.ok and needs_js(cached.html, cached.text):
                    rendered = await self._render_js(url)
                    if rendered is not None and rendered.ok and len(rendered.text) > len(
                            cached.text):
                        return rendered
                return cached

        host = urlsplit(url).netloc
        if host in self.js_hosts:
            rendered = await self._render_js(url)
            if rendered is not None:
                return rendered

        headers = {"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5"}
        if row and cached and row.etag:
            headers["If-None-Match"] = row.etag
        try:
            resp = await self.http.request("GET", url, headers=headers)
        except httpx.HTTPError as exc:
            self.log.info("fetch_error", url=url, error=type(exc).__name__)
            return None
        if resp is None:
            self.log.info("robots_disallowed", url=url)
            return None
        if resp.status_code == 304 and cached:
            self._touch(url)
            return cached
        ctype = resp.headers.get("content-type", "")
        if "html" not in ctype and "text/plain" not in ctype:
            self.log.info("not_html", url=url, content_type=ctype)
            return None
        html = resp.text[:MAX_HTML_BYTES]
        text = html_to_text(html)
        self._store(url, resp.status_code, resp.headers.get("etag"), html, text)
        page = Page(url=url, final_url=str(resp.url), status=resp.status_code, html=html,
                    text=text)
        if self.render_empty and page.ok and needs_js(html, text):
            rendered = await self._render_js(url)
            if rendered is not None and rendered.ok and len(rendered.text) > len(text):
                self.log.info("rendered_js", url=url, chars=len(rendered.text))
                return rendered
        return page

    async def _render_js(self, url: str) -> Page | None:
        if not await self.http.robots.allowed(url):
            return None
        global _playwright_warned
        try:
            from playwright.async_api import async_playwright
        except ImportError:
            if not _playwright_warned:
                _playwright_warned = True
                self.log.warning("playwright_missing", url=url,
                                 hint="uv sync && uv run playwright install chromium")
            return None
        try:
            async with async_playwright() as p:
                browser = await p.chromium.launch()
                try:
                    page = await browser.new_page(
                        user_agent=self.http.client.headers["User-Agent"])
                    resp = await page.goto(url, timeout=20_000,
                                           wait_until="domcontentloaded")
                    # some sites never go network-idle (chat widgets, analytics): render
                    # what has loaded after a short wait
                    with contextlib.suppress(Exception):
                        await page.wait_for_load_state("networkidle", timeout=6_000)
                    html = await page.content()
                    status = resp.status if resp else 0
                finally:
                    await browser.close()
        except Exception as exc:  # browser not installed, timeout, crash: keep plain HTML
            self.log.info("render_js_failed", url=url, error=type(exc).__name__)
            return None
        text = html_to_text(html)
        self._store(url, status, None, html, text)
        return Page(url=url, final_url=url, status=status, html=html, text=text)


def needs_js(html: str, text: str) -> bool:
    """Plain HTML with almost no text but with scripts: the page is built by JavaScript."""
    return len(text.strip()) < EMPTY_TEXT_CHARS and "<script" in html.lower()
