"""Discover: funding news, cross-company job search, and companies' own job boards.

Items: `news:<feed>` (funding, see stages/funding.py), `search:<source>` (MyCareersFuture,
Workable search; see stages/job_search.py) and, when `hiring.read_job_boards` is on, one
per row of `job_board` (`<ats>:<slug>`). For a board: fetch jobs, keep those in the run's
market locations, flag PM roles, upsert postings, close roles that left the board, check
open PM job links, and summarise them as a hiring signal. Boards come from earlier runs
and from board links that enrich finds on company websites.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterable
from functools import lru_cache
from pathlib import Path

from sqlmodel import Session, col, select

from scout.connectors.base import BoardNotFound, JobRecord
from scout.connectors.jobs import SOURCES, job_sources
from scout.db import repo
from scout.db.models import Company, JobBoard, JobPosting, utcnow
from scout.llm.client import LLMError, Tier
from scout.llm.prompts import load as load_prompt
from scout.llm.schemas import PMRoleCheck
from scout.log import get_logger
from scout.settings import HiringCfg
from scout.stages.base import ItemKey, StageContext, StageResult
from scout.stages.funding import news_sources, process_feed
from scout.stages.job_search import process_search, search_keys

# --- Matching -------------------------------------------------------------


@lru_cache(maxsize=64)
def _phrase_re(phrases: tuple[str, ...]) -> re.Pattern[str]:
    alts = "|".join(re.escape(p.strip().lower()) for p in phrases if p.strip())
    return re.compile(rf"(?<![a-z0-9])(?:{alts})s?(?![a-z0-9])") if alts else re.compile("(?!x)x")


def is_pm_title(title: str, cfg: HiringCfg) -> bool:
    """Whole-word keyword rules: include minus exclude."""
    t = title.lower()
    if not _phrase_re(tuple(cfg.include)).search(t):
        return False
    return not _phrase_re(tuple(cfg.exclude)).search(t)


_PRODUCT_RE = re.compile(r"(?<![a-z0-9])product(?![a-z0-9])")


def is_ambiguous_title(title: str, cfg: HiringCfg) -> bool:
    """Mentions 'product' but neither the include nor the exclude rules decide it."""
    t = title.lower()
    return (
        bool(_PRODUCT_RE.search(t))
        and not is_pm_title(title, cfg)
        and not _phrase_re(tuple(cfg.exclude)).search(t)
    )


class TitleCache:
    """Small-model verdicts on ambiguous titles, cached on disk by prompt version + title."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            self.data: dict[str, bool] = json.loads(path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def get(self, version: str, title: str) -> bool | None:
        return self.data.get(f"{version}|{title.strip().lower()}")

    def put(self, version: str, title: str, value: bool) -> None:
        self.data[f"{version}|{title.strip().lower()}"] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=0, sort_keys=True))
        tmp.replace(self.path)


async def check_ambiguous_titles(ctx: StageContext, titles: list[str]) -> dict[str, bool]:
    """Ask the small model about each ambiguous title (cached). Empty if the LLM is unusable."""
    if not titles or ctx.llm is None or ctx.llm_ready() is not None:
        return {}
    prompt = load_prompt("pm_role_check")
    cache = TitleCache(ctx.settings.data_dir / "cache" / "pm_titles.json")
    out: dict[str, bool] = {}
    for title in dict.fromkeys(titles):
        hit = cache.get(prompt.version, title)
        if hit is None:
            try:
                res = await ctx.llm.parse(tier=Tier.SMALL, prompt=prompt,
                                          input=f"Job title: {title}", schema=PMRoleCheck,
                                          max_output_tokens=300)
            except LLMError as exc:  # budget, refusal, outage: keep the keyword verdict
                get_logger(run_id=ctx.run_id, stage="discover").info(
                    "title_check_stopped", error=repr(exc))
                break
            hit = res.is_product_management_role
            cache.put(prompt.version, title, hit)
        out[title] = hit
    return out


def job_markets(locations: Iterable[str], market_locations: dict[str, list[str]]) -> set[str]:
    """Markets whose configured locations appear (whole word) in any of the job's locations."""
    text = " | ".join(locations).lower()
    return {
        m for m, locs in market_locations.items() if _phrase_re(tuple(locs)).search(text)
    }


# --- Stage ----------------------------------------------------------------


class Discover:
    name = "discover"
    version = "1"
    depends_on: list[str] = []
    uses_llm = False  # the title check is optional and degrades to keyword rules

    def pending(self, ctx: StageContext) -> list[ItemKey]:
        """Funding news feeds first (they create companies), then job search, then boards
        (only with `hiring.read_job_boards`)."""
        keys: list[ItemKey] = []
        signals = ctx.settings.active_signals(ctx.params.signals)
        if "funding" in signals:
            keys += list(news_sources(ctx))
        if "hiring" in signals:  # job search: off when config signals.hiring is false
            keys += search_keys(ctx)
            if ctx.settings.hiring.read_job_boards:
                keys += board_keys(ctx)
        return keys

    async def process(self, item: ItemKey, ctx: StageContext) -> StageResult:
        if item.startswith(("news:", "gnews:", "wp:")):
            feed = news_sources(ctx).get(item)
            if feed is None:
                return StageResult("skipped", error="feed no longer in config")
            return await process_feed(item, feed, ctx)
        if item.startswith("search:"):
            return await process_search(item, ctx)
        return await process_board(item, ctx)


def board_keys(ctx: StageContext) -> list[ItemKey]:
    """`<ats>:<slug>` for every supported board not known to be missing (404)."""
    with Session(ctx.engine) as s:
        boards = s.exec(select(JobBoard).where(JobBoard.status != "not_found")
                        .order_by(col(JobBoard.id))).all()
    return [f"{b.ats}:{b.slug}" for b in boards if b.ats in SOURCES]


async def process_board(item: ItemKey, ctx: StageContext) -> StageResult:
    log = get_logger(run_id=ctx.run_id, stage="discover", item_key=item)
    ats, _, slug = item.partition(":")
    with Session(ctx.engine) as s:
        board = s.exec(select(JobBoard).where(JobBoard.ats == ats, JobBoard.slug == slug)).first()
        if board is None:
            return StageResult("skipped", error="board no longer in job_board")
        board_id, board_company, board_name = board.id, board.company_id, board.name

    source = job_sources(ctx.http).get(ats)
    if source is None:
        log.info("unsupported_ats", ats=ats)
        return StageResult("skipped", error=f"unsupported ATS: {ats}")

    try:
        records = await source.list_jobs(slug)
    except BoardNotFound:
        with Session(ctx.engine) as s:
            if (b := s.get(JobBoard, board_id)) is not None:
                b.status, b.last_checked_at = "not_found", utcnow()
                s.add(b)
                s.commit()
        return StageResult("failed", error=f"{ats} board not found (404): skipped from now on")

    market_locs = ctx.settings.market_locations(ctx.params.markets)
    in_market: list[tuple[JobRecord, set[str], bool]] = []
    for r in records:
        ms = job_markets(r.locations, market_locs)
        if ms:
            in_market.append((r, ms, is_pm_title(r.title, ctx.settings.hiring)))

    unclear = [r.title for r, _, pm in in_market
               if not pm and is_ambiguous_title(r.title, ctx.settings.hiring)]
    verdicts = await check_ambiguous_titles(ctx, unclear)
    in_market = [(r, ms, pm or verdicts.get(r.title, False)) for r, ms, pm in in_market]

    counts = {
        "jobs": len(records),
        "in_market": len(in_market),
        "pm_roles": sum(1 for _, _, pm in in_market if pm),
        "closed": 0,
        "pm_by_llm": sum(1 for r, _, _ in in_market if verdicts.get(r.title)),
    }

    with Session(ctx.engine) as session:
        board = session.get(JobBoard, board_id)
        assert board is not None
        board.status, board.last_checked_at = "ok", utcnow()
        session.add(board)
        company = session.get(Company, board_company) if board_company else None
        if company is None and board_name:
            company = repo.find_company(session, board_name)
        if company is None and not in_market:
            session.commit()
            return StageResult("ok", counts)
        if company is None:
            company = repo.get_or_create_company(session, board_name or slug)
        assert company.id is not None
        board.company_id = company.id

        company.market = _pick_market(in_market, company.market)
        if not company.careers_url:
            company.careers_url = source.careers_url(slug)
        company.updated_at = utcnow()
        session.add(company)

        now = utcnow()
        seen: set[str] = set()
        for r, _, pm in in_market:
            seen.add(r.external_id)
            job = session.exec(
                select(JobPosting).where(
                    JobPosting.source == ats, JobPosting.external_id == r.external_id
                )
            ).first()
            if job is None:
                job = JobPosting(
                    company_id=company.id, source=ats, external_id=r.external_id,
                    title=r.title, job_url=r.job_url, link_status="unchecked",
                )
            elif job.closed_at is not None:  # reposted
                job.closed_at = None
                job.link_status = "unchecked"
            job.title, job.job_url, job.location = r.title, r.job_url, r.location
            job.posted_at, job.is_pm, job.last_seen_at = r.posted_at, pm, now
            session.add(job)

        # Roles that left the board are closed.
        for job in repo.open_jobs(session, company.id, ats):
            if job.external_id not in seen:
                job.closed_at, job.link_status = now, "dead"
                session.add(job)
                counts["closed"] += 1
        session.commit()
        company_id = company.id
        to_check = [
            (j.id, j.job_url) for j in repo.open_jobs(session, company_id, ats) if j.is_pm
        ]

    # Check each open PM job link (HEAD, fallback GET) with no DB transaction open.
    link_status = {job_id: await check_link(ctx, url) for job_id, url in to_check}

    with Session(ctx.engine) as session:
        for job_id, status in link_status.items():
            job = session.get(JobPosting, job_id)
            if job is None:
                continue
            job.link_status = status
            if status == "dead":
                job.closed_at = utcnow()
                counts["closed"] += 1
            session.add(job)
        session.flush()
        company = session.get(Company, company_id)
        if company is not None:
            repo.upsert_hiring_signal(session, company)
        session.commit()
    counts["pm_roles"] = sum(1 for s in link_status.values() if s != "dead")
    counts["companies_hiring"] = 1 if counts["pm_roles"] else 0

    log.info("discovered", **counts)
    return StageResult("ok", counts)


async def check_link(ctx: StageContext, url: str) -> str:
    """ok | dead (404/410) | blocked (robots.txt) | unchecked (other errors)."""
    try:
        resp = await ctx.http.request("HEAD", url)
        if resp is None:
            return "blocked"
        if resp.status_code in (403, 405, 501):
            resp = await ctx.http.request("GET", url)
            if resp is None:
                return "blocked"
    except Exception:  # network trouble is not proof the role closed
        return "unchecked"
    if resp.status_code in (404, 410):
        return "dead"
    return "ok" if resp.status_code < 400 else "unchecked"


def _pick_market(
    in_market: list[tuple[JobRecord, set[str], bool]], current: str | None
) -> str | None:
    pm_votes = Counter(m for _, ms, pm in in_market if pm for m in ms)
    all_votes = Counter(m for _, ms, _ in in_market for m in ms)
    votes = pm_votes or all_votes
    if votes:
        return votes.most_common(1)[0][0]
    return current
