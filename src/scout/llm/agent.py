"""Founder agent: a function-calling loop with read-only tools, capped at
`founders.max_tool_calls` (default 8).

Tools read the company's own domain, known news domains and, when web search is on, pages
that OpenAI's web search returned for this company (never login-walled sites). Search
answers are only leads: after the loop, each founder must pass two guards or is dropped:
the evidence quote appears verbatim (after whitespace normalisation) in a page the agent
fetched, and the person's name appears in the quote. Names found on two independent
domains are marked confirmed.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from scout.connectors.news.store import NewsStore
from scout.connectors.web import extract
from scout.connectors.web.fetcher import Fetcher
from scout.db.models import Signal
from scout.llm.client import LLM, Tier, Tool
from scout.llm.prompts import load
from scout.llm.schemas import Founder, FounderList
from scout.settings import WebSearchCfg

MAX_TOOL_CALLS = 8
PAGE_CHARS = 8000
KEEP_CHARS = 200_000  # page text kept for the quote check (the model sees PAGE_CHARS)
LEAD_RE = re.compile(r"\b(co-?founders?|founded|founder|ceo|chief executive|managing director)\b",
                     re.I)
SITE_PAGE_WORDS = ("about", "team", "company", "leadership", "founder", "people", "story",
                   "press", "news", "media", "who-we-are", "management")

_NO_ARGS: dict[str, Any] = {"type": "object", "properties": {}, "required": [],
                            "additionalProperties": False}


_PLAIN: dict[str, str | int | None] = {"’": "'", "‘": "'", "“": '"', "”": '"',
                                      "–": "-", "—": "-", "\u00a0": " "}


def normalize(text: str) -> str:
    """Whitespace collapsed, typographic quotes and dashes made plain, NFKC, lowercase."""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(str.maketrans(_PLAIN))
    return re.sub(r"\s+", " ", text).strip().lower()


CEO_RE = re.compile(r"\b(ceo|chief executive|managing director)\b", re.I)


def excerpt(text: str, limit: int = PAGE_CHARS) -> str:
    """The start of a long page plus the passages that mention founders or a CEO, so a
    name deep in a news article still reaches the model. Short pages are returned whole."""
    if len(text) <= limit:
        return text
    head = limit // 2
    parts = [text[:head]]
    used, last_end = head, head
    for m in LEAD_RE.finditer(text, head):
        start, end = max(m.start() - 300, last_end), min(m.end() + 300, len(text))
        if start >= end:
            continue
        if used + (end - start) + 5 > limit:
            break
        parts.append(text[start:end])
        used += end - start + 5
        last_end = end
    return "\n[...]\n".join(parts)


def blocked(url: str, domains: list[str]) -> bool:
    host = urlsplit(url).netloc.lower()
    return any(host == d or host.endswith("." + d) for d in domains)


def name_in(name: str, text: str) -> bool:
    n, t = normalize(name), normalize(text)
    if n and n in t:
        return True
    parts = [p for p in re.split(r"[\s\-]+", n) if len(p) > 1]
    return bool(parts) and all(re.search(rf"\b{re.escape(p)}\b", t) for p in parts)


@dataclass
class VerifiedFounder:
    founder: Founder
    source_url: str
    confirmed: bool
    confidence: float
    role: str = "founder"  # founder | ceo (named CEO, no founder found)


@dataclass
class AgentOutcome:
    kept: list[VerifiedFounder]
    dropped: list[tuple[str, str]]  # (name, reason)
    pages: list[str] = field(default_factory=list)


class FounderAgent:
    def __init__(
        self,
        llm: LLM,
        fetcher: Fetcher,
        engine: Engine,
        *,
        company_id: int,
        company: str,
        domain: str,
        news_hosts: set[str],
        news_store: NewsStore | None = None,
        brand: str | None = None,
        country: str | None = None,
        web: WebSearchCfg | None = None,
        max_tool_calls: int = MAX_TOOL_CALLS,
    ) -> None:
        self.llm = llm
        self.fetcher = fetcher
        self.engine = engine
        self.company_id = company_id
        self.company = company
        self.domain = domain
        self.news_hosts = news_hosts
        self.news_store = news_store
        self.brand = brand
        self.country = country
        self.web = web  # None or .founders false: no web search tool
        self.max_tool_calls = max_tool_calls
        self.searches = 0
        self.search_domains: set[str] = set()  # domains web search returned for this company
        self.pages: dict[str, str] = {}  # url -> page text (the model saw an excerpt)

    # --- tools ------------------------------------------------------------

    @property
    def blocked_domains(self) -> list[str]:
        return self.web.blocked_domains if self.web else []

    def allowed(self, url: str) -> bool:
        if not url.startswith(("http://", "https://")) or blocked(url, self.blocked_domains):
            return False
        host = urlsplit(url).netloc.lower()
        dom = extract.registrable_domain(url) or ""
        return (dom == self.domain or host in self.news_hosts or dom in self.news_hosts
                or dom in self.search_domains)

    async def list_site_pages(self, _args: dict[str, Any]) -> str:
        home_url = f"https://{self.domain}/"
        page = await self.fetcher.get(home_url)
        if page is None or not page.ok:
            home_url = f"https://www.{self.domain}/"
            page = await self.fetcher.get(home_url)
        if page is None or not page.ok:
            return json.dumps({"error": "homepage unavailable", "pages": []})
        self.pages[home_url] = page.text[:KEEP_CHARS]
        links = []
        for link in extract.links(page.html, page.final_url):
            if extract.registrable_domain(link.url) != self.domain:
                continue
            path = urlsplit(link.url).path.lower()
            text = link.text.lower()
            if any(w in path or w in text for w in SITE_PAGE_WORDS):
                links.append({"url": link.url, "text": link.text})
        uniq = list({x["url"]: x for x in links}.values())[:30]
        return json.dumps({"homepage": home_url, "pages": uniq})

    async def fetch_page(self, args: dict[str, Any]) -> str:
        url = str(args.get("url", "")).strip()
        if not self.allowed(url):
            return (f"Not allowed: only {self.domain}, known news sites and pages returned by "
                    "web_search can be fetched (never login-walled sites).")
        page = await self.fetcher.get(url)
        if page is None:
            return "Page unavailable (blocked by robots.txt or unreachable)."
        if not page.ok:
            return f"Page returned HTTP {page.status}."
        self.pages[url] = page.text[:KEEP_CHARS]
        return f'<page url="{url}">\n{excerpt(page.text)}\n</page>'

    async def web_search(self, args: dict[str, Any]) -> str:
        assert self.web is not None
        if self.searches >= self.web.max_per_company:
            return "No searches left for this company: fetch a page or submit."
        query = str(args.get("query", "")).strip()[:300]
        if not query:
            return "Give a query."
        self.searches += 1
        result = await self.llm.web_search(
            tier=Tier.SMALL, prompt=load("web_search"), query=query,
            blocked_domains=self.blocked_domains, country=self.country)
        urls = [u for u in result.urls if not blocked(u, self.blocked_domains)][:10]
        self.search_domains |= {d for u in urls if (d := extract.registrable_domain(u))}
        return json.dumps({
            "answer": result.text[:2000],
            "sources": urls,
            "note": "Leads only: fetch a source with fetch_page and quote that page.",
        })

    async def search_news(self, _args: dict[str, Any]) -> str:
        with Session(self.engine) as s:
            rows = s.exec(
                select(Signal).where(Signal.company_id == self.company_id,
                                     Signal.type == "funding")
            ).all()
        items = [{"summary": r.summary, "url": r.source_url, "date": r.date} for r in rows]
        if self.news_store is not None:
            seen = {i["url"] for i in items}
            items += [h for h in self.news_store.search(self.company) if h["url"] not in seen]
        if not items:
            return json.dumps({"items": [], "note": "No stored news for this company."})
        return json.dumps({"items": items})

    def tools(self) -> list[Tool]:
        return [
            Tool("list_site_pages",
                 "List links on the company homepage that look like about, team, leadership "
                 "or press pages.", _NO_ARGS, self.list_site_pages),
            Tool("fetch_page",
                 f"Fetch the text of a page on {self.domain} or a known news site "
                 f"(first {PAGE_CHARS} characters).",
                 {"type": "object", "properties": {"url": {"type": "string"}},
                  "required": ["url"], "additionalProperties": False},
                 self.fetch_page),
            Tool("search_news", "Funding news already stored for this company.", _NO_ARGS,
                 self.search_news),
            *([Tool("web_search",
                    "Search the web (news, interviews, startup databases). Returns a short "
                    "answer and source URLs you may then fetch. Name the company and its "
                    "website in the query.",
                    {"type": "object", "properties": {"query": {"type": "string"}},
                     "required": ["query"], "additionalProperties": False},
                    self.web_search)] if self.web is not None and self.web.founders else []),
        ]

    # --- run + guards -----------------------------------------------------

    async def run(self) -> AgentOutcome:
        prompt = load("founders")
        result = await self.llm.agent(
            tier=Tier.BALANCED, prompt=prompt,
            input=self.task(),
            tools=self.tools(), schema=FounderList, submit_name="submit_founders",
            submit_description="Submit the founders you found with evidence. Ends the task.",
            max_steps=self.max_tool_calls,
        )
        return self.verify(result)

    def task(self) -> str:
        lines = [f"Company: {self.company}", f"Website: https://{self.domain}/"]
        if self.brand and normalize(self.brand) != normalize(self.company):
            lines.append(f"Brand on its website: {self.brand} (the company may be known by "
                         "this name)")
        lines.append(f"Tool calls allowed, including submit_founders: {self.max_tool_calls}")
        return "\n".join(lines)

    def verify(self, result: FounderList) -> AgentOutcome:
        kept: dict[str, VerifiedFounder] = {}
        dropped: list[tuple[str, str]] = []
        norm_pages = {url: normalize(text) for url, text in self.pages.items()}
        for f in result.founders:
            name = f.full_name.strip()
            role = "founder" if f.is_founder else "ceo" if f.is_ceo else ""
            if not role:
                dropped.append((name, "not described as a founder or CEO"))
                continue
            if role == "ceo" and not CEO_RE.search(f.evidence_quote):
                dropped.append((name, "CEO quote does not give the CEO title"))
                continue
            quote = normalize(f.evidence_quote)
            if len(quote) < 8:
                dropped.append((name, "evidence quote too short"))
                continue
            if not name_in(name, f.evidence_quote):
                dropped.append((name, "name not in evidence quote"))
                continue
            # The quote must be on the cited page; accept another fetched page if it is there.
            source = f.source_url if quote in norm_pages.get(f.source_url, "") else next(
                (u for u, t in norm_pages.items() if quote in t), None)
            if source is None:
                dropped.append((name, "evidence quote not found in any fetched page"))
                continue
            domains = {extract.registrable_domain(u) for u, t in self.pages.items()
                       if name_in(name, t)}
            confirmed = len({d for d in domains if d}) >= 2
            key = normalize(name)
            if key not in kept:
                kept[key] = VerifiedFounder(f, source, confirmed, 0.9 if confirmed else 0.7,
                                            role)
        people = list(kept.values())
        founders = [v for v in people if v.role == "founder"]
        if founders:  # a CEO is only a stand-in when no founder is named
            dropped += [(v.founder.full_name, "CEO not needed: a founder was found")
                        for v in people if v.role == "ceo"]
            people = founders
        elif len(people) > 1:  # one CEO per company
            dropped += [(v.founder.full_name, "only one CEO kept") for v in people[1:]]
            people = people[:1]
        return AgentOutcome(kept=people, dropped=dropped, pages=list(self.pages))
