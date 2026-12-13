"""Cross-company job search: parsers, agency filter, and discover end to end (synthetic data)."""

from __future__ import annotations

import json

import httpx
import respx
from sqlmodel import Session, select

from scout import pipeline
from scout.connectors.jobs.search import parse_mcf, parse_workable
from scout.db import repo
from scout.db.models import Company, JobPosting, Signal
from scout.entities import display_company_name, same_company
from scout.stages.job_search import is_agency

MCF_API = "https://api.mycareersfuture.gov.sg/v2/search"
WK_API = "https://jobs.workable.com/api/v1/jobs"


def _uen(name: str) -> str:
    """A fake, distinct registration number per synthetic company."""
    return f"{abs(hash(name)) % 10**9:09d}T"


def mcf_job(uuid: str, title: str, company: str, *, on_behalf=False, hiring=None,
            hidden=False, status="Open", overseas=False) -> dict:
    return {
        "uuid": uuid, "title": title, "status": {"jobStatus": status},
        "postedCompany": {"name": company, "uen": _uen(company)},
        "hiringCompany": {"name": hiring, "uen": _uen(hiring)} if hiring else None,
        "address": {"isOverseas": overseas},
        "metadata": {"jobDetailsUrl": f"https://www.mycareersfuture.gov.sg/job/x-{uuid}",
                     "newPostingDate": "2026-12-01", "isPostedOnBehalf": on_behalf,
                     "isHideHiringEmployerName": hidden},
    }


def wk_job(jid: str, title: str, company: str, location: str, website: str | None = None,
           ) -> dict:
    return {
        "id": jid, "title": title, "state": "published", "locations": [location],
        "url": f"https://jobs.workable.com/view/{jid}", "created": "2026-11-20T00:00:00Z",
        "company": {"title": company, "website": website,
                    "url": f"https://jobs.workable.com/company/{jid}"},
    }


MCF_PAGE = {"results": [
    mcf_job("m1", "Senior Product Manager", "LUMEN LEDGER PTE. LTD."),
    mcf_job("m2", "Product Manager", "TALENTBRIDGE RECRUITMENT PTE. LTD."),        # agency
    mcf_job("m3", "Product Manager", "ACME STAFF PTE. LTD.", on_behalf=True,
            hiring="KITEPAY PTE. LTD."),                                          # real employer
    mcf_job("m4", "Product Manager", "SOME AGENCY PTE. LTD.", on_behalf=True, hidden=True),
    mcf_job("m5", "Project Manager", "LUMEN LEDGER PTE. LTD."),                    # not PM
    mcf_job("m6", "Product Manager", "ACME PAY (SINGAPORE) PTE. LTD."),            # own board
    mcf_job("m7", "Product Owner", "OLD CO PTE. LTD.", status="Closed"),
    mcf_job("m8", "Product Manager", "BLUEPEAK SOLUTIONS PTE. LTD."),  # staffing, by SSIC
], "_links": {}}

PROFILES = {  # MyCareersFuture employer profiles, by UEN
    "BLUEPEAK SOLUTIONS PTE. LTD.": {"ssicCode2020": "78300", "companyUrl": None},
    "KITEPAY PTE. LTD.": {"ssicCode2020": "62011", "companyUrl": "www.kitepay.sg"},
}

WK_PAGES = {
    "Singapore": {"jobs": [
        wk_job("w1", "Product Manager", "Lumen Ledger", "Singapore, Singapore, Singapore",
               "https://www.lumenledger.io/"),
        wk_job("w2", "Senior Product Manager", "Lumen Ledger",
               "Singapore, Singapore, Singapore", "https://www.lumenledger.io/"),  # dup title
    ]},
    "Dubai": {"jobs": [
        wk_job("w3", "Head of Product", "Dune Ride", "Dubai, Dubai, United Arab Emirates",
               "https://duneride.ae"),
        wk_job("w4", "Product Manager", "Far Away Ltd", "London, England, United Kingdom"),
    ]},
}


def test_parse_mcf() -> None:
    jobs = {j.external_id: j for j in parse_mcf(MCF_PAGE)}
    assert "m7" not in jobs                                  # closed postings dropped
    assert jobs["m3"].company == "KITEPAY PTE. LTD."         # the employer, not the agency
    assert not jobs["m3"].posted_by_agency
    assert jobs["m4"].posted_by_agency                       # employer hidden
    assert jobs["m1"].locations == ("Singapore",)


def test_parse_workable() -> None:
    jobs = parse_workable(WK_PAGES["Dubai"])
    assert jobs[0].company == "Dune Ride" and jobs[0].company_website == "https://duneride.ae"
    assert jobs[0].source == "workable_search"


def test_agency_filter_and_names(settings) -> None:
    kw = settings.hiring.agency_keywords
    jobs = {j.external_id: j for j in parse_mcf(MCF_PAGE)}
    assert is_agency(jobs["m2"], kw) and is_agency(jobs["m4"], kw)
    assert not is_agency(jobs["m1"], kw) and not is_agency(jobs["m3"], kw)
    assert display_company_name("LUMEN LEDGER PTE. LTD.") == "Lumen Ledger"
    assert same_company("Acme Pay", "ACME PAY (SINGAPORE) PTE. LTD.")


def _mock(router, mcf_page=MCF_PAGE, wk_pages=WK_PAGES, mcf_status=200) -> None:
    router.get("https://api.mycareersfuture.gov.sg/robots.txt").respond(404)
    router.get("https://jobs.workable.com/robots.txt").respond(404)
    router.post(url__startswith=MCF_API).respond(mcf_status, json=mcf_page)
    by_uen = {_uen(name): p for name, p in PROFILES.items()}

    def profile(request: httpx.Request) -> httpx.Response:
        p = by_uen.get(request.url.path.rsplit("/", 1)[-1])
        return httpx.Response(200, json=p) if p else httpx.Response(404)

    router.get(url__startswith="https://api.mycareersfuture.gov.sg/v2/companies/").mock(
        side_effect=profile)

    def workable(request: httpx.Request) -> httpx.Response:
        loc = request.url.params.get("location")
        return httpx.Response(200, json=wk_pages.get(loc, {"jobs": []}))

    router.get(url__startswith=WK_API).mock(side_effect=workable)


def _run(settings, engine) -> int:
    return pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                              engine=engine, background=False, stages=["discover"])


def test_discover_with_job_search(settings, engine) -> None:
    settings.hiring.search_sources = ["mycareersfuture", "workable"]
    settings.hiring.search_queries = ["product manager"]
    settings.hiring.read_job_boards = True   # boards on: a board company is left to its board
    with Session(engine) as s:  # a company whose own job board already lists its roles
        acme = Company(name="Acme Pay", market="SG", domain="acmepay.sg")
        s.add(acme)
        s.commit()
        acme_id = acme.id
        s.add(JobPosting(company_id=acme_id, source="greenhouse", external_id="g1",
                         title="Product Manager", job_url="https://x/g1", is_pm=True))
        s.commit()

    with respx.mock(assert_all_called=False) as router:
        _mock(router)
        run_id = _run(settings, engine)

    prog = repo.run_progress(engine, run_id)["discover"]
    assert (prog.ok, prog.failed) == (2, 0), prog.errors
    assert prog.counts["agencies_skipped"] == 3     # name keyword, hidden employer, SSIC 78
    assert prog.counts["board_companies_skipped"] == 1
    with Session(engine) as s:
        companies = {c.name: c for c in s.exec(select(Company)).all()}
        jobs = s.exec(select(JobPosting).where(JobPosting.source != "greenhouse")).all()
        lumen = companies["Lumen Ledger"]
        assert lumen.id is not None
        lumen_titles = sorted(j.title for j in jobs if j.company_id == lumen.id)
        sig = s.exec(select(Signal).where(Signal.company_id == lumen.id)).one()
    assert set(companies) == {"Acme Pay", "Lumen Ledger", "Kitepay", "Dune Ride"}
    assert (lumen.market, lumen.domain) == ("SG", "lumenledger.io")    # Workable website
    assert lumen.acra_uen == _uen("LUMEN LEDGER PTE. LTD.")             # from MyCareersFuture
    assert companies["Dune Ride"].market == "AE"
    assert companies["Kitepay"].domain == "kitepay.sg"                  # MCF company profile
    assert "Bluepeak Solutions" not in companies
    # MCF and Workable list the same Senior PM role: stored once
    assert lumen_titles == ["Product Manager", "Senior Product Manager"]
    assert sig.source_url  # careers page or job post
    assert "Far Away" not in companies and "Talentbridge Recruitment" not in companies
    with Session(engine) as s:
        acme_jobs = s.exec(select(JobPosting).where(JobPosting.company_id == acme_id)).all()
    assert [j.source for j in acme_jobs] == ["greenhouse"]   # its board is authoritative

    df = repo.results(engine)
    assert {"Lumen Ledger", "Kitepay", "Dune Ride"} <= set(df["company"])

    # Next run: Dune Ride's role is gone from Workable -> closed. A failing MCF search
    # closes nothing from MCF.
    pages = {"Singapore": WK_PAGES["Singapore"], "Dubai": {"jobs": []}}
    with respx.mock(assert_all_called=False) as router:
        _mock(router, wk_pages=pages, mcf_status=400)
        run2 = _run(settings, engine)
    prog = repo.run_progress(engine, run2)["discover"]
    assert prog.failed == 1 and "MyCareersFuture" in prog.errors[0][1]
    with Session(engine) as s:
        dune = s.exec(select(JobPosting).where(JobPosting.external_id == "w3")).one()
        still_open = s.exec(select(JobPosting).where(
            JobPosting.source.in_(["mycareersfuture", "workable_search"]),  # type: ignore[attr-defined]
            JobPosting.closed_at == None)).all()  # noqa: E711
    assert dune.closed_at is not None
    # MyCareersFuture failed, so none of its roles closed: Kitepay's PM and both of Lumen
    # Ledger's roles (the shared Senior PM is stored from whichever source ran first).
    assert sorted(j.external_id for j in still_open if j.source == "mycareersfuture") \
        in (["m3"], ["m1", "m3"])
    assert len(still_open) == 3
    assert "Dune Ride" not in set(repo.results(engine)["company"])


def test_search_respects_markets(settings, engine) -> None:
    settings.hiring.search_sources = ["mycareersfuture", "workable"]
    params = pipeline.RunParams(markets=["AE"], signals=["hiring"])
    from scout.stages.base import StageContext
    from scout.stages.job_search import search_keys

    ctx = StageContext(settings=settings, engine=engine, http=None, run_id=0,  # type: ignore[arg-type]
                       params=params)
    assert search_keys(ctx) == ["search:workable"]      # MyCareersFuture is Singapore only
    assert json.dumps(settings.hiring.search_queries)


def test_shared_website_merges_by_domain(settings, engine) -> None:
    """Regression: a company matched by UEN must not take a domain another company holds."""
    settings.hiring.search_sources = ["mycareersfuture"]
    settings.hiring.search_queries = ["product manager"]
    with Session(engine) as s:
        s.add(Company(name="Kitepay Holdings", acra_uen=_uen("KITEPAY PTE. LTD.")))
        s.add(Company(name="Kitepay", domain="kitepay.sg", market="SG"))
        s.commit()
    page = {"results": [mcf_job("k1", "Product Manager", "KITEPAY PTE. LTD.")], "_links": {}}
    with respx.mock(assert_all_called=False) as router:
        _mock(router, mcf_page=page)
        run_id = _run(settings, engine)
    prog = repo.run_progress(engine, run_id)["discover"]
    assert (prog.ok, prog.failed) == (1, 0), prog.errors
    with Session(engine) as s:
        job = s.exec(select(JobPosting).where(JobPosting.external_id == "k1")).one()
        owner = s.get(Company, job.company_id)
    assert owner is not None and owner.domain == "kitepay.sg"
