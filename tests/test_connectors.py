import httpx
import pytest
import respx

from scout.connectors.base import BoardNotFound, Http
from scout.connectors.jobs import ashby, board_from_url, greenhouse, lever, workable
from tests.conftest import load_fixture


def test_greenhouse_parse() -> None:
    jobs = greenhouse.parse(load_fixture("jobs/greenhouse_acmepay.json"))
    assert len(jobs) == 4
    j = jobs[0]
    assert j.external_id == "101"
    assert j.job_url == "https://boards.greenhouse.io/acmepay/jobs/101"
    assert j.locations == ("Singapore",)
    assert jobs[2].locations == ("London", "Berlin")


def test_lever_parse() -> None:
    jobs = lever.parse(load_fixture("jobs/lever_dunelabs.json"))
    assert jobs[0].job_url == "https://jobs.lever.co/dunelabs/aaa-1"
    assert jobs[0].locations == ("Dubai", "Riyadh")
    assert jobs[0].posted_at and jobs[0].posted_at.startswith("2026")


def test_ashby_parse_skips_unlisted() -> None:
    jobs = ashby.parse(load_fixture("jobs/ashby_sample.json"))
    assert [j.external_id for j in jobs] == ["x1"]
    assert "Abu Dhabi" in jobs[0].locations
    assert "United Arab Emirates" in jobs[0].locations


def test_workable_parse() -> None:
    jobs = workable.parse(load_fixture("jobs/workable_sample.json"))
    assert len(jobs) == 1
    assert jobs[0].job_url == "https://apply.workable.com/j/ABC123"
    assert jobs[0].location == "Singapore, Singapore"


@pytest.mark.parametrize(("url", "board"), [
    ("https://boards.greenhouse.io/acmepay", ("greenhouse", "acmepay")),
    ("https://job-boards.greenhouse.io/acmepay/jobs/123", ("greenhouse", "acmepay")),
    ("https://boards.greenhouse.io/embed/job_board/js?for=acmepay", ("greenhouse", "acmepay")),
    ("https://jobs.lever.co/dunelabs/aaa-1/apply", ("lever", "dunelabs")),
    ("https://jobs.ashbyhq.com/Aspora", ("ashby", "Aspora")),
    ("https://apply.workable.com/prismplus/j/ABC123/", ("workable", "prismplus")),
    ("https://smartcrowd.workable.com/", ("workable", "smartcrowd")),
    ("https://www.greenhouse.com/", None),           # the vendor, not a board
    ("https://apply.workable.com/j/ABC123", None),   # a job link without the account
    ("https://jobs.workable.com/view/abc", None),    # cross-company search, not a board
    ("https://acmepay.sg/careers", None),
])
def test_board_from_url(url: str, board: tuple[str, str] | None) -> None:
    assert board_from_url(url) == board


@respx.mock
async def test_http_404_raises_board_not_found() -> None:
    respx.get("https://boards-api.greenhouse.io/robots.txt").respond(404)
    respx.get("https://boards-api.greenhouse.io/v1/boards/nope/jobs").respond(404)
    http = Http(rps=1000, backoff_base=0)
    with pytest.raises(BoardNotFound):
        await greenhouse.Greenhouse(http).list_jobs("nope")
    await http.aclose()


@respx.mock
async def test_http_retries_on_503() -> None:
    respx.get("https://api.lever.co/robots.txt").respond(200, text="User-agent: *\nAllow: /\n")
    route = respx.get("https://api.lever.co/v0/postings/x?mode=json").mock(
        side_effect=[httpx.Response(503), httpx.Response(200, json=[])]
    )
    http = Http(rps=1000, backoff_base=0)
    assert await lever.Lever(http).list_jobs("x") == []
    assert route.call_count == 2
    await http.aclose()


@respx.mock
async def test_robots_disallow_blocks_request() -> None:
    respx.get("https://example.com/robots.txt").respond(
        200, text="User-agent: *\nDisallow: /private/\n"
    )
    page = respx.get("https://example.com/private/x").respond(200)
    http = Http(rps=1000, backoff_base=0)
    assert await http.request("GET", "https://example.com/private/x") is None
    assert not page.called
    await http.aclose()


@respx.mock
async def test_robots_longest_match_wins() -> None:
    respx.get("https://news.example/robots.txt").respond(
        200, text="User-agent: *\nDisallow: /\nAllow: /topics/\n"
    )
    http = Http(rps=1000, backoff_base=0)
    assert await http.robots.allowed("https://news.example/topics/x")
    assert not await http.robots.allowed("https://news.example/rss/search?q=x")
    await http.aclose()
