"""Lever public postings API."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from scout.connectors.base import Http, JobRecord, WebsiteHint
from scout.connectors.web.extract import external_links, is_company_site


class Lever:
    name = "lever"

    def __init__(self, http: Http) -> None:
        self.http = http

    def api_url(self, slug: str) -> str:
        return f"https://api.lever.co/v0/postings/{slug}?mode=json"

    def careers_url(self, slug: str) -> str:
        return f"https://jobs.lever.co/{slug}"

    async def list_jobs(self, slug: str) -> list[JobRecord]:
        data = await self.http.get_json(self.api_url(slug))
        return parse(data)

    async def website_hints(self, slug: str) -> list[WebsiteHint]:
        page_url = self.careers_url(slug)
        html = await self.http.get_text(page_url)
        if not html:
            return []
        hints = []
        logo = HTMLParser(html).css_first("a.main-header-logo")
        href = (logo.attributes.get("href") or "") if logo else ""
        if href and is_company_site(href):
            hints.append(WebsiteHint(href, True))
        hints += [WebsiteHint(u, False) for u in external_links(html, page_url)]
        return hints


def parse(data: list[dict[str, Any]]) -> list[JobRecord]:
    out = []
    for j in data:
        cats = j.get("categories") or {}
        locations = [cats.get("location") or "", *(cats.get("allLocations") or [])]
        created = j.get("createdAt")
        posted = (
            datetime.fromtimestamp(created / 1000, UTC).isoformat(timespec="seconds")
            if isinstance(created, int | float)
            else None
        )
        out.append(
            JobRecord(
                external_id=str(j["id"]),
                title=(j.get("text") or "").strip(),
                job_url=j["hostedUrl"],
                locations=tuple(dict.fromkeys(loc for loc in locations if loc)),
                posted_at=posted,
            )
        )
    return out
