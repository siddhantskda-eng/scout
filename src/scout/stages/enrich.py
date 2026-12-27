"""Enrich: company domain, careers page, headcount band and ICP score.

One item per company that carries a signal. Steps:
1. Domain: already known (job search gives the employer's website) > website named on
   the company's job board > name-based guess confirmed by the homepage title > OpenAI web
   search (web_search.find_websites), accepted only if the homepage title or the domain
   matches the name; answers cached 30 days. Domain is the merge key, so a clash merges
   companies.
2. Fetch home, about, team and careers pages (robots.txt respected, cached 14 days).
3. Careers page: a careers link on the company's own site wins over the job-board page.
   Links to a Greenhouse, Lever, Ashby or Workable board on the site (home or careers
   page) are added to `job_board`, so discover reads that board from the next run on.
4. Size band: headcount stated on the website, else the team page, else the balanced
   model's own knowledge (cached 90 days, stages/company_size.py), else the funding stage.
5. ICP score from stage, size, signal recency, PM roles and sector (weights in config).

No database transaction is held across network awaits.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from sqlmodel import Session, col, select

from scout.connectors.base import WebsiteHint
from scout.connectors.jobs import board_from_url, job_sources
from scout.connectors.web import extract
from scout.connectors.web.fetcher import Fetcher, Page
from scout.db import repo
from scout.db.models import Company, JobBoard, JobPosting, Signal, utcnow
from scout.entities import normalize_company_name
from scout.llm.client import LLMError, Tier
from scout.llm.prompts import load as load_prompt
from scout.llm.schemas import SizeEstimate
from scout.log import get_logger
from scout.scoring import (
    ICPInputs,
    SizeEvidence,
    SizeInputs,
    estimate_size,
    icp_score,
    size_from_stage,
)
from scout.stages.base import ItemKey, StageContext, StageResult
from scout.stages.company_size import model_size

WEBSITE_CACHE = "website_search.json"
WEBSITE_TTL_S = 30 * 24 * 3600

GUESS_TLDS = {"SG": [".com", ".sg", ".com.sg", ".io", ".co", ".ai"],
              "AE": [".com", ".ae", ".io", ".co", ".ai"]}


@dataclass
class _Snapshot:
    """What process() reads from the DB before going to the network."""

    company_id: int
    name: str
    market: str | None
    domain: str | None
    stage: str | None
    careers_url: str | None
    pm_roles: int
    pm_titles: list[str]
    boards: list[tuple[str, str]] = field(default_factory=list)  # (ats, slug)
    extra: dict[str, str] = field(default_factory=dict)


class Enrich:
    name = "enrich"
    version = "1"
    depends_on = ["discover"]
    uses_llm = False  # the size reconciliation is optional and degrades to the rules

    def pending(self, ctx: StageContext) -> list[ItemKey]:
        """Companies with an active signal: a funding round and, when job search is on
        (config signals.hiring), an open PM role. Founders and drafts follow this list, so
        with job search off only funded companies are researched."""
        signals = ctx.settings.active_signals(ctx.params.signals)
        with Session(ctx.engine) as s:
            hiring = s.exec(
                select(JobPosting.company_id).where(
                    JobPosting.is_pm == True,  # noqa: E712
                    col(JobPosting.closed_at).is_(None),
                )
            ).all() if "hiring" in signals else []
            funding = s.exec(
                select(Signal.company_id).where(Signal.type == "funding")
            ).all() if "funding" in signals else []
        markets = set(ctx.params.markets)
        ids = sorted(set(hiring) | set(funding))
        with Session(ctx.engine) as s:
            companies = [c for i in ids if (c := s.get(Company, i)) is not None]
            keep = [c.id for c in companies if c.market is None or c.market in markets]
        return [str(i) for i in keep]

    # --- main -------------------------------------------------------------

    async def process(self, item: ItemKey, ctx: StageContext) -> StageResult:
        log = get_logger(run_id=ctx.run_id, stage=self.name, item_key=item)
        snap = self._read(ctx, int(item))
        if snap is None:
            return StageResult("skipped", error="company no longer exists (merged)")

        fetcher = Fetcher(ctx.http, ctx.engine, ctx.settings.data_dir / "cache",
                          js_hosts=ctx.settings.fetch.js_hosts,
                          render_empty=ctx.settings.fetch.render_js_when_empty)
        counts = {"companies": 1, "domains": 0, "sized": 0, "careers_from_site": 0,
                  "boards_found": 0}

        # 1. Domain + homepage URL
        domain, home_url, how = snap.domain, None, "known"
        if domain is None:
            domain, home_url, how = await self._resolve_domain(snap, ctx, fetcher)
            counts["websites_by_search"] = 1 if how == "web search" else 0
        if domain and home_url is None:
            home_url = f"https://{domain}/"

        # 2. Pages
        pages: dict[str, Page] = {}
        site_careers: str | None = None
        board_links: list[str] = [snap.careers_url or ""]
        if domain and home_url:
            home = await fetcher.get(home_url)
            if (home is None or not home.ok) and home_url != f"https://www.{domain}/":
                home = await fetcher.get(f"https://www.{domain}/")
            if home is not None and home.ok:
                pages["home"] = home
                base = home.final_url
                home_links = extract.links(home.html, base)
                board_links += [lk.url for lk in home_links]
                found = extract.site_pages(home_links, domain)
                root = f"{urlsplit(base).scheme}://{urlsplit(base).netloc}"
                for kind, fallback in (("about", "/about"), ("team", "/team")):
                    url = found.get(kind) or f"{root}{fallback}"
                    page = await fetcher.get(url)
                    if page is not None and page.ok:
                        pages[kind] = page
                if found.get("careers"):
                    board_links.append(found["careers"])
                    page = await fetcher.get(found["careers"])
                    if page is not None and page.ok:
                        site_careers = found["careers"]
                        board_links.append(page.final_url)
                        board_links += [lk.url for lk in
                                        extract.links(page.html, page.final_url)]
                        # embedded boards (e.g. Greenhouse's ?for=<slug> script)
                        board_links += re.findall(r"https?://[^\s\"'<>]+", page.html)

        # 3–5. Evidence -> size, flags, score
        text_by_kind = {k: p.text for k, p in pages.items()}
        stated = None
        for kind in ("about", "team", "home"):
            if kind in text_by_kind and (stated := extract.stated_headcount(text_by_kind[kind])):
                break
        team_page = pages.get("team")
        team_count = extract.count_team_members(team_page.html) if team_page else None
        corpus = "\n".join(text_by_kind.values())
        freezone = extract.freezone(corpus) if snap.market == "AE" else None
        sector_match = self._sector_match(corpus, ctx.settings.icp_sectors) if corpus else None

        size_inputs = SizeInputs(
            stated=stated.count if stated else None,
            stated_quote=stated.quote if stated else "",
            team_count=team_count,
        )
        size = estimate_size(size_inputs)
        if size is not None and "evidence conflicts" in size.method:
            size = await reconcile_size(ctx, snap.name, size_inputs) or size
        if size is None:  # the company's own pages say nothing: ask the model (cached)
            answer = await model_size(ctx, snap.company_id, snap.name, domain, snap.market,
                                      snap.pm_titles)
            size = (answer.evidence() if answer else None) or size_from_stage(snap.stage)
            counts["size_by_model"] = 1 if size is not None and answer and answer.known else 0

        # Write
        with Session(ctx.engine) as s:
            company = s.get(Company, snap.company_id)
            if company is None:
                return StageResult("skipped", error="company no longer exists (merged)")
            if domain and company.domain != domain:
                other = s.exec(select(Company).where(Company.domain == domain)).first()
                if other is not None and other.id != company.id:
                    log.info("merge_by_domain", domain=domain, into=other.id)
                    company = repo.merge_companies(s, keep=other, drop=company)
                else:
                    company.domain = domain
            if site_careers:
                company.careers_url = site_careers
                counts["careers_from_site"] = 1
            boards = {b for u in board_links if u and (b := board_from_url(u))}
            for ats, slug in sorted(boards):
                if repo.add_board(s, ats, slug, company.id, found_url=site_careers or home_url):
                    counts["boards_found"] += 1
                    log.info("board_found", ats=ats, slug=slug)
            # Always overwrite, so an estimate from an older rule never lingers.
            company.size_band = size.band if size else None
            company.size_method = size.method if size else None
            company.size_confidence = size.confidence if size else None
            counts["sized"] = 1 if size else 0
            if freezone:
                company.freezone = freezone
            company.icp_score = icp_score(
                ICPInputs(
                    stage=company.stage,
                    size_band=company.size_band,
                    last_signal_date=repo.latest_signal_date(s, company),
                    pm_roles=snap.pm_roles,
                    sector_match=sector_match,
                    lookback_months=ctx.params.lookback_months,
                    allowed_stages=tuple(ctx.settings.stages),
                ),
                ctx.settings.icp_weights,
            )
            company.updated_at = utcnow()
            s.add(company)
            s.flush()
            repo.upsert_hiring_signal(s, company)
            s.commit()
            counts["domains"] = 1 if company.domain else 0

        log.info("enriched", domain=domain, domain_source=how, pages=sorted(pages),
                 size=size.band if size else None, size_detail=size.detail if size else None,
                 freezone=freezone, **counts)
        return StageResult("ok", counts)

    # --- helpers ----------------------------------------------------------

    def _read(self, ctx: StageContext, company_id: int) -> _Snapshot | None:
        with Session(ctx.engine) as s:
            c = s.get(Company, company_id)
            if c is None:
                return None
            jobs = repo.open_jobs(s, company_id)
            pm = [j.title for j in jobs if j.is_pm]
            boards = [(b.ats, b.slug) for b in s.exec(
                select(JobBoard).where(JobBoard.company_id == company_id,
                                       JobBoard.status != "not_found")).all()]
            return _Snapshot(
                company_id=company_id, name=c.name, market=c.market, domain=c.domain,
                stage=c.stage, careers_url=c.careers_url, pm_roles=len(pm), pm_titles=pm,
                boards=boards,
            )

    async def _resolve_domain(
        self, snap: _Snapshot, ctx: StageContext, fetcher: Fetcher
    ) -> tuple[str | None, str | None, str]:
        sources = job_sources(ctx.http)
        for ats, slug in snap.boards:
            source = sources.get(ats)
            if source is None:
                continue
            try:
                hints = await source.website_hints(slug)
            except Exception as exc:  # board hiccup: fall through to guessing
                get_logger(stage=self.name).info("website_hints_failed", error=repr(exc))
                hints = []
            chosen = choose_website(snap.name, hints)
            if chosen:
                return extract.registrable_domain(chosen), chosen, f"{ats} board"

        for domain in guess_domains(snap.name, snap.market):
            page = await fetcher.get(f"https://{domain}/")
            if page is not None and page.ok and title_matches(snap.name, page.html):
                return domain, f"https://{domain}/", "name guess (title match)"
        found = await search_website(ctx, snap.company_id, snap.name, snap.market, fetcher)
        if found:
            return found[0], found[1], "web search"
        return None, None, "not found"

    @staticmethod
    def _sector_match(text: str, sectors: list[str]) -> bool | None:
        if not sectors:
            return None
        low = text.lower()
        return any(re.search(rf"\b{re.escape(s.lower())}\b", low) for s in sectors)


async def reconcile_size(
    ctx: StageContext, company: str, inputs: SizeInputs
) -> SizeEvidence | None:
    """Small-model reconciliation of conflicting size evidence; None keeps the rule result."""
    if ctx.llm is None or ctx.llm_ready() is not None:
        return None
    lines = [f"- {e.method}: {e.band} ({e.detail})" for e in inputs.evidence]
    try:
        est = await ctx.llm.parse(
            tier=Tier.SMALL, prompt=load_prompt("size_reconcile"),
            input=f"Company: {company}\nEvidence:\n" + "\n".join(lines),
            schema=SizeEstimate, max_output_tokens=400,
        )
    except LLMError as exc:
        get_logger(run_id=ctx.run_id, stage="enrich").info("size_reconcile_failed",
                                                           error=repr(exc))
        return None
    method = est.method.strip()[:60] or "reconciled"
    return SizeEvidence(est.band, f"{method} (reconciled)", est.confidence, est.evidence_quote)


def _website_cache(data_dir: Path) -> dict[str, dict[str, object]]:
    try:
        data = json.loads((data_dir / "cache" / WEBSITE_CACHE).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _store_website(data_dir: Path, company_id: int, domain: str | None) -> None:
    path = data_dir / "cache" / WEBSITE_CACHE
    data = _website_cache(data_dir)
    data[str(company_id)] = {"domain": domain, "at": time.time()}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
    tmp.replace(path)


async def search_website(
    ctx: StageContext, company_id: int, name: str, market: str | None, fetcher: Fetcher
) -> tuple[str, str] | None:
    """(domain, homepage URL) from OpenAI web search, or None. A candidate is accepted only
    if its homepage title names the company or its domain matches the name. Answers,
    including "not found", are cached for 30 days so each run does not pay again."""
    cfg = ctx.settings.web_search
    if not cfg.find_websites or ctx.llm is None or ctx.llm_ready() is not None:
        return None
    data_dir = ctx.settings.data_dir
    entry = _website_cache(data_dir).get(str(company_id))
    if entry is not None and time.time() - float(str(entry.get("at", 0))) < WEBSITE_TTL_S:
        dom = entry.get("domain")
        return (str(dom), f"https://{dom}/") if dom else None
    locations = ctx.settings.market_locations([market] if market else None)
    where = ", ".join(locations.get(market or "", [])) or "Singapore or the UAE"
    try:
        result = await ctx.llm.web_search(
            tier=Tier.SMALL, prompt=load_prompt("web_search"),
            query=f'What is the official website of the company "{name}" ({where})? '
                  "Give its homepage URL.",
            blocked_domains=cfg.blocked_domains, country=market)
    except LLMError as exc:
        get_logger(run_id=ctx.run_id, stage="enrich").info("website_search_failed",
                                                           error=repr(exc))
        return None
    domains = [d for u in result.urls if extract.is_company_site(u)
               and (d := extract.registrable_domain(u))]
    for dom in list(dict.fromkeys(domains))[:4]:
        for url in (f"https://{dom}/", f"https://www.{dom}/"):
            page = await fetcher.get(url)
            if page is not None and page.ok:
                if title_matches(name, page.html) or extract.name_matches_domain(name, dom):
                    _store_website(data_dir, company_id, dom)
                    return dom, url
                break
    _store_website(data_dir, company_id, None)
    return None


def choose_website(company: str, hints: list[WebsiteHint]) -> str | None:
    """A hint whose domain matches the company name wins; else the first structural hint."""
    for h in hints:
        dom = extract.registrable_domain(h.url)
        if dom and extract.name_matches_domain(company, dom):
            return h.url
    return next((h.url for h in hints if h.structural), None)


def guess_domains(company: str, market: str | None) -> list[str]:
    """'PRISM+' -> prismplus.com, prismplus.sg, ..., then prism.com, prism.sg, ..."""
    variants = [normalize_company_name(company.replace("+", " plus").replace("&", " and ")),
                normalize_company_name(company)]
    tlds = GUESS_TLDS.get(market or "", GUESS_TLDS["SG"])
    names = [v for v in dict.fromkeys(variants) if len(v) >= 3]
    return [f"{n}{tld}" for n in names for tld in tlds]


def title_matches(company: str, html: str) -> bool:
    """The homepage title names the company. Names with symbols ('PRISM+', 'Coins.ph')
    must appear as written, so a guess like prism.com cannot pass for PRISM+."""
    title = extract.title(html).lower()
    if re.search(r"[^a-z0-9\s]", company.lower()):
        literal = re.sub(r"\s+", "", company.lower())
        return literal in re.sub(r"\s+", "", title)
    name = normalize_company_name(company)
    return len(name) >= 3 and name in re.sub(r"[^a-z0-9]", "", title)
