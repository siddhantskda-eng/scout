"""Ashby public job posting API (https://developers.ashbyhq.com/docs/public-job-posting-api)."""

from __future__ import annotations

import re
from typing import Any

from scout.connectors.base import Http, JobRecord, WebsiteHint
from scout.connectors.web.extract import is_company_site


class Ashby:
    name = "ashby"

    def __init__(self, http: Http) -> None:
        self.http = http

    def api_url(self, slug: str) -> str:
        return f"https://api.ashbyhq.com/posting-api/job-board/{slug}"

    def careers_url(self, slug: str) -> str:
        return f"https://jobs.ashbyhq.com/{slug}"

    async def list_jobs(self, slug: str) -> list[JobRecord]:
        data = await self.http.get_json(self.api_url(slug))
        return parse(data)

    async def website_hints(self, slug: str) -> list[WebsiteHint]:
        html = await self.http.get_text(self.careers_url(slug))
        if not html:
            return []
        m = re.search(r'"publicWebsite"\s*:\s*"([^"]+)"', html)
        if m and is_company_site(m.group(1)):
            return [WebsiteHint(m.group(1), True)]
        return []


def parse(data: dict[str, Any]) -> list[JobRecord]:
    out = []
    for j in data.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locations = [j.get("location") or ""]
        locations += [s.get("location") or "" for s in j.get("secondaryLocations") or []]
        postal = ((j.get("address") or {}).get("postalAddress")) or {}
        if postal.get("addressCountry"):
            locations.append(postal["addressCountry"])
        out.append(
            JobRecord(
                external_id=str(j["id"]),
                title=(j.get("title") or "").strip(),
                job_url=j["jobUrl"],
                locations=tuple(dict.fromkeys(loc for loc in locations if loc)),
                posted_at=j.get("publishedAt"),
            )
        )
    return out
