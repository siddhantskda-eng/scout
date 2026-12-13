"""Workable public accounts API (www.workable.com redirects to apply.workable.com)."""

from __future__ import annotations

from typing import Any

from scout.connectors.base import Http, JobRecord, WebsiteHint
from scout.connectors.web.extract import external_links


class Workable:
    name = "workable"

    def __init__(self, http: Http) -> None:
        self.http = http

    def api_url(self, slug: str) -> str:
        return f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=true"

    def careers_url(self, slug: str) -> str:
        return f"https://apply.workable.com/{slug}"

    async def list_jobs(self, slug: str) -> list[JobRecord]:
        data = await self.http.get_json(self.api_url(slug))
        return parse(data)

    async def website_hints(self, slug: str) -> list[WebsiteHint]:
        # The public API has no website field; only links in the account description.
        data = await self.http.get_json(
            f"https://apply.workable.com/api/v1/widget/accounts/{slug}"
        )
        desc = data.get("description") or ""
        return [WebsiteHint(u, False) for u in external_links(desc, self.careers_url(slug))]


def parse(data: dict[str, Any]) -> list[JobRecord]:
    out = []
    for j in data.get("jobs", []):
        locations = [", ".join(p for p in (j.get("city"), j.get("country")) if p)]
        for loc in j.get("locations") or []:
            if loc.get("hidden"):
                continue
            locations.append(", ".join(p for p in (loc.get("city"), loc.get("country")) if p))
        url = j.get("url") or j.get("shortlink")
        if not url:
            continue
        out.append(
            JobRecord(
                external_id=str(j.get("shortcode") or url),
                title=(j.get("title") or "").strip(),
                job_url=url,
                locations=tuple(dict.fromkeys(loc for loc in locations if loc)),
                posted_at=j.get("published_on") or j.get("created_at"),
            )
        )
    return out
