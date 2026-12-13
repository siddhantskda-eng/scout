"""Cross-company job search: finds companies hiring PMs.

- MyCareersFuture (Singapore's government jobs portal): public search API used by its own
  website. Singapore jobs only. Gives the employer's registered name, and says when an
  agency posts on behalf of another employer.
- Workable job search (jobs.workable.com): public search API across every Workable
  employer. Gives the employer's name and usually its website.

Both were checked on 7-8 Dec 2026: robots.txt allows these URLs. Both are keyless.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from scout.connectors.base import Http

MAX_PAGES = 10  # per query (and location): bounds a run's request count


@dataclass(frozen=True)
class SearchJob:
    source: str                        # job_posting.source: mycareersfuture, workable_search
    external_id: str
    title: str
    job_url: str
    company: str                       # the hiring employer as listed
    locations: tuple[str, ...] = ()
    posted_at: str | None = None
    company_website: str | None = None
    company_page: str | None = None    # the employer's page on the job site
    posted_by_agency: bool = False     # an agency posted it and hid the employer's name
    overseas: bool = False
    uen: str | None = None             # Singapore registration number (MyCareersFuture)
    ssic: str | None = None            # SSIC 2020 industry code (MyCareersFuture)

    @property
    def location(self) -> str:
        return "; ".join(dict.fromkeys(loc for loc in self.locations if loc))


class SearchError(Exception):
    """A search request failed (blocked, error status). The run must not close roles."""


# --- MyCareersFuture ----------------------------------------------------------------


class MyCareersFuture:
    name = "mycareersfuture"
    markets = ("SG",)
    api = "https://api.mycareersfuture.gov.sg/v2/search"
    page_size = 100

    def __init__(self, http: Http) -> None:
        self.http = http

    async def company(self, uen: str) -> dict[str, Any] | None:
        """The employer profile: SSIC 2020 code, website, description. None if unavailable."""
        resp = await self.http.request(
            "GET", f"https://api.mycareersfuture.gov.sg/v2/companies/{uen}", timeout=45.0,
            headers={"Accept": "application/json"})
        if resp is None or resp.status_code >= 400:
            return None
        data = resp.json()
        return {"ssic": data.get("ssicCode2020") or data.get("ssicCode"),
                "website": data.get("companyUrl"), "name": data.get("name")}

    async def search(self, query: str, location: str | None = None) -> list[SearchJob]:
        out: list[SearchJob] = []
        for page in range(MAX_PAGES):
            resp = await self.http.request(
                "POST", f"{self.api}?limit={self.page_size}&page={page}",
                json={"search": query, "sortBy": ["new_posting_date"]}, timeout=45.0,
                headers={"Accept": "application/json"},
            )
            if resp is None:
                raise SearchError(f"robots.txt disallows {self.api}")
            if resp.status_code >= 400:
                raise SearchError(f"MyCareersFuture search returned {resp.status_code}")
            data = resp.json()
            out += parse_mcf(data)
            if not (data.get("_links") or {}).get("next") or not data.get("results"):
                break
        return out


def parse_mcf(data: dict[str, Any]) -> list[SearchJob]:
    out = []
    for j in data.get("results") or []:
        meta = j.get("metadata") or {}
        posted = j.get("postedCompany") or {}
        hiring = j.get("hiringCompany") or {}
        url = meta.get("jobDetailsUrl")
        status = ((j.get("status") or {}).get("jobStatus") or "Open").lower()
        if not url or not j.get("uuid") or status != "open":
            continue
        on_behalf = bool(meta.get("isPostedOnBehalf"))
        hidden = bool(meta.get("isHideHiringEmployerName"))
        employer_rec = hiring if on_behalf and not hidden and hiring.get("name") else posted
        employer = employer_rec.get("name")
        address = j.get("address") or {}
        out.append(SearchJob(
            source="mycareersfuture", external_id=str(j["uuid"]),
            title=(j.get("title") or "").strip(), job_url=url,
            company=(employer or "").strip(), locations=("Singapore",),
            posted_at=meta.get("newPostingDate"),
            posted_by_agency=on_behalf and (hidden or not hiring.get("name")),
            overseas=bool(address.get("isOverseas")), uen=employer_rec.get("uen") or None,
        ))
    return out


# --- Workable job search -------------------------------------------------------------


class WorkableSearch:
    name = "workable"
    markets = ("SG", "AE")
    api = "https://jobs.workable.com/api/v1/jobs"

    def __init__(self, http: Http) -> None:
        self.http = http

    async def search(self, query: str, location: str | None = None) -> list[SearchJob]:
        out: list[SearchJob] = []
        token: str | None = None
        for _ in range(MAX_PAGES):
            params = {"query": query, "location": location or ""}
            if token:
                params["pageToken"] = token
            resp = await self.http.request("GET", self.api, params=params,
                                           headers={"Accept": "application/json"})
            if resp is None:
                raise SearchError(f"robots.txt disallows {self.api}")
            if resp.status_code >= 400:
                raise SearchError(f"Workable search returned {resp.status_code}")
            data = resp.json()
            out += parse_workable(data)
            token = data.get("nextPageToken")
            if not token or not data.get("jobs"):
                break
        return out


def parse_workable(data: dict[str, Any]) -> list[SearchJob]:
    out = []
    for j in data.get("jobs") or []:
        company = j.get("company") or {}
        if not j.get("id") or not j.get("url") or (j.get("state") or "published") != "published":
            continue
        locations = tuple(j.get("locations") or [])
        loc = j.get("location") or {}
        if not locations and loc:
            locations = (", ".join(p for p in (loc.get("city"), loc.get("countryName")) if p),)
        out.append(SearchJob(
            source="workable_search", external_id=str(j["id"]),
            title=(j.get("title") or "").strip(), job_url=j["url"],
            company=(company.get("title") or "").strip(), locations=locations,
            posted_at=j.get("created"), company_website=company.get("website") or None,
            company_page=company.get("url") or None,
        ))
    return out


SEARCH_SOURCES = {cls.name: cls for cls in (MyCareersFuture, WorkableSearch)}
