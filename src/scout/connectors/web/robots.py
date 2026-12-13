"""robots.txt checks, cached per host, following RFC 9309 (via protego).

Longest matching rule wins (so `Allow: /topics/` beats `Disallow: /`). A 4xx on robots.txt
means no rules (allow); a 5xx or network failure means disallow.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx
from protego import Protego

if TYPE_CHECKING:
    from scout.connectors.base import Http

AGENT = "ScoutBot"

ALLOW_ALL = "allow_all"
DISALLOW_ALL = "disallow_all"


class RobotsCache:
    def __init__(self, http: Http) -> None:
        self.http = http
        self._rules: dict[str, Protego | str] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        lock = self._locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin not in self._rules:
                self._rules[origin] = await self._load(origin)
        rules = self._rules[origin]
        if rules == ALLOW_ALL:
            return True
        if rules == DISALLOW_ALL:
            return False
        assert isinstance(rules, Protego)
        return bool(rules.can_fetch(url, AGENT))

    async def _load(self, origin: str) -> Protego | str:
        try:
            resp = await self.http.raw("GET", f"{origin}/robots.txt")
        except httpx.HTTPError:
            return DISALLOW_ALL
        if resp.status_code >= 500:
            return DISALLOW_ALL
        if resp.status_code >= 400:
            return ALLOW_ALL
        return Protego.parse(resp.text)
