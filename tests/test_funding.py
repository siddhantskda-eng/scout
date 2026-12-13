"""Funding news: feed parsing, pure checks, and the discover stage end to end (fake LLM)."""

from datetime import date
from pathlib import Path

import pytest
import respx
from sqlmodel import Session, select

import scout.pipeline.runner as runner
from scout import pipeline
from scout.connectors.base import NewsItem
from scout.connectors.news.google_news import GoogleNews
from scout.connectors.news.rss import parse_feed
from scout.connectors.news.store import NewsStore
from scout.db import repo
from scout.db.models import Company, Signal
from scout.llm.schemas import FundingEvent
from scout.settings import NewsCfg
from scout.stages.funding import (
    amount_usd,
    event_market,
    normalize_round,
    qualify,
    website_domain,
)
from tests.fake_llm import FakeClient, FakeResponses, response

FIX = Path(__file__).parent / "fixtures" / "news"
FEED = (FIX / "feed.xml").read_bytes()
ARTICLE = (FIX / "acme_article.html").read_text()
LOCS = {"SG": ["Singapore"], "AE": ["Dubai", "Abu Dhabi", "United Arab Emirates"]}


def event(**kw) -> FundingEvent:
    base = dict(is_funding_round=True, company="Acme Pay", website=None, round="seed",
                amount=3_000_000, currency="USD", announced_on="2026-11-30", city="Singapore",
                investors=["Example Ventures"],
                evidence_quote="Acme Pay has raised US$3 million in a seed round")
    base.update(kw)
    return FundingEvent(**base)


ITEM = NewsItem(title="Acme Pay raises $3M", url="https://news.example/a",
                published_at="2026-11-30", text="")
TEXT = "Singapore-based Acme Pay has raised US$3 million in a seed round led by X."


def test_parse_feed_and_lookback() -> None:
    items = parse_feed(FEED, "feed", since=date(2026, 6, 1))
    assert [i.url for i in items][:2] == ["https://news.example/acme-pay-seed",
                                          "https://news.example/dune-series-c"]
    assert "https://news.example/old" not in {i.url for i in items}
    assert items[0].published_at == "2026-11-30"
    assert items[0].text.startswith("Singapore-based Acme Pay")


@pytest.mark.parametrize(("raw", "norm"), [
    ("Seed", "seed"), ("pre-seed", "pre-seed"), ("Pre-Series A", "seed"),
    ("Series A extension", "series-a"), ("series-b", "series-b"), ("Series D", "series-c"),
    ("strategic", "other"), (None, None),
])
def test_normalize_round(raw, norm) -> None:
    assert normalize_round(raw) == norm


def test_amount_usd() -> None:
    fx = {"USD": 1.0, "AED": 0.2723}
    assert amount_usd(3_000_000, "USD", fx) == 3_000_000
    assert amount_usd(10_000_000, "aed", fx) == 2_723_000
    assert amount_usd(5, "XYZ", fx) is None
    assert amount_usd(None, "USD", fx) is None


def test_event_market() -> None:
    assert event_market(event(city="Singapore"), "", LOCS) == "SG"
    assert event_market(event(city="Abu Dhabi, UAE"), "", LOCS) == "AE"
    assert event_market(event(city="UAE"), "", LOCS) == "AE"
    assert event_market(event(city="Riyadh"), "", LOCS) is None
    assert event_market(event(city=None), "Dubai-based Dune Labs said", LOCS) == "AE"
    assert event_market(event(city="Dubai"), "", {"SG": ["Singapore"]}) is None


def test_qualify_rules() -> None:
    kw = dict(allowed_stages=["pre-seed", "seed", "series-a", "series-b"], locations=LOCS,
              since=date(2026, 1, 1))
    assert qualify(event(), ITEM, TEXT, **kw).ok
    assert qualify(event(is_funding_round=False), ITEM, TEXT, **kw).reason == \
        "not a funding round"
    assert "outside" in qualify(event(round="Series C"), ITEM, TEXT, **kw).reason
    assert "lookback" in qualify(event(announced_on="2025-03-01"), ITEM, TEXT, **kw).reason
    assert "markets" in qualify(event(city="Riyadh"), ITEM, TEXT, **kw).reason
    bad = event(evidence_quote="Acme Pay raised fifty million dollars from SoftBank")
    assert qualify(bad, ITEM, TEXT, **kw).reason == "evidence quote not found in the article"


def test_website_domain_only_when_linked_and_matching() -> None:
    assert website_domain(event(), ARTICLE, "", "https://news.example/a") == "acmepay.sg"
    # LLM-claimed website not in the article: ignored
    assert website_domain(event(website="acme.io"), None, TEXT, "https://news.example/a") is None
    # stated in the text: accepted
    assert website_domain(event(website="acmepay.sg"), None, "see acmepay.sg for more",
                          "https://news.example/a") == "acmepay.sg"


def test_google_news_url_and_store_search(tmp_path) -> None:
    url = GoogleNews(None, '"raises" seed Singapore').url(date(2026, 11, 7))  # type: ignore[arg-type]
    assert url.startswith("https://news.google.com/rss/search?q=%22raises%22+seed+Singapore")
    store = NewsStore(tmp_path)
    store.put(ITEM, prompt_version="v1", article_text=TEXT, text_source="rss summary",
              event=event().model_dump(), verdict="qualifies")
    assert store.get(ITEM.url, "v1") is not None
    assert store.get(ITEM.url, "v2") is None  # new prompt version re-extracts
    assert [h["url"] for h in store.search("Acme Pay Pte Ltd")] == [ITEM.url]


# --- discover end to end ----------------------------------------------------------


def _extract(kw):
    text = kw["input"][1]["content"]
    if "acme-pay-seed" in text:
        return response(parsed=event(
            evidence_quote="Singapore-based payments startup Acme Pay has raised US$3 million "
                           "in a seed round led by Example Ventures"))
    if "dune-series-c" in text:
        return response(parsed=event(company="Dune Labs", round="Series C", city="Dubai",
                                     evidence_quote="Dune Labs raised $80M in a Series C."))
    if "sand-seed" in text:
        return response(parsed=event(company="Sand Co", city="Riyadh",
                                     evidence_quote="Riyadh-based Sand Co raised SAR 5M."))
    raise AssertionError(f"unexpected extraction call: {text[:80]}")


def test_discover_funding_end_to_end(settings, engine, monkeypatch) -> None:
    settings.news = NewsCfg(feeds=["https://news.example/feed"],
                            google_news_queries=['"raises" seed Singapore'])
    fake = FakeResponses(parse_fn=_extract)
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    with respx.mock(assert_all_called=False) as router:
        router.get("https://news.example/robots.txt").respond(404)
        router.get("https://news.google.com/robots.txt").respond(
            200, text="User-agent: *\nDisallow: /\nAllow: /topics/\n")
        router.get("https://news.example/feed").respond(
            200, headers={"content-type": "application/rss+xml"}, content=FEED)
        router.get("https://news.example/acme-pay-seed").respond(
            200, headers={"content-type": "text/html"}, text=ARTICLE)
        router.get(url__regex=r"https://news\.example/(dune|sand).*").respond(403)
        run_id = pipeline.start_run(
            pipeline.RunParams(signals=["funding"], lookback_months=12), settings=settings,
            engine=engine, background=False, stages=["discover"])

    prog = repo.run_progress(engine, run_id)["discover"]
    assert prog.counts["funding_rounds"] == 1
    assert prog.counts["news_checked"] == 3          # the tips article never reached the LLM
    errors = dict(prog.errors)
    assert "robots.txt" in errors['gnews:"raises" seed Singapore']

    with Session(engine) as s:
        companies = s.exec(select(Company)).all()
        assert [c.name for c in companies] == ["Acme Pay"]   # Series C and Riyadh dropped
        acme = companies[0]
        sig = s.exec(select(Signal).where(Signal.type == "funding")).one()
    assert (acme.domain, acme.market, acme.stage) == ("acmepay.sg", "SG", "seed")
    assert acme.last_round_date == "2026-11-30"
    assert sig.source_url == "https://news.example/acme-pay-seed"
    assert sig.amount_usd == 3_000_000 and sig.round == "seed"

    df = repo.results(engine, repo.ResultFilters(signal="funding"))
    assert df["company"].tolist() == ["Acme Pay"]

    # A second run re-uses stored extractions: no new LLM calls.
    calls = len(fake.parse_calls)
    with respx.mock(assert_all_called=False) as router:
        router.get("https://news.example/robots.txt").respond(404)
        router.get("https://news.google.com/robots.txt").respond(200, text="User-agent: *\n"
                                                                            "Disallow: /\n")
        router.get("https://news.example/feed").respond(
            200, headers={"content-type": "application/rss+xml"}, content=FEED)
        pipeline.start_run(pipeline.RunParams(signals=["funding"]), settings=settings,
                           engine=engine, background=False, stages=["discover"])
    assert len(fake.parse_calls) == calls
    with Session(engine) as s:
        assert len(s.exec(select(Signal)).all()) == 1


def test_funding_without_key_fails_clearly(settings, engine) -> None:
    settings.news = NewsCfg(feeds=["https://news.example/feed"], google_news_queries=[])
    run_id = pipeline.start_run(pipeline.RunParams(signals=["funding"]), settings=settings,
                                engine=engine, background=False, stages=["discover"])
    prog = repo.run_progress(engine, run_id)["discover"]
    assert prog.failed == 1 and "OPENAI_API_KEY" in prog.errors[0][1]
