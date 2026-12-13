"""Discover, search part: PM roles from cross-company job search (item `search:<source>`).

For one source: run every configured query (and, for Workable, every market location),
keep PM titles located in the run's markets, drop recruitment agencies, then create or
update the hiring companies and their postings. When boards are read
(`hiring.read_job_boards`), companies with open roles from their own board keep that board
as the source of truth, so their roles are not counted twice.
Roles that no longer appear in the source's results are closed, but only when every
query succeeded (a failed query proves nothing about a role).
"""

from __future__ import annotations

import dataclasses
import json
import re
import time
from collections import defaultdict
from functools import lru_cache
from pathlib import Path

from sqlmodel import Session, col, select

from scout.connectors.jobs.search import (
    SEARCH_SOURCES,
    MyCareersFuture,
    SearchError,
    SearchJob,
)
from scout.connectors.web.extract import is_company_site, registrable_domain
from scout.db import repo
from scout.db.models import Company, JobPosting, utcnow
from scout.entities import display_company_name, normalize_company_name
from scout.log import get_logger
from scout.stages.base import ItemKey, StageContext, StageResult

BOARD_SOURCES = ("greenhouse", "lever", "ashby", "workable")  # companies' own job boards
AGENCY_SSIC_PREFIX = "78"  # SSIC 2020 division 78: employment activities (agencies, staffing)
PROFILE_TTL_S = 30 * 24 * 3600


def search_keys(ctx: StageContext) -> list[ItemKey]:
    wanted = set(ctx.params.markets)
    return [f"search:{name}" for name in ctx.settings.hiring.search_sources
            if name in SEARCH_SOURCES and wanted & set(SEARCH_SOURCES[name].markets)]


@lru_cache(maxsize=8)
def _agency_re(keywords: tuple[str, ...]) -> re.Pattern[str]:
    alts = "|".join(re.escape(k.strip().lower()) for k in keywords if k.strip())
    return re.compile(rf"(?<![a-z0-9])(?:{alts})(?![a-z0-9])") if alts else re.compile("(?!x)x")


def is_agency(job: SearchJob, keywords: list[str]) -> bool:
    if job.posted_by_agency or (job.ssic or "").startswith(AGENCY_SSIC_PREFIX):
        return True
    return bool(_agency_re(tuple(keywords)).search(job.company.lower()))


async def add_mcf_profiles(source: MyCareersFuture, jobs: list[SearchJob],
                           cache_dir: Path) -> list[SearchJob]:
    """Attach each employer's SSIC code and website (cached on disk for 30 days)."""
    path = cache_dir / "mcf_companies.json"
    try:
        cache: dict[str, dict[str, object]] = json.loads(path.read_text())
    except (OSError, ValueError):
        cache = {}
    now = time.time()
    for uen in dict.fromkeys(j.uen for j in jobs if j.uen):
        hit = cache.get(uen)
        if hit is None or now - float(hit.get("at", 0)) > PROFILE_TTL_S:  # type: ignore[arg-type]
            try:
                profile = await source.company(uen)
            except Exception:  # a missing profile only weakens the agency check
                profile = None
            if profile is not None:
                cache[uen] = {**profile, "at": now}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, indent=0, sort_keys=True))
    tmp.replace(path)

    out = []
    for j in jobs:
        p = cache.get(j.uen or "") or {}
        site = str(p.get("website") or "").strip()
        if site and not site.startswith(("http://", "https://")):
            site = "https://" + site
        out.append(dataclasses.replace(j, ssic=str(p["ssic"]) if p.get("ssic") else None,
                                       company_website=j.company_website or site or None))
    return out


async def process_search(item: ItemKey, ctx: StageContext) -> StageResult:
    # Imported here: discover imports this module.
    from scout.stages.discover import (
        check_ambiguous_titles,
        is_ambiguous_title,
        is_pm_title,
        job_markets,
    )

    log = get_logger(run_id=ctx.run_id, stage="discover", item_key=item)
    name = item.split(":", 1)[1]
    cls = SEARCH_SOURCES.get(name)
    if cls is None or name not in ctx.settings.hiring.search_sources:
        return StageResult("skipped", error="search source not in config")
    source = cls(ctx.http)
    markets = [m for m in cls.markets if m in ctx.params.markets]
    market_locs = ctx.settings.market_locations(markets)
    hiring = ctx.settings.hiring

    # 1. Network: every query (x location for sources that filter by location).
    locations: list[str | None] = [None] if name == "mycareersfuture" else \
        [loc for m in markets for loc in market_locs[m]]
    found: dict[str, SearchJob] = {}
    errors: list[str] = []
    for query in hiring.search_queries:
        for loc in locations:
            try:
                for job in await source.search(query, loc):
                    found.setdefault(job.external_id, job)
            except (SearchError, OSError, ValueError) as exc:
                errors.append(f"{query!r}{' in ' + loc if loc else ''}: {exc}")
            except Exception as exc:  # timeouts after retries
                errors.append(f"{query!r}{' in ' + loc if loc else ''}: {type(exc).__name__}")
    if errors and not found:
        return StageResult("failed", error="; ".join(errors)[:500])

    # 2. Filter: PM title, in a run market, not an agency.
    counts = {"jobs": len(found), "pm_roles": 0, "agencies_skipped": 0, "companies_hiring": 0,
              "new_companies": 0, "closed": 0, "pm_by_llm": 0, "board_companies_skipped": 0}
    candidates: list[tuple[SearchJob, set[str]]] = []
    for job in found.values():
        ms = set(markets) if name == "mycareersfuture" and not job.overseas else \
            job_markets(job.locations, market_locs)
        if ms and job.company and job.title:
            candidates.append((job, ms))
    unclear = [j.title for j, _ in candidates
               if not is_pm_title(j.title, hiring) and is_ambiguous_title(j.title, hiring)]
    verdicts = await check_ambiguous_titles(ctx, unclear)
    candidates = [(j, ms) for j, ms in candidates
                  if is_pm_title(j.title, hiring) or verdicts.get(j.title, False)]
    if isinstance(source, MyCareersFuture):
        enriched = await add_mcf_profiles(source, [j for j, _ in candidates],
                                          ctx.settings.data_dir / "cache")
        candidates = [(e, ms) for e, (_, ms) in zip(enriched, candidates, strict=True)]
    pm_jobs: list[tuple[SearchJob, set[str]]] = []
    for job, ms in candidates:
        if is_agency(job, hiring.agency_keywords):
            counts["agencies_skipped"] += 1
            continue
        counts["pm_by_llm"] += 0 if is_pm_title(job.title, hiring) else 1
        pm_jobs.append((job, ms))

    by_company: dict[str, list[tuple[SearchJob, set[str]]]] = defaultdict(list)
    for job, ms in pm_jobs:
        by_company[normalize_company_name(job.company)].append((job, ms))

    # 3. Write.
    posting_source = cls.name if name == "mycareersfuture" else "workable_search"
    now = utcnow()
    seen: set[str] = set()
    touched: set[int] = set()
    with Session(ctx.engine) as s:
        for jobs in by_company.values():
            first = jobs[0][0]
            website = next((j.company_website for j, _ in jobs
                            if j.company_website and is_company_site(j.company_website)), None)
            domain = registrable_domain(website) if website else None
            uen = next((j.uen for j, _ in jobs if j.uen), None)
            # Domain is the merge key, then the registration number, then the name.
            by_domain = s.exec(select(Company).where(Company.domain == domain)).first() \
                if domain else None
            company = by_domain or (
                s.exec(select(Company).where(Company.acra_uen == uen)).first() if uen else None
            ) or repo.find_company(s, first.company, domain)
            if by_domain is None and domain and company is not None and company.domain:
                domain = None  # matched a company that already has a different domain
            if ctx.settings.hiring.read_job_boards and company is not None and \
                    company.id is not None and any(
                    j.source in BOARD_SOURCES for j in repo.open_jobs(s, company.id)):
                counts["board_companies_skipped"] += 1   # its own board is authoritative
                continue
            if company is None:
                company = Company(name=display_company_name(first.company), domain=domain)
                s.add(company)
                s.flush()
                counts["new_companies"] += 1
            elif domain and not company.domain:
                company.domain = domain
            if uen and not company.acra_uen:
                company.acra_uen = uen
            assert company.id is not None
            votes = [m for _, ms in jobs for m in ms]
            if not company.market and votes:
                company.market = max(set(votes), key=votes.count)
            if not company.careers_url:
                company.careers_url = next((j.company_page for j, _ in jobs if j.company_page),
                                           None)
            company.updated_at = now
            s.add(company)

            open_titles = {j.title.strip().lower(): j for j in repo.open_jobs(s, company.id)
                           if j.is_pm and j.source != posting_source}
            for job, _ in jobs:
                if job.title.strip().lower() in open_titles:
                    continue  # the same role from the other search source
                seen.add(job.external_id)
                row = s.exec(select(JobPosting).where(
                    JobPosting.source == posting_source,
                    JobPosting.external_id == job.external_id)).first()
                if row is None:
                    row = JobPosting(company_id=company.id, source=posting_source,
                                     external_id=job.external_id, title=job.title,
                                     job_url=job.job_url)
                row.company_id, row.title, row.job_url = company.id, job.title, job.job_url
                row.location, row.posted_at, row.is_pm = job.location, job.posted_at, True
                row.last_seen_at, row.closed_at, row.link_status = now, None, "ok"
                s.add(row)
            touched.add(company.id)

        # Roles that dropped out of this source's results are closed (all queries ran).
        if not errors:
            stale = s.exec(select(JobPosting).where(
                JobPosting.source == posting_source, col(JobPosting.closed_at).is_(None))).all()
            for row in stale:
                if row.external_id not in seen:
                    row.closed_at, row.link_status = now, "dead"
                    s.add(row)
                    touched.add(row.company_id)
                    counts["closed"] += 1
        s.flush()
        for company_id in touched:
            company = s.get(Company, company_id)
            if company is not None:
                repo.upsert_hiring_signal(s, company)
        s.commit()
        counts["pm_roles"] = len(seen)
        counts["companies_hiring"] = len({
            j.company_id for j in s.exec(select(JobPosting).where(
                JobPosting.source == posting_source, col(JobPosting.closed_at).is_(None),
                JobPosting.is_pm == True)).all()  # noqa: E712
        })

    log.info("searched", errors=len(errors), **counts)
    if errors:
        return StageResult("ok", counts, error=f"{len(errors)} queries failed: "
                                               + "; ".join(errors)[:400])
    return StageResult("ok", counts)
