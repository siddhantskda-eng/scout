import pytest

from scout.entities import normalize_company_name, same_company
from scout.settings import HiringCfg
from scout.stages.discover import is_pm_title, job_markets

CFG = HiringCfg(
    include=["product manager", "head of product", "product director", "product lead",
             "product owner", "vp product", "pm"],
    exclude=["marketing", "project", "intern", "product design"],
)


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Senior Product Manager, Payments", True),
        ("Head of Product", True),
        ("Product Manager", True),
        ("Senior Product Manager", True),
        ("Lead Product Manager", True),
        ("Group Product Manager", True),
        ("Principal Product Manager", True),
        ("Product Director, Issuing", True),
        ("(Senior) Product Director, Local Growth", True),
        ("Senior Product Director, AI & Agent", True),
        ("Product Lead, Growth Platform", True),
        ("Product Owner - Lending", True),
        ("VP Product", True),
        ("Growth PM, Listing Campaign", True),
        ("Senior Product Managers", True),
        ("PM, Internal Tools", True),  # "intern" must not match "Internal"
        ("Product Marketing Manager", False),
        ("Project Manager", False),
        ("Product Management Intern", False),
        ("Development Engineer", False),  # "pm" inside a word
        ("Backend Engineer", False),
        ("Head of Product Design", False),
        ("Product Design Lead", False),
        ("Product Manager, Design Systems", True),
    ],
)
def test_is_pm_title(title: str, expected: bool) -> None:
    assert is_pm_title(title, CFG) is expected


def test_default_and_example_config_keywords_match() -> None:
    from pathlib import Path

    import yaml

    from scout.settings import HiringCfg as Cfg

    example = yaml.safe_load(Path("config.example.yaml").read_text())["hiring"]["include"]
    assert set(Cfg().include) == set(example)
    example_ex = yaml.safe_load(Path("config.example.yaml").read_text())["hiring"]["exclude"]
    assert set(Cfg().exclude) == set(example_ex)
    assert "product director" in example


def test_job_markets() -> None:
    locs = {"SG": ["Singapore"], "AE": ["Dubai", "Abu Dhabi", "United Arab Emirates"]}
    assert job_markets(["Singapore, Singapore"], locs) == {"SG"}
    assert job_markets(["London", "Dubai"], locs) == {"AE"}
    assert job_markets(["Abu Dhabi, UAE", "Singapore"], locs) == {"SG", "AE"}
    assert job_markets(["Remote"], locs) == set()


@pytest.mark.parametrize(
    ("name", "norm"),
    [
        ("Acme Pay Pte. Ltd.", "acmepay"),
        ("Acme Pay Pte Ltd", "acmepay"),
        ("Dune Labs FZ-LLC", "dunelabs"),
        ("Crypto.com", "cryptocom"),
        ("PRISM+", "prism"),
        ("José Café Ltd", "josecafe"),
    ],
)
def test_normalize_company_name(name: str, norm: str) -> None:
    assert normalize_company_name(name) == norm


def test_same_company_fuzzy() -> None:
    assert same_company("Acme Payments Pte Ltd", "Acme Payments")
    assert same_company("Coins.ph", "Coinsph")
    assert not same_company("Acme Pay", "Zeta Pay")
