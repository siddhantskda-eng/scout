"""Funding signal for the discover stage: news feeds -> FundingEvent -> company + signal.

Deterministic first: a keyword pre-filter keeps the small model to likely funding stories,
and every extracted round must pass code checks (stage, market, lookback, a verbatim
evidence quote) before it becomes a signal. Each article's extraction is stored, so it is
read and paid for once per prompt version.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import trafilatura
from sqlmodel import Session, select

from scout.connectors.base import Http, NewsItem, NewsSource, RobotsBlocked
from scout.connectors.news.google_news import GoogleNews
from scout.connectors.news.rss import RSSFeed
from scout.connectors.news.store import NewsStore
from scout.connectors.news.wordpress import WordPressSearch
from scout.connectors.web import extract
from scout.connectors.web.fetcher import Fetcher
from scout.db import repo
from scout.db.models import Company, Signal, utcnow
from scout.llm.agent import normalize
from scout.llm.client import BudgetExceeded, LLMError, Tier
from scout.llm.prompts import load as load_prompt
from scout.llm.schemas import FundingEvent
from scout.log import get_logger
from scout.stages.base import StageContext, StageResult

MIN_ARTICLE_CHARS = 400
ARTICLE_CHARS = 12_000

FUNDING_HINT = re.compile(
    r"\b(rais(?:e|es|ed|ing)|funding|fund-?raise|seed|series [a-e]|pre-?seed|secures?|closes?|"
    r"invest(?:s|ment|ed)|backed|round)\b", re.I)

MARKET_ALIASES = {"AE": ["UAE", "U.A.E", "Emirates", "Emirati"], "SG": ["Singaporean"]}

ROUND_LABELS = {"pre-seed": "Pre-seed", "seed": "Seed", "series-a": "Series A",
                "series-b": "Series B", "series-c": "Series C", "other": "Round",
                "undisclosed": "Undisclosed round"}

UNDISCLOSED = "undisclosed"  # unnamed round under signals.undisclosed_round_max_usd
LATE_ROUND = re.compile(r"\b(pre-?ipo|ipo|growth|late[- ]stage|mezzanine|series [c-z])\b", re.I)


# --- sources --------------------------------------------------------------


def news_sources(ctx: StageContext) -> dict[str, NewsSource]:
    """Item key -> source. Keys: 'news:<feed url>', 'gnews:<query>', 'wp:<site>'."""
    http: Http = ctx.http
    news = ctx.settings.news
    out: dict[str, NewsSource] = {f"news:{u}": RSSFeed(http, u) for u in news.feeds}
    for q in news.google_news_queries:
        out[f"gnews:{q}"] = GoogleNews(http, q)
    for site in news.search_sites:
        out[f"wp:{site}"] = WordPressSearch(http, site, news.search_queries)
    return out


def mentions_market(text: str, locations: dict[str, list[str]]) -> bool:
    """The text names a place in a selected market. A full article that names none cannot
    pass the HQ check, so it is skipped before the model is paid to read it."""
    low = text.lower()
    return any(re.search(rf"(?<![a-z]){re.escape(loc.lower())}(?![a-z])", low)
               for m, locs in locations.items() for loc in [*locs, *MARKET_ALIASES.get(m, [])])


# --- pure checks ------------------------------------------------------------


def normalize_round(raw: str | None) -> str | None:
    if not raw:
        return None
    r = re.sub(r"[^a-z0-9 ]", " ", raw.lower().replace("-", " "))
    r = re.sub(r"\s+", " ", r).strip()
    if r.startswith("pre series a") or r.startswith("pre a"):
        return "seed"
    if r.startswith("pre series b"):
        return "series-a"
    if r.startswith(("pre seed", "preseed", "angel")):
        return "pre-seed"
    if r.startswith("seed"):
        return "seed"
    m = re.match(r"series ([a-z])\b", r)
    if m:
        letter = m.group(1)
        return f"series-{letter}" if letter in "ab" else "series-c"
    return "other"


def amount_usd(amount: float | None, currency: str | None, fx: dict[str, float]) -> float | None:
    if amount is None or amount <= 0:
        return None
    cur = (currency or "USD").strip().upper().replace("$", "USD")
    cur = {"US": "USD", "DOLLARS": "USD", "DIRHAMS": "AED", "S": "SGD"}.get(cur, cur)
    rate = fx.get(cur)
    return round(amount * rate, 2) if rate else None


def event_market(event: FundingEvent, article: str, locations: dict[str, list[str]]) -> str | None:
    """Market from the stated HQ city/country, else '<place>-based' in the article opening."""
    def match(text: str) -> str | None:
        low = text.lower()
        for m, locs in locations.items():
            for loc in [*locs, *MARKET_ALIASES.get(m, [])]:
                if re.search(rf"(?<![a-z]){re.escape(loc.lower())}(?![a-z])", low):
                    return m
        return None

    if event.city:
        return match(event.city)
    based = re.findall(r"([A-Z][\w.’' ]{1,30}?)-based", article[:600])
    return match(" ".join(based)) if based else None


def round_date(event: FundingEvent, item: NewsItem) -> str | None:
    for raw in (event.announced_on, item.published_at):
        if raw:
            try:
                return date.fromisoformat(raw[:10]).isoformat()
            except ValueError:
                continue
    return None


@dataclass
class Verdict:
    ok: bool
    reason: str
    market: str | None = None
    round: str | None = None
    date: str | None = None


def qualify(event: FundingEvent, item: NewsItem, article: str, *, allowed_stages: list[str],
            locations: dict[str, list[str]], since: date,
            fx: dict[str, float] | None = None,
            undisclosed_max_usd: float = 0.0) -> Verdict:
    if not event.is_funding_round:
        return Verdict(False, "not a funding round")
    if not event.company or not event.company.strip():
        return Verdict(False, "no company named")
    rnd = normalize_round(event.round)
    if rnd not in allowed_stages:
        usd = amount_usd(event.amount, event.currency, fx or {})
        unnamed = rnd in (None, "other") and not LATE_ROUND.search(event.round or "")
        if unnamed and usd is not None and 0 < usd < undisclosed_max_usd:
            rnd = UNDISCLOSED
        else:
            detail = "" if not unnamed else (
                ", no amount stated" if usd is None
                else f", USD {usd:,.0f} not under {undisclosed_max_usd:,.0f}")
            return Verdict(False, f"stage {event.round or 'unknown'} outside "
                                  f"{allowed_stages[0]}..{allowed_stages[-1]}{detail}")
    when = round_date(event, item)
    if when is None or when < since.isoformat():
        return Verdict(False, f"announced {when or 'on an unknown date'}, outside lookback")
    market = event_market(event, article, locations)
    if market is None:
        return Verdict(False, f"HQ {event.city or 'unknown'} not in selected markets")
    quote = normalize(event.evidence_quote or "")
    if len(quote) < 15 or quote not in normalize(f"{item.title}\n{article}"):
        return Verdict(False, "evidence quote not found in the article")
    return Verdict(True, "qualifies", market, rnd, when)


def summary(event: FundingEvent, rnd: str, usd: float | None) -> str:
    parts = [ROUND_LABELS.get(rnd, "Round")]
    if event.amount:
        parts.append(f"{event.currency or 'USD'} {event.amount:,.0f}")
    text = ", ".join(parts)
    if event.investors:
        text += " · led by " + ", ".join(event.investors[:3])
    return text


def website_domain(event: FundingEvent, article_html: str | None, article_text: str,
                   base_url: str) -> str | None:
    """Company domain only when the article links or states it, and it matches the name."""
    candidates: list[str] = []
    if article_html:
        candidates += extract.external_links(article_html, base_url)
    if event.website and event.website.lower().split("//")[-1].strip("/") in article_text.lower():
        candidates.insert(0, event.website if "//" in event.website else f"https://{event.website}")
    for url in candidates:
        dom = extract.registrable_domain(url)
        if dom and event.company and extract.is_company_site(url) and \
                extract.name_matches_domain(event.company, dom):
            return dom
    return None


# --- per-feed processing ------------------------------------------------------


async def article_text(ctx: StageContext, item: NewsItem) -> tuple[str, str, str | None]:
    """(text, source, html): the full post when the source gave it (WordPress), else the
    article body via trafilatura, else the RSS summary."""
    if item.html is not None and len(item.text) >= MIN_ARTICLE_CHARS:
        return item.text[:ARTICLE_CHARS], "wordpress", item.html
    fetcher = Fetcher(ctx.http, ctx.engine, ctx.settings.data_dir / "cache",
                      js_hosts=ctx.settings.fetch.js_hosts,
                      render_empty=ctx.settings.fetch.render_js_when_empty)
    page = await fetcher.get(item.url)
    if page is not None and page.ok:
        body = trafilatura.extract(page.html, include_comments=False, include_tables=False)
        if body and len(body) >= MIN_ARTICLE_CHARS:
            return body[:ARTICLE_CHARS], "article", page.html
    return f"{item.title}\n{item.text}".strip(), "rss summary", None


async def process_feed(key: str, source: NewsSource, ctx: StageContext) -> StageResult:
    log = get_logger(run_id=ctx.run_id, stage="discover", item_key=key)
    reason = ctx.llm_ready()
    if reason:
        return StageResult("failed", error=f"funding news needs the LLM: {reason}")
    assert ctx.llm is not None

    since = datetime.now(UTC).date() - timedelta(days=round(30.44 * ctx.params.lookback_months))
    try:
        items = await source.items(since)
    except RobotsBlocked as exc:
        return StageResult("failed", error=f"blocked by robots.txt: {exc}. "
                                           "Remove it from config.yaml to silence this.")

    prompt = load_prompt("funding_extract")
    store = NewsStore(ctx.settings.data_dir)
    locations = ctx.settings.market_locations(ctx.params.markets)
    counts = {"news_items": len(items), "news_checked": 0, "funding_rounds": 0,
              "companies_funded": 0}
    funded: set[int] = set()

    for item in items:
        if not FUNDING_HINT.search(f"{item.title} {item.text}"):
            continue
        if item.html is not None and not mentions_market(f"{item.title}\n{item.text}",
                                                         locations):
            counts["outside_markets"] = counts.get("outside_markets", 0) + 1
            continue
        cached = store.get(item.url, prompt.version)
        html: str | None = None
        text_src = ""
        if cached is not None:
            text = cached["article_text"]
            event = FundingEvent.model_validate(cached["event"]) if cached["event"] else None
        else:
            text, text_src, html = await article_text(ctx, item)
            try:
                event = await ctx.llm.parse(
                    tier=Tier.SMALL, prompt=prompt, schema=FundingEvent, max_output_tokens=800,
                    input=f'<article url="{item.url}">\n{item.title}\n\n{text}\n</article>',
                )
            except BudgetExceeded:
                raise
            except LLMError as exc:
                log.info("funding_extract_failed", url=item.url, error=repr(exc))
                continue
            counts["news_checked"] += 1
        if event is None:
            continue
        verdict = qualify(event, item, text, allowed_stages=ctx.settings.stages,
                          locations=locations, since=since, fx=ctx.settings.fx_to_usd,
                          undisclosed_max_usd=ctx.settings.signals.undisclosed_round_max_usd)
        if cached is None:
            store.put(item, prompt_version=prompt.version, article_text=text,
                      text_source=text_src, event=event.model_dump(), verdict=verdict.reason)
        if not verdict.ok:
            log.info("funding_dropped", url=item.url, company=event.company,
                     reason=verdict.reason)
            continue
        assert verdict.round and verdict.date and verdict.market
        domain = website_domain(event, html, text, item.url)
        cid = save_round(ctx, event, item, verdict, domain)
        funded.add(cid)
        counts["funding_rounds"] += 1
        if verdict.round == UNDISCLOSED:
            counts["undisclosed_rounds"] = counts.get("undisclosed_rounds", 0) + 1
        log.info("funding_round", company=event.company, round=verdict.round,
                 market=verdict.market, url=item.url)

    counts["companies_funded"] = len(funded)
    return StageResult("ok", counts)


def save_round(ctx: StageContext, event: FundingEvent, item: NewsItem, v: Verdict,
               domain: str | None) -> int:
    assert event.company and v.round and v.date
    usd = amount_usd(event.amount, event.currency, ctx.settings.fx_to_usd)
    with Session(ctx.engine) as s:
        company = repo.find_company(s, event.company, domain)
        if company is None:
            company = Company(name=event.company.strip(), market=v.market)
            s.add(company)
            s.flush()
        if domain and company.domain is None:
            clash = s.exec(select(Company).where(Company.domain == domain)).first()
            if clash is None:
                company.domain = domain
        company.market = company.market or v.market
        company.hq_city = company.hq_city or event.city
        if company.last_round_date is None or v.date >= company.last_round_date:
            company.last_round_date, company.stage = v.date, v.round
        company.updated_at = utcnow()
        s.add(company)
        s.flush()
        assert company.id is not None
        sig = s.exec(select(Signal).where(Signal.company_id == company.id,
                                          Signal.type == "funding",
                                          Signal.source_url == item.url)).first()
        sig = sig or Signal(company_id=company.id, type="funding", source_url=item.url)
        sig.date, sig.round, sig.amount_usd = v.date, v.round, usd
        sig.summary = summary(event, v.round, usd)
        s.add(sig)
        s.commit()
        return company.id
