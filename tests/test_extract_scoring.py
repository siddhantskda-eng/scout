from datetime import UTC, datetime

import pytest

from scout.connectors.base import WebsiteHint
from scout.connectors.web import extract
from scout.scoring import (
    ICPInputs,
    SizeInputs,
    band_for,
    estimate_size,
    icp_components,
    icp_score,
    size_from_stage,
)
from scout.stages.enrich import choose_website, guess_domains, title_matches

# --- domains ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "domain"),
    [
        ("https://www.acme.sg/en", "acme.sg"),
        ("https://jobs.acme.com.sg/x", "acme.com.sg"),
        ("acme.ae", "acme.ae"),
        ("https://coins.ph/en-ph/", "coins.ph"),
        ("https://localhost/", None),
    ],
)
def test_registrable_domain(url: str, domain: str | None) -> None:
    assert extract.registrable_domain(url) == domain


def test_is_company_site_excludes_ats_and_social() -> None:
    assert extract.is_company_site("https://www.acme.sg/")
    for url in ("https://www.greenhouse.com", "https://jobs.lever.co/acme",
                "https://www.linkedin.com/company/acme", "https://bit.ly/x", "mailto:a@b.c"):
        assert not extract.is_company_site(url)


@pytest.mark.parametrize(
    ("name", "domain", "ok"),
    [("Pave Bank", "pavebank.com", True), ("Coins.ph", "coins.ph", True),
     ("OKX", "okx.com", True), ("Acme Pay Pte Ltd", "acmepay.sg", True),
     ("Acme Pay", "mas.gov.sg", False)],
)
def test_name_matches_domain(name: str, domain: str, ok: bool) -> None:
    assert extract.name_matches_domain(name, domain) is ok


def test_guess_domains_and_title_match() -> None:
    assert guess_domains("PRISM+", "SG")[:2] == ["prismplus.com", "prismplus.sg"]
    assert "prism.com" in guess_domains("PRISM+", "SG")
    assert guess_domains("Dune Labs", "AE")[:2] == ["dunelabs.com", "dunelabs.ae"]
    # Names with symbols must appear as written
    assert title_matches("PRISM+", "<title>PRISM+ | Monitors and TVs</title>")
    assert not title_matches("PRISM+", "<title>Prism - Data platform</title>")
    assert title_matches("Pave Bank", "<title>Pave Bank: banking for...</title>")
    assert not title_matches("Pave Bank", "<title>Paving supplies</title>")


# --- pages ------------------------------------------------------------------

HOME = """<html><head><title>Acme Pay</title></head><body>
<nav><a href="/about-us">About</a> <a href="/company/leadership">Leadership</a>
<a href="https://jobs.lever.co/acmepay">Careers</a> <a href="/blog">Blog</a>
<a href="https://twitter.com/acme">X</a> <a href="https://other.com/team">Partner team</a></nav>
<script>var team = "not text";</script><p>Payments for Southeast Asia.</p></body></html>"""


def test_html_to_text_drops_scripts() -> None:
    text = extract.html_to_text(HOME)
    assert "Payments for Southeast Asia." in text
    assert "not text" not in text


def test_site_pages() -> None:
    links = extract.links(HOME, "https://www.acmepay.sg/")
    found = extract.site_pages(links, "acmepay.sg")
    assert found["about"] == "https://www.acmepay.sg/about-us"
    assert found["team"] == "https://www.acmepay.sg/company/leadership"
    assert found["careers"] == "https://jobs.lever.co/acmepay"
    assert "press" not in found


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("We are a team of 45 people across Asia.", 45),
        ("Today over 1,200 employees work with us.", 1200),
        ("Join our 30-strong team in Dubai.", 30),
        ("850+ Employees 69 Nationalities", 850),
        ("Trusted by 10 million people every day.", None),
        ("We raised $3 million in 2024.", None),
    ],
)
def test_stated_headcount(text: str, count: int | None) -> None:
    hc = extract.stated_headcount(text)
    assert (hc.count if hc else None) == count
    if hc:
        assert str(count) in hc.quote.replace(",", "")


def test_count_team_members() -> None:
    html = """<body><h2>Our Team</h2>
    <div class="member"><h3>Priya Raman</h3><p>CEO</p></div>
    <div class="member"><h3>Tan Wei Ming</h3><p>CTO</p></div>
    <div class="member"><span class="team-name">José Álvarez</span></div>
    <div class="member"><h3>Omar Al-Farsi</h3></div>
    <h3>Join Us</h3><h3>Read More</h3><h4>Singapore Office</h4></body>"""
    assert extract.count_team_members(html) == 3  # accented name is skipped by the regex


def test_freezone() -> None:
    assert extract.freezone("Regulated by the DFSA, registered in the DIFC.") == "DIFC"
    assert extract.freezone("Licensed in Abu Dhabi Global Market") == "ADGM"
    assert extract.freezone("Dubai Silicon Oasis") is None


# --- size -------------------------------------------------------------------


def test_bands() -> None:
    assert [band_for(n) for n in (3, 10, 11, 50, 51, 200, 201, 500, 501)] == [
        "1–10", "1–10", "11–50", "11–50", "51–200", "51–200", "201–500", "201–500", "500+"]


def test_size_stated_wins_and_agreement_raises_confidence() -> None:
    est = estimate_size(SizeInputs(stated=40, stated_quote="team of 40", team_count=12))
    assert est is not None
    assert (est.band, est.method, est.confidence) == ("11–50", "stated on website", "high")
    alone = estimate_size(SizeInputs(stated=40))
    assert alone is not None and alone.confidence == "medium"


def test_size_from_team_page() -> None:
    est = estimate_size(SizeInputs(team_count=6))
    assert est is not None
    assert (est.band, est.method, est.confidence) == ("1–10", "from team page", "low")
    assert estimate_size(SizeInputs(team_count=2)) is None  # too few names to count


def test_size_conflict_is_flagged() -> None:
    est = estimate_size(SizeInputs(stated=20, team_count=300))
    assert est is not None
    assert est.band == "11–50"
    assert est.method == "stated on website; evidence conflicts"
    assert est.confidence == "low"
    # a smaller team page is a subset of staff, not a conflict
    small = estimate_size(SizeInputs(stated=300, team_count=8))
    assert small is not None and "conflicts" not in small.method


def test_nothing_on_the_site_means_no_rule_estimate() -> None:
    assert estimate_size(SizeInputs()) is None
    stage = size_from_stage("seed")
    assert stage is not None and (stage.band, stage.method) == ("11–50", "from funding stage")
    assert size_from_stage(None) is None


# --- ICP --------------------------------------------------------------------

WEIGHTS = {"stage": 0.3, "size": 0.2, "recency": 0.2, "pm_roles": 0.2, "sector": 0.1}
NOW = datetime(2026, 12, 7, tzinfo=UTC)


def test_icp_ideal_company_scores_high() -> None:
    inp = ICPInputs(stage="series-a", size_band="11–50", last_signal_date="2026-12-01",
                    pm_roles=3, sector_match=True)
    assert icp_score(inp, WEIGHTS, NOW) >= 95


def test_icp_enterprise_and_stale_scores_low() -> None:
    inp = ICPInputs(stage="series-d", size_band="500+", last_signal_date="2025-06-01",
                    pm_roles=0, sector_match=False)
    assert icp_score(inp, WEIGHTS, NOW) <= 5


def test_icp_components_unknowns_are_neutral() -> None:
    comps = icp_components(ICPInputs(None, None, None, 1, None), NOW)
    assert comps == {"stage": 0.4, "size": 0.4, "recency": 0.4, "pm_roles": 0.7, "sector": 0.5}


def test_icp_recency_decays_over_lookback() -> None:
    fresh = icp_components(ICPInputs(None, None, "2026-12-07", 1, None), NOW)["recency"]
    half = icp_components(ICPInputs(None, None, "2026-06-07", 1, None), NOW)["recency"]
    old = icp_components(ICPInputs(None, None, "2025-01-01", 1, None), NOW)["recency"]
    assert fresh == 1.0 and 0.45 < half < 0.55 and old == 0.0


def test_choose_website_prefers_name_match_then_structural() -> None:
    hints = [WebsiteHint("https://partner.com/", True), WebsiteHint("https://acmepay.sg/", False)]
    assert choose_website("Acme Pay", hints) == "https://acmepay.sg/"
    assert choose_website("Zeta", hints) == "https://partner.com/"
    assert choose_website("Zeta", [WebsiteHint("https://partner.com/", False)]) is None
