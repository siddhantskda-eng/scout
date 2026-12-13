"""Founders: the LLM agent reads the company's site, stored news and (when on) pages found
by OpenAI web search, and returns founders with a verbatim evidence quote and source URL.
Unverifiable entries are dropped, not guessed. The agent is told the brand the website
uses when it differs from the stored (often legal) name, e.g. Svava Technologies -> Syfe.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from sqlalchemy import func
from sqlmodel import Session, select

from scout.connectors.news.store import NewsStore
from scout.connectors.web import extract
from scout.connectors.web.fetcher import Fetcher
from scout.db.models import Company, Person, Signal
from scout.emails.generate import first_name
from scout.llm.agent import FounderAgent
from scout.log import get_logger
from scout.stages.base import ItemKey, StageContext, StageResult
from scout.stages.company_size import is_recruiter
from scout.stages.enrich import Enrich


class Founders:
    name = "founders"
    version = "1"
    depends_on = ["enrich"]
    uses_llm = True

    def pending(self, ctx: StageContext) -> list[ItemKey]:
        """Companies with a signal and a known domain, and no founders found yet.

        Companies that already have founders are not searched again: each search costs an
        agent run. Companies where the last search found nobody are tried again. Companies
        in a skipped size band (default 500+), of unknown size, or that are recruitment
        firms are listed and reported as skipped, at no cost."""
        ids = Enrich().pending(ctx)
        with Session(ctx.engine) as s:
            have = set(s.exec(select(Person.company_id)).all())
            return [i for i in ids if int(i) not in have
                    and (c := s.get(Company, int(i))) is not None and c.domain]

    async def process(self, item: ItemKey, ctx: StageContext) -> StageResult:
        log = get_logger(run_id=ctx.run_id, stage=self.name, item_key=item)
        with Session(ctx.engine) as s:
            company = s.get(Company, int(item))
            band = company.size_band if company is not None else None
            confidence = company.size_confidence if company is not None else None
        cfg = ctx.settings.founders
        if band is None and cfg.require_known_size:
            return StageResult("skipped", {"unknown_size": 1},
                               error="company size unknown: founder search is only for "
                                     "companies known to be small (founders.require_known_size)")
        if band in cfg.skip_size_bands:
            return StageResult("skipped", {"too_large": 1},
                               error=f"{band} employees ({confidence} confidence): founder "
                                     "search is for smaller companies (founders.skip_size_bands)")
        if is_recruiter(ctx.settings.data_dir, int(item)):
            return StageResult("skipped", {"recruiters": 1},
                               error="recruitment firm: its founders are not buyers")
        reason = ctx.llm_ready()
        if reason:
            return StageResult("failed", error=reason)
        assert ctx.llm is not None

        with Session(ctx.engine) as s:
            company = s.get(Company, int(item))
            if company is None or not company.domain:
                return StageResult("skipped", error="no company or domain")
            company_id, name, domain = company.id, company.name, company.domain
            market = company.market
            news_urls = s.exec(
                select(Signal.source_url).where(Signal.company_id == company_id,
                                                Signal.type == "funding")
            ).all()
        assert company_id is not None
        news_hosts = {urlsplit(u).netloc.lower() for u in ctx.settings.news.feeds}
        news_hosts |= {urlsplit(u).netloc.lower() for u in news_urls}

        fetcher = Fetcher(ctx.http, ctx.engine, ctx.settings.data_dir / "cache",
                          js_hosts=ctx.settings.fetch.js_hosts,
                          render_empty=ctx.settings.fetch.render_js_when_empty)
        store = NewsStore(ctx.settings.data_dir)
        news_hosts |= {urlsplit(h["url"]).netloc.lower() for h in store.search(name)}
        brand = None
        for home_url in (f"https://{domain}/", f"https://www.{domain}/"):
            home = await fetcher.get(home_url)  # cached by enrich
            if home is not None and home.ok:
                brand = extract.site_name(home.html)
                break
        agent = FounderAgent(ctx.llm, fetcher, ctx.engine, company_id=company_id, company=name,
                             domain=domain, news_hosts=news_hosts, news_store=store,
                             brand=brand, country=market, web=ctx.settings.web_search,
                             max_tool_calls=cfg.max_tool_calls)
        outcome = await agent.run()

        with Session(ctx.engine) as s:
            for v in outcome.kept:
                f = v.founder
                person = s.exec(
                    select(Person).where(Person.company_id == company_id,
                                         func.lower(Person.full_name) == f.full_name.lower())
                ).first() or Person(company_id=company_id, full_name=f.full_name.strip(),
                                    first_name="", evidence_quote="", source_url="")
                person.first_name = first_name(f.full_name, f.given_name)
                person.title = f.title
                person.evidence_quote = f.evidence_quote.strip()
                person.source_url = v.source_url
                person.confirmed = v.confirmed
                person.confidence = v.confidence
                person.role = v.role
                s.add(person)
            s.commit()

        counts = {"founders": sum(v.role == "founder" for v in outcome.kept),
                  "ceos": sum(v.role == "ceo" for v in outcome.kept),
                  "dropped": len(outcome.dropped),
                  "web_searches": agent.searches,
                  "companies_with_founder": 1 if outcome.kept else 0}
        log.info("founders", kept=[v.founder.full_name for v in outcome.kept],
                 dropped_why=outcome.dropped, pages=outcome.pages, **counts)
        return StageResult("ok", counts)
