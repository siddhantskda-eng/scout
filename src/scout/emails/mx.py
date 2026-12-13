"""MX lookups with dnspython: 5 s timeout, results cached on disk for 7 days."""

from __future__ import annotations

import json
import time
from pathlib import Path

import dns.asyncresolver
import dns.exception
import dns.resolver

CACHE_SECONDS = 7 * 24 * 3600
TIMEOUT_S = 5.0


class MXChecker:
    def __init__(self, cache_dir: Path) -> None:
        self.path = cache_dir / "mx.json"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._cache: dict[str, list[float | bool]] = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self._cache = {}

    def _save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._cache))
        tmp.replace(self.path)

    async def has_mx(self, domain: str) -> bool | None:
        """True / False, or None when DNS could not answer (timeout, no resolver)."""
        domain = domain.lower().strip(".")
        hit = self._cache.get(domain)
        if hit and time.time() - float(hit[0]) < CACHE_SECONDS:
            return bool(hit[1])
        result = await self._lookup(domain)
        if result is not None:
            self._cache[domain] = [time.time(), result]
            self._save()
        return result

    @staticmethod
    async def _lookup(domain: str) -> bool | None:
        resolver = dns.asyncresolver.Resolver()
        resolver.lifetime = TIMEOUT_S
        try:
            answer = await resolver.resolve(domain, "MX")
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return False
        except (dns.exception.Timeout, dns.resolver.NoNameservers, dns.exception.DNSException):
            return None
        # A "null MX" (RFC 7505: a single MX of '.') means the domain accepts no mail.
        hosts = [str(r.exchange).rstrip(".") for r in answer]
        return any(hosts)
