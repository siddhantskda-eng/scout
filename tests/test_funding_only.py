"""Funding-only research (27 Dec 2026): undisclosed rounds, WordPress site search, skipping
articles outside the markets, and job search switched off. Synthetic data, fake OpenAI."""

from datetime import date

import pytest
import respx
from sqlmodel import Session, select

import scout.pipeline.runner as runner
from scout import pipeline
from scout.connectors.base import Http, NewsItem, RobotsBlocked
from scout.connectors.news.wordpress import WordPressSearch
from scout.db import repo
from scout.db.models import Company, JobPosting, Signal
from scout.llm.schemas import FundingEvent
from scout.scoring import ICPInputs, icp_components
from scout.settings import NewsCfg
from scout.stages.base import RunParams, StageContext
from scout.stages.discover import Discover
from scout.stages.enrich import Enrich
from scout.stages.funding import qualify
from tests.fake_llm import FakeClient, FakeResponses, response

LOCS = {"SG": ["Singapore"], "AE": ["Dubai", "Abu Dhabi", "United Arab Emirates"]}
FX = {"USD": 1.0, "SGD": 0.75}
STAGES = ["pre-seed", "seed", "series-a", "series-b"]
ITEM = NewsItem(title="Acme Pay raises $4M", url="https://news.example/a",
                published_at="2026-11-30", text="")
TEXT = "Singapore-based Acme Pay has raised US$4 million to expand across the region."


def event(**kw) -> FundingEvent:
    base = dict(is_funding_round=True, company="Acme Pay", website=None, round="other",
                amount=4_000_000, currency="USD", announced_on="2026-11-30", city="Singapore",
                investors=[], evidence_quote="Acme Pay has raised US$4 million to expand")
    base.update(kw)
    return FundingEvent(**base)


def _q(ev: FundingEvent):
    return qualify(ev, ITEM, TEXT, allowed_stages=STAGES, locations=LOCS,
                   since=date(2026, 1, 1), fx=FX, undisclosed_max_usd=30_000_000)


@pytest.mark.parametrize("kw, ok, why", [
    ({}, True, ""),                                           # unnamed, $4M: kept
    ({"round": None}, True, ""),                              # no round field at all
    ({"amount": 5_000_000, "currency": "SGD"}, True, ""),     # SGD 5M = USD 3.75M
    ({"amount": 60_000_000}, False, "not under"),             # too big
    ({"amount": None}, False, "no amount stated"),            # cannot tell the size
    ({"round": "pre-IPO"}, False, "outside"),                 # late stage by name
    ({"round": "Series C", "amount": 10_000_000}, False, "outside"),  # a named round decides
])
def test_undisclosed_rounds(kw, ok, why) -> None:
    v = _q(event(**kw))
    assert v.ok is ok, v.reason
    if ok:
        assert v.round == "undisclosed"
    else:
        assert why in v.reason


def test_named_rounds_are_unchanged() -> None:
    assert _q(event(round="seed")).round == "seed"


def test_undisclosed_stage_scores_like_an_early_round() -> None:
    comps = icp_components(ICPInputs(stage="undisclosed", size_band="11–50",
                                     last_signal_date=None, pm_roles=0, sector_match=None))
    assert comps["stage"] == pytest.approx(0.6)


def _post(i: int, title: str, body: str) -> dict:
    return {"link": f"https://e27.example/p{i}", "date": f"2026-11-0{i % 9 + 1}T10:00:00",
            "title": {"rendered": title}, "content": {"rendered": f"<p>{body}</p>"}}


async def test_wordpress_search_pages_and_dedupes() -> None:
    http = Http(rps=1000, backoff_base=0)
    src = WordPressSearch(http, "e27.example", ["raises", "funding"])
    with respx.mock(assert_all_called=False) as router:
        router.get("https://e27.example/robots.txt").respond(404)
        pages = {
            ("raises", "1"): ([_post(1, "A raises", "x"), _post(2, "B raises", "y")], 2),
            ("raises", "2"): ([_post(3, "C raises", "z")], 2),
            ("funding", "1"): ([_post(2, "B raises", "y")], 1),  # duplicate of p2
        }

        def reply(request):
            q, p = request.url.params["search"], request.url.params["page"]
            posts, total = pages[(q, p)]
            assert request.url.params["after"] == "2026-01-01T00:00:00"
            return respx.MockResponse(200, json=posts, headers={"x-wp-totalpages": str(total)})

        router.get(url__startswith="https://e27.example/wp-json/wp/v2/posts").mock(
            side_effect=reply)
        items = await src.items(date(2026, 1, 1))
    await http.aclose()
    assert [i.url for i in items] == [f"https://e27.example/p{n}" for n in (1, 2, 3)]
    assert items[0].html == "<p>x</p>" and items[0].source == "wordpress:e27.example"


async def test_wordpress_search_respects_robots() -> None:
    http = Http(rps=1000, backoff_base=0)
    with respx.mock(assert_all_called=False) as router:
        router.get("https://blocked.example/robots.txt").respond(
            200, text="User-agent: *\nDisallow: /wp-json/\n")
        with pytest.raises(RobotsBlocked):
            await WordPressSearch(http, "blocked.example", ["raises"]).items(date(2026, 1, 1))
    await http.aclose()


LONG = "The startup builds payment tools for small merchants. " * 12


def test_site_search_end_to_end(settings, engine, monkeypatch) -> None:
    """Full posts from site search: one outside the markets is skipped before the model,
    an unnamed $4M round in Singapore is kept as 'undisclosed'; no article is fetched."""
    settings.signals.hiring = False
    settings.news = NewsCfg(feeds=[], search_sites=["e27.example"], search_queries=["raises"])
    posts = [
        _post(1, "Acme Pay raises $4M", "Singapore-based Acme Pay has raised US$4 million "
                                         f"to expand across the region. {LONG}"),
        _post(2, "Kerb raises $2M", f"Jakarta-based Kerb has raised US$2 million. {LONG}"),
    ]

    def extract(kw):
        assert "Acme Pay" in kw["input"][1]["content"]  # Kerb never reaches the model
        return response(parsed=event(
            evidence_quote="Singapore-based Acme Pay has raised US$4 million to expand"))

    fake = FakeResponses(parse_fn=extract)
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    with respx.mock(assert_all_called=True) as router:
        router.get("https://e27.example/robots.txt").respond(404)
        router.get(url__startswith="https://e27.example/wp-json/wp/v2/posts").respond(
            200, json=posts, headers={"x-wp-totalpages": "1"})
        run_id = pipeline.start_run(
            RunParams(signals=["funding", "hiring"]), settings=settings, engine=engine,
            background=False, stages=["discover"])
    prog = repo.run_progress(engine, run_id)["discover"]
    assert set(dict(prog.errors)) == set()
    assert prog.counts["funding_rounds"] == 1 and prog.counts["undisclosed_rounds"] == 1
    assert prog.counts["outside_markets"] == 1
    assert len(fake.parse_calls) == 1
    with Session(engine) as s:
        company = s.exec(select(Company)).one()
        sig = s.exec(select(Signal)).one()
    assert (company.name, company.stage, company.market) == ("Acme Pay", "undisclosed", "SG")
    assert sig.summary.startswith("Undisclosed round")


def _ctx(settings, engine, signals=("funding", "hiring")) -> StageContext:
    return StageContext(settings=settings, engine=engine, http=None,  # type: ignore[arg-type]
                        run_id=0, params=RunParams(signals=list(signals)))


def test_job_search_off_means_funding_only(settings, engine) -> None:
    settings.hiring.search_sources = ["mycareersfuture"]
    settings.news = NewsCfg(feeds=["https://news.example/feed"], search_sites=["e27.example"])
    with Session(engine) as s:
        hiring_only = Company(name="Hiring Co", market="SG")
        funded = Company(name="Funded Co", market="SG")
        s.add(hiring_only)
        s.add(funded)
        s.commit()
        s.add(JobPosting(company_id=hiring_only.id, source="mycareersfuture", external_id="1",
                         title="Product Manager", job_url="https://x/1", is_pm=True))
        s.add(Signal(company_id=funded.id, type="funding", source_url="https://n/1",
                     date="2026-12-01", round="seed"))
        s.commit()
        ids = {c.name: str(c.id) for c in s.exec(select(Company)).all()}

    settings.signals.hiring = True
    assert any(k.startswith("search:") for k in Discover().pending(_ctx(settings, engine)))
    assert set(Enrich().pending(_ctx(settings, engine))) == set(ids.values())

    settings.signals.hiring = False  # even when a run asks for hiring
    keys = Discover().pending(_ctx(settings, engine))
    assert keys == ["news:https://news.example/feed", "wp:e27.example"]
    assert Enrich().pending(_ctx(settings, engine)) == [ids["Funded Co"]]
    assert settings.active_signals(["funding", "hiring"]) == ["funding"]

    assert repo.results(engine, repo.ResultFilters(funding_only=True))["company"].tolist() == \
        ["Funded Co"]
    assert repo.results_summary(engine, funding_only=True) == (0, 1)
    assert repo.results_summary(engine) == (0, 2)
