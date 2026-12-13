"""Discover end to end on a temp DB with mocked job boards from `job_board` (no live network)."""

import respx
from sqlmodel import Session, select

from scout import pipeline
from scout.db import repo
from scout.db.models import Company, JobBoard, JobPosting, Signal, StageItem
from tests.conftest import load_fixture

PARAMS = pipeline.RunParams(markets=["SG", "AE"], signals=["hiring"], lookback_months=12)


def _mock_boards(router: respx.MockRouter, greenhouse_jobs: dict) -> None:
    for host in ("boards-api.greenhouse.io", "api.lever.co", "api.ashbyhq.com",
                 "boards.greenhouse.io", "jobs.lever.co"):
        router.get(f"https://{host}/robots.txt").respond(404)
    router.get("https://boards-api.greenhouse.io/v1/boards/acmepay/jobs").respond(
        json=greenhouse_jobs
    )
    router.get("https://api.lever.co/v0/postings/dunelabs?mode=json").respond(
        json=load_fixture("jobs/lever_dunelabs.json")
    )
    router.get("https://api.ashbyhq.com/posting-api/job-board/goneco").respond(404)
    router.head(url__regex=r"https://(boards\.greenhouse\.io|jobs\.lever\.co)/.*").respond(200)


def _add_boards(engine) -> None:
    """Boards as earlier runs or enrich leave them: not yet linked to a company."""
    with Session(engine) as s:
        for ats, slug, name in (("greenhouse", "acmepay", "Acme Pay"),
                                ("lever", "dunelabs", "Dune Labs"),
                                ("ashby", "goneco", "Gone Co")):
            s.add(JobBoard(ats=ats, slug=slug, name=name, found_via="earlier runs"))
        s.commit()


def _run(settings, engine) -> int:
    settings.hiring.read_job_boards = True
    with Session(engine) as s:
        if s.exec(select(JobBoard)).first() is None:
            _add_boards(engine)
    return pipeline.start_run(PARAMS, settings=settings, engine=engine, background=False,
                              stages=["discover"])


def test_discover_hiring(settings, engine) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_boards(router, load_fixture("jobs/greenhouse_acmepay.json"))
        run_id = _run(settings, engine)

    progress = repo.run_progress(engine, run_id)["discover"]
    assert progress.status == "done"
    assert (progress.ok, progress.skipped, progress.failed) == (2, 0, 1)
    assert progress.counts["pm_roles"] == 2
    assert progress.counts["companies_hiring"] == 2
    assert any("board not found" in err for _, err in progress.errors)

    with Session(engine) as s:
        companies = {c.name: c for c in s.exec(select(Company)).all()}
        assert set(companies) == {"Acme Pay", "Dune Labs"}
        assert companies["Acme Pay"].market == "SG"
        assert companies["Acme Pay"].careers_url == "https://boards.greenhouse.io/acmepay"
        assert companies["Dune Labs"].careers_url == "https://jobs.lever.co/dunelabs"
        jobs = s.exec(select(JobPosting)).all()
        # London/Berlin Head of Product is out of market and not stored
        assert {j.external_id for j in jobs} == {"101", "102", "104", "aaa-1", "aaa-2"}
        assert {j.external_id for j in jobs if j.is_pm} == {"101", "aaa-1"}
        assert all(j.link_status == "ok" for j in jobs if j.is_pm)
        assert len(s.exec(select(Signal).where(Signal.type == "hiring")).all()) == 2

    df = repo.results(engine)
    assert set(df["company"]) == {"Acme Pay", "Dune Labs"}
    acme = df[df["company"] == "Acme Pay"].iloc[0]
    assert acme["job_url"] == "https://boards.greenhouse.io/acmepay/jobs/101"
    assert acme["careers_url"] == "https://boards.greenhouse.io/acmepay"
    assert repo.results(engine, repo.ResultFilters(market="AE"))["company"].tolist() == [
        "Dune Labs"
    ]
    assert repo.results(engine, repo.ResultFilters(signal="funding")).empty
    assert repo.results(engine, repo.ResultFilters(search="lending"))["company"].tolist() == [
        "Dune Labs"
    ]


def test_rerun_is_idempotent_and_closes_removed_roles(settings, engine) -> None:
    gh = load_fixture("jobs/greenhouse_acmepay.json")
    with respx.mock(assert_all_called=False) as router:
        _mock_boards(router, gh)
        run_id = _run(settings, engine)
        # Re-running the same stage for the same run does nothing new.
        pipeline.rerun_stage(run_id, "discover", settings=settings, engine=engine,
                             background=False)
    with Session(engine) as s:
        assert len(s.exec(select(StageItem)).all()) == 3
        assert len(s.exec(select(JobPosting)).all()) == 5

    # A new run where the PM role disappeared from the board closes it.
    gh2 = {"jobs": [j for j in gh["jobs"] if j["id"] != 101]}
    with respx.mock(assert_all_called=False) as router:
        _mock_boards(router, gh2)
        _run(settings, engine)
    with Session(engine) as s:
        job = s.exec(select(JobPosting).where(JobPosting.external_id == "101")).one()
        assert job.closed_at is not None and job.link_status == "dead"
        assert len(s.exec(select(Company)).all()) == 2  # no duplicates
    assert repo.results(engine)["company"].tolist() == ["Dune Labs"]


def test_dead_link_closes_role(settings, engine) -> None:
    with respx.mock(assert_all_called=False) as router:
        # respx matches routes in the order they were added: register the 404 first
        router.head("https://boards.greenhouse.io/acmepay/jobs/101").respond(404)
        _mock_boards(router, load_fixture("jobs/greenhouse_acmepay.json"))
        _run(settings, engine)
    with Session(engine) as s:
        job = s.exec(select(JobPosting).where(JobPosting.external_id == "101")).one()
        assert job.link_status == "dead" and job.closed_at is not None


def test_missing_board_is_skipped_from_then_on(settings, engine) -> None:
    with respx.mock(assert_all_called=False) as router:
        _mock_boards(router, load_fixture("jobs/greenhouse_acmepay.json"))
        _run(settings, engine)
        run2 = _run(settings, engine)
    with Session(engine) as s:
        gone = s.exec(select(JobBoard).where(JobBoard.slug == "goneco")).one()
        linked = s.exec(select(JobBoard).where(JobBoard.slug == "acmepay")).one()
        acme = s.exec(select(Company).where(Company.name == "Acme Pay")).one()
    assert gone.status == "not_found"
    assert linked.status == "ok" and linked.company_id == acme.id
    assert repo.run_progress(engine, run2)["discover"].failed == 0   # not asked again


def test_boards_are_not_read_by_default(settings, engine) -> None:
    _add_boards(engine)
    assert settings.hiring.read_job_boards is False
    with respx.mock(assert_all_called=False) as router:
        _mock_boards(router, load_fixture("jobs/greenhouse_acmepay.json"))
        run_id = pipeline.start_run(PARAMS, settings=settings, engine=engine,
                                    background=False, stages=["discover"])
        assert not router.calls   # no board API was asked
    prog = repo.run_progress(engine, run_id)["discover"]
    assert (prog.ok, prog.failed) == (0, 0)
    with Session(engine) as s:
        assert s.exec(select(JobPosting)).all() == []


def test_interrupted_runs_are_marked(settings, engine) -> None:
    from scout.db.models import Run

    with Session(engine) as s:
        s.add(Run(status="running"))
        s.commit()
    assert pipeline.mark_interrupted(engine) == 1
    with Session(engine) as s:
        assert s.exec(select(Run)).one().status == "interrupted"
