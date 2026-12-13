"""Fetcher cache and the enrich stage end to end, on a temp DB with mocked sites."""

import httpx
import respx
from sqlmodel import Session, select

from scout import pipeline
from scout.connectors.base import Http
from scout.connectors.web.fetcher import Fetcher
from scout.db import repo
from scout.db.models import Company, JobBoard, JobPosting, PageCache

HTML = {"content-type": "text/html; charset=utf-8"}

ACME_HOME = """<html><head><title>Acme Pay | Payments</title></head><body>
<a href="/about">About us</a><a href="/team">Team</a><a href="/careers">Careers</a>
<p>Payments infrastructure for Southeast Asian merchants.</p></body></html>"""
ACME_ABOUT = "<html><body><p>Founded in 2023, we are a team of 35 people.</p></body></html>"
ACME_TEAM = """<html><body><h3>Priya Raman</h3><h3>Daniel Koh</h3><h3>Aisha Rahman</h3>
</body></html>"""
DUNE_HOME = """<html><head><title>Dune Labs</title></head><body>
<p>Lending for SMEs. Registered in the DIFC.</p></body></html>"""


async def test_fetcher_caches_and_honours_etag(settings, engine) -> None:
    http = Http(rps=1000, backoff_base=0)
    fetcher = Fetcher(http, engine, settings.data_dir / "cache", max_age_days=14)
    with respx.mock() as router:
        router.get("https://acme.sg/robots.txt").respond(404)
        page_route = router.get("https://acme.sg/").respond(
            200, headers={**HTML, "etag": '"v1"'}, text=ACME_HOME
        )
        first = await fetcher.get("https://acme.sg/")
        second = await fetcher.get("https://acme.sg/")
        assert first is not None and first.ok and not first.from_cache
        assert second is not None and second.from_cache
        assert page_route.call_count == 1

        # Stale entry: conditional request, 304 keeps the cached copy.
        stale = Fetcher(http, engine, settings.data_dir / "cache", max_age_days=0)
        page_route.mock(side_effect=lambda req: httpx.Response(
            304 if req.headers.get("if-none-match") == '"v1"' else 500))
        third = await stale.get("https://acme.sg/")
        assert third is not None and third.from_cache and "Acme Pay" in third.html
    with Session(engine) as s:
        assert s.exec(select(PageCache)).one().etag == '"v1"'
    await http.aclose()


async def test_fetcher_respects_robots(settings, engine) -> None:
    http = Http(rps=1000, backoff_base=0)
    fetcher = Fetcher(http, engine, settings.data_dir / "cache")
    with respx.mock(assert_all_called=False) as router:
        router.get("https://acme.sg/robots.txt").respond(200, text="User-agent: *\nDisallow: /\n")
        page = router.get("https://acme.sg/about")
        assert await fetcher.get("https://acme.sg/about") is None
        assert not page.called
    await http.aclose()


def _seed_companies(engine) -> None:
    """Two hiring companies as job search leaves them: Acme with its website, Dune without."""
    with Session(engine) as s:
        acme = Company(name="Acme Pay", market="SG", domain="acmepay.sg",
                       careers_url="https://jobs.workable.com/company/acme")
        dune = Company(name="Dune Labs", market="AE",
                       careers_url="https://jobs.workable.com/company/dune")
        s.add(acme)
        s.add(dune)
        s.commit()
        for c, ext in ((acme, "m1"), (dune, "w1")):
            s.add(JobPosting(company_id=c.id, source="workable_search", external_id=ext,
                             title="Product Manager", job_url=f"https://x/{ext}", is_pm=True))
        s.commit()


def _mock_world(router: respx.MockRouter) -> None:
    for host in ("acmepay.sg", "www.acmepay.sg", "dunelabs.com", "dunelabs.ae",
                 "www.dunelabs.com"):
        router.get(f"https://{host}/robots.txt").respond(404)
    router.get("https://acmepay.sg/").respond(200, headers=HTML, text=ACME_HOME)
    router.get("https://acmepay.sg/about").respond(200, headers=HTML, text=ACME_ABOUT)
    router.get("https://acmepay.sg/team").respond(200, headers=HTML, text=ACME_TEAM)
    router.get("https://acmepay.sg/careers").respond(200, headers=HTML, text=(
        '<p>Open roles: <a href="https://jobs.lever.co/acmepay">see all jobs</a></p>'))
    router.get("https://dunelabs.com/").respond(200, headers=HTML, text=DUNE_HOME)
    router.get(url__regex=r"https://dunelabs\.com/(about|team)").respond(404, headers=HTML)


def test_enrich_end_to_end(settings, engine) -> None:
    _seed_companies(engine)
    params = pipeline.RunParams(markets=["SG", "AE"], signals=["hiring"])
    with respx.mock(assert_all_called=False) as router:
        _mock_world(router)
        run_id = pipeline.start_run(params, settings=settings, engine=engine, background=False,
                                    stages=["enrich"])

    prog = repo.run_progress(engine, run_id)["enrich"]
    assert (prog.status, prog.ok, prog.failed) == ("done", 2, 0)
    # Acme states its headcount; Dune states nothing and no model is configured here.
    assert prog.counts["domains"] == 2 and prog.counts["sized"] == 1

    with Session(engine) as s:
        acme = s.exec(select(Company).where(Company.name == "Acme Pay")).one()
        dune = s.exec(select(Company).where(Company.name == "Dune Labs")).one()
    assert acme.domain == "acmepay.sg"  # from job search, kept
    assert acme.careers_url == "https://acmepay.sg/careers"  # site link wins
    assert (acme.size_band, acme.size_method) == ("11–50", "stated on website")
    assert acme.size_confidence == "medium"  # stated on the website, nothing to compare
    assert acme.icp_score is not None and 0 <= acme.icp_score <= 100
    assert prog.counts["boards_found"] == 1
    with Session(engine) as s:
        board = s.exec(select(JobBoard)).one()   # read by discover from the next run on
    assert (board.ats, board.slug, board.company_id) == ("lever", "acmepay", acme.id)
    assert (board.found_via, board.found_url) == ("website", "https://acmepay.sg/careers")

    assert dune.domain == "dunelabs.com"  # name guess confirmed by page title
    assert dune.careers_url == "https://jobs.workable.com/company/dune"  # no site link
    assert dune.freezone == "DIFC"
    assert dune.size_band is None and dune.size_method is None  # job counts are not used

    df = repo.results(engine)
    row = df[df["company"] == "Acme Pay"].iloc[0]
    assert row["domain"] == "acmepay.sg" and row["size_band"] == "11–50"
    assert df[df["company"] == "Dune Labs"].iloc[0]["freezone"] == "DIFC"


def test_domain_clash_merges_companies(settings, engine) -> None:
    with Session(engine) as s:
        keep = Company(name="Acme Payments", domain="acmepay.sg", market="SG")
        drop = Company(name="Acme Pay", market="SG", careers_url="https://x/careers")
        s.add(keep)
        s.add(drop)
        s.commit()
        s.add(JobPosting(company_id=drop.id, source="greenhouse", external_id="1",
                         title="Product Manager", job_url="https://x/1", is_pm=True))
        s.commit()
        repo.merge_companies(s, keep=keep, drop=drop)
        s.commit()
        companies = s.exec(select(Company)).all()
        assert [c.name for c in companies] == ["Acme Payments"]
        assert companies[0].careers_url == "https://x/careers"
        assert s.exec(select(JobPosting)).one().company_id == keep.id


def test_board_names_the_website(settings, engine) -> None:
    """A company known only by its job board: the board page's company link gives the domain."""
    with Session(engine) as s:
        c = Company(name="Acme Pay", market="SG")
        s.add(c)
        s.commit()
        s.add(JobBoard(ats="greenhouse", slug="acmepay", company_id=c.id,
                       found_via="earlier runs"))
        s.add(JobPosting(company_id=c.id, source="greenhouse", external_id="101",
                         title="Product Manager", job_url="https://x/101", is_pm=True))
        s.commit()
    with respx.mock(assert_all_called=False) as router:
        for host in ("job-boards.greenhouse.io", "boards-api.greenhouse.io", "www.acmepay.sg"):
            router.get(f"https://{host}/robots.txt").respond(404)
        # vendor footer link first, then the company link
        router.get("https://job-boards.greenhouse.io/acmepay").respond(200, headers=HTML, text=(
            '<a href="https://www.greenhouse.com">Powered by Greenhouse</a>'
            '<a href="https://www.acmepay.sg/">Acme Pay</a>'))
        router.get("https://boards-api.greenhouse.io/v1/boards/acmepay").respond(
            json={"content": ""})
        router.get("https://www.acmepay.sg/").respond(200, headers=HTML, text=ACME_HOME)
        router.get(url__regex=r"https://www\.acmepay\.sg/.+").respond(404, headers=HTML)
        pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                           engine=engine, background=False, stages=["enrich"])
    with Session(engine) as s:
        assert s.exec(select(Company)).one().domain == "acmepay.sg"
