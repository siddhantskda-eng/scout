"""Greenhouse public job board API."""

from __future__ import annotations

from typing import Any

import httpx

from scout.connectors.base import BoardNotFound, Http, JobRecord, WebsiteHint
from scout.connectors.web.extract import external_links


class Greenhouse:
    name = "greenhouse"

    def __init__(self, http: Http) -> None:
        self.http = http

    def api_url(self, slug: str) -> str:
        return f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs"

    def careers_url(self, slug: str) -> str:
        return f"https://boards.greenhouse.io/{slug}"

    async def list_jobs(self, slug: str) -> list[JobRecord]:
        data = await self.http.get_json(self.api_url(slug))
        return parse(data)

    async def website_hints(self, slug: str) -> list[WebsiteHint]:
        hints: list[WebsiteHint] = []
        page_url = f"https://job-boards.greenhouse.io/{slug}"
        html = await self.http.get_text(page_url)
        if html:  # first external link on the board page is the logo/company link
            hints += [WebsiteHint(u, i == 0) for i, u in enumerate(external_links(html, page_url))]
        try:
            board = await self.http.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}")
        except (BoardNotFound, PermissionError, httpx.HTTPError):
            board = {}
        content = board.get("content") or ""
        hints += [WebsiteHint(u, False) for u in external_links(content, page_url)]
        return hints


def parse(data: dict[str, Any]) -> list[JobRecord]:
    out = []
    for j in data.get("jobs", []):
        loc = (j.get("location") or {}).get("name") or ""
        locations = tuple(p.strip() for p in loc.replace(";", "|").split("|") if p.strip())
        out.append(
            JobRecord(
                external_id=str(j["id"]),
                title=(j.get("title") or "").strip(),
                job_url=j["absolute_url"],
                locations=locations,
                posted_at=j.get("first_published") or j.get("updated_at"),
            )
        )
    return out
