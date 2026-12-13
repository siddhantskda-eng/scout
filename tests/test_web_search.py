"""OpenAI web search: the client call, the founder agent's web_search tool, website search
in enrich, brand names and JavaScript rendering of empty pages. No network, fake OpenAI."""

from types import SimpleNamespace

import pytest
import respx
from sqlmodel import Session, select

from scout.connectors.base import Http
from scout.connectors.web import extract
from scout.connectors.web.fetcher import Fetcher, Page, needs_js
from scout.db.models import LLMCall
from scout.llm.agent import FounderAgent, excerpt
from scout.llm.client import LLM, Tier, clean_url
from scout.llm.prompts import load
from scout.settings import WebSearchCfg
from scout.stages.enrich import search_website
from tests.fake_llm import FakeClient, FakeResponses, Item, call, response

HTML = {"content-type": "text/html; charset=utf-8"}
HOME = "<html><head><title>Acme Pay | Payments</title></head><body><p>Pay.</p></body></html>"
NEWS_URL = "https://news.example.com/acme-pay-raises"
FILLER = "Payments in Southeast Asia keep growing. " * 300  # ~12,000 characters
ARTICLE = (f"<html><body><h1>Acme Pay raises seed round</h1><p>{FILLER}</p>"
           "<p>Acme Pay was co-founded by Priya Raman, who is also its CEO.</p></body></html>")


def _search_response(text: str, cited: list[str], sources: list[str]) -> SimpleNamespace:
    action = SimpleNamespace(type="search", query="q",
                             sources=[SimpleNamespace(type="url", url=u) for u in sources])
    message = Item(type="message", content=[SimpleNamespace(
        type="output_text", text=text,
        annotations=[SimpleNamespace(type="url_citation", url=u) for u in cited])])
    return response([Item(type="web_search_call", action=action, status="completed"), message],
                    inp=8000, out=80)


def _llm(settings, engine, fake):
    settings.tool_prices_usd_per_1k_calls = {"web_search": 10.0}
    return LLM(settings, engine, stage="founders", client=FakeClient(fake))


async def test_web_search_returns_sources_and_charges_the_fee(settings, engine) -> None:
    fake = FakeResponses([_search_response(
        "Acme Pay was co-founded by Priya Raman.",
        cited=[NEWS_URL + "?utm_source=openai"], sources=["https://acmepay.sg/about"])])
    llm = _llm(settings, engine, fake)
    out = await llm.web_search(tier=Tier.SMALL, prompt=load("web_search"), query="Acme Pay",
                               blocked_domains=["linkedin.com"], country="SG")
    assert out.urls == ["https://acmepay.sg/about", NEWS_URL]  # utm_ stripped, deduped
    assert out.searches == 1
    kw = fake.create_calls[0]
    assert kw["model"] == "gpt-6-luna" and kw["tool_choice"] == "required"
    assert kw["tools"][0]["type"] == "web_search"
    assert kw["tools"][0]["filters"] == {"blocked_domains": ["linkedin.com"]}
    assert kw["tools"][0]["user_location"]["country"] == "SG"
    with Session(engine) as s:
        rec = s.exec(select(LLMCall)).one()
    # 8000 input x 0.10 + 80 output x 0.50 per 1M, plus one search at $10 / 1k
    assert rec.cost_usd == pytest.approx((8000 * 0.10 + 80 * 0.50) / 1e6 + 0.01)


def test_clean_url_keeps_other_parameters() -> None:
    assert clean_url("https://a.com/x?id=3&utm_source=openai") == "https://a.com/x?id=3"


async def test_agent_quotes_a_page_found_by_web_search(settings, engine) -> None:
    http = Http(rps=1000, backoff_base=0)
    fetcher = Fetcher(http, engine, settings.data_dir / "cache")
    fake = FakeResponses([
        response([call("list_site_pages", {}, "c1")]),
        response([call("web_search", {"query": "Acme Pay acmepay.sg founder"}, "c2")]),
        _search_response("Priya Raman co-founded Acme Pay.", cited=[NEWS_URL],
                         sources=["https://www.linkedin.com/in/priya"]),
        response([call("fetch_page", {"url": NEWS_URL}, "c3")]),
        response([call("web_search", {"query": "Acme Pay CEO"}, "c4")]),
        _search_response("Not found.", cited=[], sources=[]),
        response([call("web_search", {"query": "again"}, "c5")]),  # over the cap: refused
        response([call("fetch_page", {"url": "https://www.linkedin.com/in/priya"}, "c6")]),
        response([call("submit_founders", {"founders": [{
            "full_name": "Priya Raman", "given_name": "Priya", "title": "Co-founder and CEO",
            "is_founder": True, "is_ceo": True, "source_url": NEWS_URL,
            "evidence_quote": "Acme Pay was co-founded by Priya Raman, who is also its CEO."}]},
            "c7")]),
    ])
    web = WebSearchCfg(max_per_company=2)
    agent = FounderAgent(_llm(settings, engine, fake), fetcher, engine, company_id=1,
                         company="Acme Pay Pte Ltd", domain="acmepay.sg", news_hosts=set(),
                         brand="Acme Pay", country="SG", web=web, max_tool_calls=8)
    with respx.mock(assert_all_called=False) as router:
        router.get("https://acmepay.sg/robots.txt").respond(404)
        router.get("https://acmepay.sg/").respond(200, headers=HTML, text=HOME)
        router.get("https://news.example.com/robots.txt").respond(404)
        router.get(NEWS_URL).respond(200, headers=HTML, text=ARTICLE)
        outcome = await agent.run()
    await http.aclose()

    assert [v.founder.full_name for v in outcome.kept] == ["Priya Raman"]
    assert outcome.kept[0].source_url == NEWS_URL and outcome.kept[0].role == "founder"
    assert agent.searches == 2
    task = fake.create_calls[0]["input"][1]["content"]
    assert "Brand on its website: Acme Pay" in task and "Tool calls allowed" in task
    assert any(t["name"] == "web_search" for t in fake.create_calls[0]["tools"])
    outputs = [i["output"] for i in fake.create_calls[-1]["input"]
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    # the founder sentence sits past 8,000 characters but reached the model
    assert any("co-founded by Priya Raman" in o for o in outputs)
    assert any("No searches left" in o for o in outputs)
    assert any(o.startswith("Not allowed") for o in outputs)  # LinkedIn never fetched
    assert "linkedin.com" not in agent.search_domains


async def test_agent_has_no_web_search_when_switched_off(settings, engine) -> None:
    fake = FakeResponses([response([call("submit_founders", {"founders": []}, "c1")])])
    agent = FounderAgent(_llm(settings, engine, fake), None, engine,  # type: ignore[arg-type]
                         company_id=1, company="Acme Pay", domain="acmepay.sg",
                         news_hosts=set(), web=WebSearchCfg(founders=False))
    await agent.run()
    assert all(t["name"] != "web_search" for t in fake.create_calls[0]["tools"])


def test_excerpt_keeps_the_start_and_founder_passages() -> None:
    text = "x " * 6000 + "It was founded by Priya Raman in 2023." + " y" * 6000
    out = excerpt(text)
    assert len(out) <= 8000 + 50
    assert out.startswith("x x") and "founded by Priya Raman" in out
    assert excerpt("short page") == "short page"


def test_site_name() -> None:
    assert extract.site_name(
        '<html><head><meta property="og:site_name" content="Syfe"></head></html>') == "Syfe"
    assert extract.site_name("<title>Syfe | Invest smarter today</title>") == "Syfe"
    assert extract.site_name("<html></html>") is None


async def test_empty_js_page_is_rendered(settings, engine, monkeypatch) -> None:
    shell = '<html><body><div id="root"></div><script src="/app.js"></script></body></html>'
    assert needs_js(shell, "")
    rendered_text = "Taidii childcare software. Founded by Jane Doe. " * 10

    async def fake_render(self, url):
        return Page(url=url, final_url=url, status=200, html="<html>rendered</html>",
                    text=rendered_text)

    monkeypatch.setattr(Fetcher, "_render_js", fake_render)
    http = Http(rps=1000, backoff_base=0)
    with respx.mock(assert_all_called=False) as router:
        router.get("https://taidii.example/robots.txt").respond(404)
        router.get("https://taidii.example/").respond(200, headers=HTML, text=shell)
        off = await Fetcher(http, engine, settings.data_dir / "c1").get("https://taidii.example/")
        on = await Fetcher(http, engine, settings.data_dir / "c2",
                           render_empty=True).get("https://taidii.example/")
    await http.aclose()
    assert off is not None and off.text == ""
    assert on is not None and on.text == rendered_text


async def test_website_found_by_search_must_match_the_name(settings, engine) -> None:
    http = Http(rps=1000, backoff_base=0)
    fetcher = Fetcher(http, engine, settings.data_dir / "cache")
    fake = FakeResponses([_search_response(
        "The official website is https://lionsbot.com/.",
        cited=["https://www.linkedin.com/company/lionsbot", "https://other-robots.com/"],
        sources=["https://lionsbot.com/"])])
    llm = _llm(settings, engine, fake)
    ctx = SimpleNamespace(settings=settings, llm=llm, llm_ready=lambda: None, run_id=None)
    with respx.mock(assert_all_called=False) as router:
        router.get("https://lionsbot.com/robots.txt").respond(404)
        router.get("https://lionsbot.com/").respond(
            200, headers=HTML, text="<title>LionsBot | Cleaning robots</title>")
        found = await search_website(ctx, 7, "Lionsbot International", "SG",  # type: ignore[arg-type]
                                     fetcher)
        again = await search_website(ctx, 7, "Lionsbot International", "SG",  # type: ignore[arg-type]
                                     fetcher)
    await http.aclose()
    assert found == ("lionsbot.com", "https://lionsbot.com/")
    assert again == found and len(fake.create_calls) == 1  # cached: no second search
    assert "Singapore" in fake.create_calls[0]["input"][1]["content"]


async def test_website_search_rejects_a_mismatch_and_caches_it(settings, engine) -> None:
    http = Http(rps=1000, backoff_base=0)
    fetcher = Fetcher(http, engine, settings.data_dir / "cache")
    fake = FakeResponses([_search_response("Maybe https://shop.example/", cited=[],
                                           sources=["https://shop.example/"])])
    ctx = SimpleNamespace(settings=settings, llm=_llm(settings, engine, fake),
                          llm_ready=lambda: None, run_id=None)
    with respx.mock(assert_all_called=False) as router:
        router.get("https://shop.example/robots.txt").respond(404)
        router.get("https://shop.example/").respond(200, headers=HTML,
                                                    text="<title>Furniture shop</title>")
        assert await search_website(ctx, 9, "Doctor World", "SG", fetcher) is None  # type: ignore[arg-type]
        assert await search_website(ctx, 9, "Doctor World", "SG", fetcher) is None  # type: ignore[arg-type]
    await http.aclose()
    assert len(fake.create_calls) == 1
