"""LLM client, founder agent guards, and the founders + emails stages with a fake OpenAI."""

import json

import httpx
import pytest
import respx
from sqlmodel import Session, select

import scout.pipeline.runner as runner
from scout import pipeline
from scout.connectors.base import Http
from scout.connectors.web.fetcher import Fetcher
from scout.db import repo
from scout.db.models import Company, EmailAddress, JobPosting, LLMCall, Person, Run
from scout.emails.mx import MXChecker
from scout.llm.agent import FounderAgent
from scout.llm.client import LLM, BudgetExceeded, LLMIncomplete, LLMRefusal, Tier, Tool
from scout.llm.prompts import load
from scout.llm.schemas import FounderList, PMRoleCheck
from scout.stages.discover import is_ambiguous_title
from tests.fake_llm import FakeClient, FakeResponses, call, response

HTML = {"content-type": "text/html; charset=utf-8"}
HOME = """<html><head><title>Acme Pay</title></head><body>
<a href="/about">About</a><a href="/careers">Careers</a></body></html>"""
ABOUT = """<html><body><h1>About Acme Pay</h1>
<p>Acme Pay was founded in 2023 by Priya Raman (CEO) and Tan Wei Ming (CTO).</p>
<p>Our Head of Sales is Daniel Koh.</p></body></html>"""


def _llm(settings, engine, fake, run_id=None, stage="founders"):
    return LLM(settings, engine, run_id=run_id, stage=stage, client=FakeClient(fake))


# --- client -----------------------------------------------------------------


async def test_parse_records_cost(settings, engine) -> None:
    fake = FakeResponses(parse_fn=lambda kw: response(
        parsed=PMRoleCheck(is_product_management_role=True, reason="owns roadmap"),
        inp=2000, cached=1000, out=50))
    llm = _llm(settings, engine, fake, stage="discover")
    out = await llm.parse(tier=Tier.SMALL, prompt=load("pm_role_check"), input="Job title: X",
                          schema=PMRoleCheck)
    assert out.is_product_management_role
    kw = fake.parse_calls[0]
    assert kw["model"] == "gpt-6-luna" and kw["text_format"] is PMRoleCheck
    assert kw["input"][0]["role"] == "system"
    with Session(engine) as s:
        rec = s.exec(select(LLMCall)).one()
    # 1000 fresh x 0.10 + 1000 cached x 0.01 + 50 out x 0.50, per 1M
    assert rec.cost_usd == pytest.approx((1000 * 0.10 + 1000 * 0.01 + 50 * 0.50) / 1e6)
    assert rec.prompt_version == "pm-role-check-1"


async def test_refusal_and_incomplete(settings, engine) -> None:
    llm = _llm(settings, engine, FakeResponses(parse_fn=lambda kw: response(refusal="no")))
    with pytest.raises(LLMRefusal):
        await llm.parse(tier=Tier.SMALL, prompt=load("pm_role_check"), input="x",
                        schema=PMRoleCheck)
    llm = _llm(settings, engine, FakeResponses(parse_fn=lambda kw: response(status="incomplete")))
    with pytest.raises(LLMIncomplete):
        await llm.parse(tier=Tier.SMALL, prompt=load("pm_role_check"), input="x",
                        schema=PMRoleCheck)


async def test_budget_guard(settings, engine) -> None:
    with Session(engine) as s:
        run = Run(cost_usd=settings.limits.max_usd_per_run)
        s.add(run)
        s.commit()
        run_id = run.id
    fake = FakeResponses(parse_fn=lambda kw: response(parsed=None))
    llm = _llm(settings, engine, fake, run_id=run_id)
    with pytest.raises(BudgetExceeded):
        await llm.parse(tier=Tier.SMALL, prompt=load("pm_role_check"), input="x",
                        schema=PMRoleCheck)
    assert fake.parse_calls == []  # stopped before calling the API


def test_not_configured(settings, engine) -> None:
    assert "OPENAI_API_KEY" in (LLM(settings, engine).ready() or "")


async def test_agent_loop_tool_errors_and_step_cap(settings, engine) -> None:
    async def echo(args):
        return f"echo {args['x']}"

    tool = Tool("echo", "echo", {"type": "object", "properties": {"x": {"type": "string"}},
                                 "required": ["x"], "additionalProperties": False}, echo)
    fake = FakeResponses([
        response([call("echo", {"x": "hi"}, "c1")]),
        response([call("nope", {}, "c2")]),
        response([call("submit", {"founders": []}, "c3")]),
    ])
    llm = _llm(settings, engine, fake)
    out = await llm.agent(tier=Tier.BALANCED, prompt=load("founders"), input="Company: A",
                          tools=[tool], schema=FounderList, max_steps=6)
    assert out.founders == []
    second_input = fake.create_calls[1]["input"]
    assert {"type": "function_call_output", "call_id": "c1", "output": "echo hi"} in second_input
    assert fake.create_calls[0]["model"] == "gpt-6.2-sol"
    assert fake.create_calls[0]["tools"][-1]["name"] == "submit"

    # On the last allowed step the submit tool is forced.
    fake = FakeResponses([response([call("echo", {"x": "1"}, "a")]),
                          response([call("submit", {"founders": []}, "b")])])
    await _llm(settings, engine, fake).agent(
        tier=Tier.BALANCED, prompt=load("founders"), input="x", tools=[tool],
        schema=FounderList, max_steps=2)
    assert fake.create_calls[1]["tool_choice"] == {"type": "function", "name": "submit"}


# --- founder agent ----------------------------------------------------------


def _founder(name, given, quote, url, is_founder=True, title="Co-founder", is_ceo=False):
    return {"full_name": name, "given_name": given, "title": title, "is_founder": is_founder,
            "is_ceo": is_ceo, "evidence_quote": quote, "source_url": url}


def _agent_script(about_url="https://acmepay.sg/about"):
    return [
        response([call("list_site_pages", {}, "c1")]),
        response([call("fetch_page", {"url": about_url}, "c2")]),
        response([call("fetch_page", {"url": "https://evil.example/x"}, "c3")]),
        response([call("submit_founders", {"founders": [
            # verbatim apart from whitespace and typographic quotes: kept
            _founder("Priya Raman", "Priya",
                     "founded in 2023 by  Priya Raman (CEO)", about_url, title="CEO"),
            # kept; quote is on the page, family-name-first given name
            _founder("Tan Wei Ming", "Wei Ming", "Tan Wei Ming (CTO)", about_url, title="CTO"),
            # not a founder: dropped
            _founder("Daniel Koh", "Daniel", "Our Head of Sales is Daniel Koh.", about_url,
                     is_founder=False),
            # hallucinated quote: dropped
            _founder("Ghost Person", "Ghost", "founded by Ghost Person", about_url),
            # name missing from quote: dropped
            _founder("Lee Ann", "Ann", "Acme Pay was founded in 2023", about_url),
        ]}, "c4")]),
    ]


def _mock_site(router):
    router.get("https://acmepay.sg/robots.txt").respond(404)
    router.get("https://acmepay.sg/").respond(200, headers=HTML, text=HOME)
    router.get("https://acmepay.sg/about").respond(200, headers=HTML, text=ABOUT)


async def test_founder_agent_guards(settings, engine) -> None:
    http = Http(rps=1000, backoff_base=0)
    fetcher = Fetcher(http, engine, settings.data_dir / "cache")
    fake = FakeResponses(_agent_script())
    agent = FounderAgent(_llm(settings, engine, fake), fetcher, engine, company_id=1,
                         company="Acme Pay", domain="acmepay.sg", news_hosts=set())
    with respx.mock(assert_all_called=False) as router:
        _mock_site(router)
        outcome = await agent.run()
    await http.aclose()
    assert [v.founder.full_name for v in outcome.kept] == ["Priya Raman", "Tan Wei Ming"]
    assert {name for name, _ in outcome.dropped} == {"Daniel Koh", "Ghost Person", "Lee Ann"}
    assert all(not v.confirmed for v in outcome.kept)  # one domain only
    # the off-domain fetch was refused, not performed
    refused = fake.create_calls[3]["input"][-1]
    assert refused["type"] == "function_call_output" and "Not allowed" in refused["output"]
    # page text reached the model inside <page> delimiters
    assert '<page url="https://acmepay.sg/about">' in fake.create_calls[2]["input"][-1]["output"]


TEAM_URL = "https://leanpay.sg/team"
TEAM = ("We're led by a strong team | Maya Tan | Chief Executive Officer | "
        "Chris Lim | Chief Investments Officer")


def _verify(*people, extra_page=""):
    agent = FounderAgent(None, None, None, company_id=1, company="Leanpay",  # type: ignore[arg-type]
                         domain="leanpay.sg", news_hosts=set())
    agent.pages = {TEAM_URL: TEAM + extra_page}
    return agent.verify(FounderList.model_validate({"founders": list(people)}))


def test_ceo_is_kept_when_no_founder_is_named() -> None:
    out = _verify(
        _founder("Maya Tan", "Maya", "Maya Tan | Chief Executive Officer", TEAM_URL,
                 is_founder=False, is_ceo=True, title="Chief Executive Officer"),
        _founder("Chris Lim", "Chris", "Chris Lim | Chief Investments Officer", TEAM_URL,
                 is_founder=False, is_ceo=True),   # title is not CEO: dropped
    )
    assert [(v.founder.full_name, v.role) for v in out.kept] == [("Maya Tan", "ceo")]
    assert out.dropped == [("Chris Lim", "CEO quote does not give the CEO title")]


def test_ceo_is_dropped_when_a_founder_is_named() -> None:
    out = _verify(
        _founder("Maya Tan", "Maya", "Maya Tan | Chief Executive Officer", TEAM_URL,
                 is_founder=False, is_ceo=True),
        _founder("Ravi Nair", "Ravi", "Leanpay was co-founded by Ravi Nair", TEAM_URL),
        extra_page=" | Leanpay was co-founded by Ravi Nair in 2022.",
    )
    assert [(v.founder.full_name, v.role) for v in out.kept] == [("Ravi Nair", "founder")]
    assert ("Maya Tan", "CEO not needed: a founder was found") in out.dropped


# --- stages end to end ------------------------------------------------------


@pytest.fixture
def seeded(engine):
    with Session(engine) as s:
        c = Company(name="Acme Pay", domain="acmepay.sg", market="SG",
                    careers_url="https://acmepay.sg/careers", size_band="11–50",
                    size_method="stated on website", size_confidence="medium")
        s.add(c)
        s.commit()
        s.add(JobPosting(company_id=c.id, source="greenhouse", external_id="1",
                         title="Product Manager", job_url="https://x/1", is_pm=True))
        s.commit()
    return engine


def test_founders_and_emails_stages(settings, seeded, monkeypatch) -> None:
    engine = seeded

    async def fake_mx(domain):
        return True

    monkeypatch.setattr(MXChecker, "_lookup", staticmethod(fake_mx))
    fake = FakeResponses(_agent_script())
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    with respx.mock(assert_all_called=False) as router:
        _mock_site(router)
        run_id = pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                                    engine=engine, background=False,
                                    stages=["founders", "emails"])
    prog = repo.run_progress(engine, run_id)
    assert prog["founders"].counts == {"founders": 2, "ceos": 0, "dropped": 3,
                                       "web_searches": 0, "companies_with_founder": 1}
    assert prog["emails"].counts["emails"] == 2

    with Session(engine) as s:
        people = {p.full_name: p for p in s.exec(select(Person)).all()}
        emails = {e.address: e for e in s.exec(select(EmailAddress)).all()}
        run = s.get(Run, run_id)
    assert people["Tan Wei Ming"].first_name == "weiming"
    assert people["Priya Raman"].source_url == "https://acmepay.sg/about"
    assert set(emails) == {"priya@acmepay.sg", "weiming@acmepay.sg"}
    assert all(e.mx_ok for e in emails.values())
    assert run is not None and run.cost_usd > 0  # 4 balanced calls recorded

    df = repo.results(engine)
    assert sorted(df["founder"]) == ["Priya Raman", "Tan Wei Ming"]
    assert set(df["founder_email"]) == {"priya@acmepay.sg", "weiming@acmepay.sg"}
    assert set(df["email_rule"]) == {"first_name@domain"}

    # A new run does not search Acme Pay again: it already has founders (no LLM calls).
    calls = len(fake.create_calls)
    run2 = pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                              engine=engine, background=False, stages=["founders"])
    assert repo.run_progress(engine, run2)["founders"].total == 0
    assert len(fake.create_calls) == calls


def test_founders_stage_without_key_fails_clearly(settings, seeded) -> None:
    run_id = pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                                engine=seeded, background=False, stages=["founders"])
    prog = repo.run_progress(seeded, run_id)["founders"]
    assert prog.failed == 1 and "OPENAI_API_KEY" in prog.errors[0][1]


def test_email_collision_flags_for_review(settings, seeded, monkeypatch) -> None:
    async def fake_mx(domain):
        return False

    monkeypatch.setattr(MXChecker, "_lookup", staticmethod(fake_mx))
    with Session(seeded) as s:
        for name in ("Priya Raman", "Priya Nair"):
            s.add(Person(company_id=1, full_name=name, first_name="priya",
                         evidence_quote=f"{name}, co-founder", source_url="https://acmepay.sg/"))
        s.commit()
    run_id = pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                                engine=seeded, background=False, stages=["emails"])
    prog = repo.run_progress(seeded, run_id)["emails"]
    assert prog.counts == {"emails": 1, "no_mx": 1, "mx_unknown": 0, "collisions": 1}
    with Session(seeded) as s:
        row = s.exec(select(EmailAddress)).one()
    assert row.address == "priya@acmepay.sg" and row.collision_flag and row.mx_ok is False


def test_budget_stops_llm_stages(settings, seeded, monkeypatch) -> None:
    fake = FakeResponses([lambda kw: response([call("list_site_pages", {}, "c")], inp=10**9)])
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    with respx.mock(assert_all_called=False) as router:
        _mock_site(router)
        run_id = pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                                    engine=seeded, background=False, stages=["founders"])
    with Session(seeded) as s:
        run = s.get(Run, run_id)
    assert run is not None and run.status == "stopped_budget"
    assert repo.run_progress(seeded, run_id)["founders"].status == "stopped_budget"
    assert len(fake.create_calls) == 1


# --- discover title check ---------------------------------------------------


def test_ambiguous_titles(settings) -> None:
    cfg = settings.hiring
    assert is_ambiguous_title("Head of Platform Product", cfg)
    assert is_ambiguous_title("Senior Product Designer", cfg)
    assert not is_ambiguous_title("Senior Product Manager", cfg)   # already PM
    assert not is_ambiguous_title("Product Marketing Lead", cfg)   # excluded
    assert not is_ambiguous_title("Backend Engineer", cfg)


def test_discover_asks_llm_for_ambiguous_titles(settings, engine, monkeypatch) -> None:
    settings.hiring.search_sources = ["workable"]
    settings.hiring.search_queries = ["product"]
    titles = ["Senior Product Manager, Payments", "Head of Platform Product", "Product Analyst",
              "Backend Engineer"]
    page = {"jobs": [
        {"id": f"w{n}", "title": t, "state": "published",
         "locations": ["Singapore, Singapore, Singapore"],
         "url": f"https://jobs.workable.com/view/w{n}", "created": "2026-11-20T00:00:00Z",
         "company": {"title": "Acme Pay", "website": None,
                     "url": "https://jobs.workable.com/company/acme"}}
        for n, t in enumerate(titles)]}

    def verdict(kw):
        title = kw["input"][1]["content"]
        return response(parsed=PMRoleCheck(is_product_management_role="Platform" in title,
                                           reason="test"))

    def workable(request):
        sg = request.url.params.get("location") == "Singapore"
        return httpx.Response(200, json=page if sg else {"jobs": []})

    def run_discover() -> int:
        with respx.mock(assert_all_called=False) as router:
            router.get("https://jobs.workable.com/robots.txt").respond(404)
            router.get(url__startswith="https://jobs.workable.com/api/v1/jobs").mock(
                side_effect=workable)
            return pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                                      engine=engine, background=False, stages=["discover"])

    fake = FakeResponses(parse_fn=verdict)
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    run_id = run_discover()
    assert repo.run_progress(engine, run_id)["discover"].counts["pm_by_llm"] == 1
    with Session(engine) as s:
        pm = {j.title for j in s.exec(select(JobPosting).where(JobPosting.is_pm == True))}  # noqa: E712
    assert pm == {"Senior Product Manager, Payments", "Head of Platform Product"}
    assert len(fake.parse_calls) == 2   # the two titles that mention "product" ambiguously
    # Cached: a second run makes no new calls for the same titles.
    run_discover()
    assert len(fake.parse_calls) == 2
    assert json.loads((settings.data_dir / "cache" / "pm_titles.json").read_text())


@pytest.mark.parametrize(("band", "skip_reason"), [
    ("500+", "too_large"), ("201–500", None), ("11–50", None), (None, "unknown_size"),
])
def test_founder_search_only_known_small_companies(settings, seeded, band, skip_reason) -> None:
    """No key here: a searched company fails on the missing key; others are skipped."""
    with Session(seeded) as s:
        c = s.exec(select(Company)).one()
        c.size_band = band
        s.add(c)
        s.commit()
    run_id = pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                                engine=seeded, background=False, stages=["founders"])
    prog = repo.run_progress(seeded, run_id)["founders"]
    if skip_reason is None:
        assert prog.failed == 1 and "OPENAI_API_KEY" in prog.errors[0][1]
    else:
        assert (prog.skipped, prog.failed, prog.counts) == (1, 0, {skip_reason: 1})
