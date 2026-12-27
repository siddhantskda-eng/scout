"""Source protocols, normalized records, per-host rate limiting and polite HTTP."""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from scout.connectors.web.robots import RobotsCache

# Generic crawler UA, no personal details. Add the public repo URL once it exists.
USER_AGENT = "ScoutBot/1.0 (open-source startup research tool)"
TIMEOUT_S = 15.0
RETRY_STATUSES = {429, 500, 502, 503, 504}


# --- Records --------------------------------------------------------------


@dataclass(frozen=True)
class JobRecord:
    external_id: str
    title: str
    job_url: str
    locations: tuple[str, ...] = ()
    posted_at: str | None = None  # ISO date or datetime string

    @property
    def location(self) -> str:
        return "; ".join(dict.fromkeys(loc for loc in self.locations if loc))


@dataclass(frozen=True)
class NewsItem:
    title: str
    url: str
    published_at: str | None  # ISO date
    text: str                 # RSS summary (or, with html set, the full article) as text
    source: str = ""          # feed URL, "google_news:<query>" or "wordpress:<site>"
    html: str | None = None   # full article HTML when the source returns it (WordPress)


class RobotsBlocked(Exception):
    """robots.txt disallows this URL for our user agent."""


@dataclass(frozen=True)
class WebsiteHint:
    """A candidate company website found on a job board.

    `structural` hints come from a dedicated field or the board's logo link; others are
    links found in free text and are only trusted when they match the company name.
    """

    url: str
    structural: bool


class BoardNotFound(Exception):
    """The API returned 404 for this URL (for a job board: the slug or ATS is wrong)."""


class JobSource(Protocol):
    name: str

    async def list_jobs(self, slug: str) -> list[JobRecord]: ...

    def careers_url(self, slug: str) -> str: ...

    async def website_hints(self, slug: str) -> list[WebsiteHint]: ...


class NewsSource(Protocol):
    name: str

    async def items(self, since: date) -> list[NewsItem]: ...


# --- Rate limiting --------------------------------------------------------


@dataclass
class HostRateLimiter:
    """At most `rps` requests per second per host."""

    rps: float = 1.0
    _next: dict[str, float] = field(default_factory=dict)
    _locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    async def wait(self, host: str) -> None:
        lock = self._locks.setdefault(host, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            ready = self._next.get(host, now)
            if ready > now:
                await asyncio.sleep(ready - now)
            self._next[host] = max(now, ready) + 1.0 / max(self.rps, 0.01)


# --- HTTP -----------------------------------------------------------------


class Http:
    """Shared polite client: robots.txt, per-host rate limit, retries with jittered backoff."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        rps: float = 1.0,
        retries: int = 3,
        backoff_base: float = 1.0,
    ) -> None:
        self.client = client or new_client()
        self.limiter = HostRateLimiter(rps=rps)
        self.robots = RobotsCache(self)
        self.retries = retries
        self.backoff_base = backoff_base

    async def aclose(self) -> None:
        await self.client.aclose()

    async def raw(self, method: str, url: str, **kw: Any) -> httpx.Response:
        """Rate-limited request with retries on 429/5xx/timeouts. No robots check."""
        host = urlsplit(url).netloc
        attempt = 0
        while True:
            await self.limiter.wait(host)
            try:
                resp = await self.client.request(method, url, **kw)
                if resp.status_code not in RETRY_STATUSES or attempt >= self.retries:
                    return resp
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt >= self.retries:
                    raise
            attempt += 1
            await asyncio.sleep(self.backoff_base * (2 ** (attempt - 1)) + random.uniform(0, 0.5))

    async def request(self, method: str, url: str, **kw: Any) -> httpx.Response | None:
        """Like `raw`, but returns None when robots.txt disallows the URL."""
        if not await self.robots.allowed(url):
            return None
        return await self.raw(method, url, **kw)

    async def get_text(self, url: str) -> str | None:
        """HTML/text body of a 2xx response, or None (blocked, error status)."""
        try:
            resp = await self.request("GET", url)
        except httpx.HTTPError:
            return None
        if resp is None or resp.status_code >= 400:
            return None
        return resp.text

    async def get_json(self, url: str) -> Any:
        resp = await self.request("GET", url, headers={"Accept": "application/json"})
        if resp is None:
            raise PermissionError(f"robots.txt disallows {url}")
        if resp.status_code == 404:
            raise BoardNotFound(url)
        resp.raise_for_status()
        return resp.json()


def new_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": USER_AGENT},
        timeout=TIMEOUT_S,
        follow_redirects=True,
        limits=httpx.Limits(max_connections=8),
    )
