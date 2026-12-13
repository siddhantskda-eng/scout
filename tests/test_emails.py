import pytest

from scout.emails.generate import address, email_domain, first_name, normalize_token
from scout.emails.mx import MXChecker


@pytest.mark.parametrize(
    ("full", "given", "expected"),
    [
        ("Priya Raman", "Priya", "priya"),
        ("Priya Raman", None, "priya"),
        ("José Álvarez", "José", "jose"),
        ("Tan Wei Ming", "Wei Ming", "weiming"),       # family name first
        ("Wei Ling Tan", "Wei Ling", "weiling"),       # multi-part given name
        ("Jean-Luc Picard", "Jean-Luc", "jeanluc"),
        ("Dr. Aisha Rahman", "Aisha", "aisha"),        # honorific dropped
        ("Mohammed Al-Farsi", "Mohammed", "mohammed"),
        ("Priya Raman", "Bob", "priya"),               # given name not in full name: ignored
        ("Zoë O'Brien", None, "zoe"),
    ],
)
def test_first_name(full: str, given: str | None, expected: str) -> None:
    assert first_name(full, given) == expected


def test_normalize_token() -> None:
    assert normalize_token("Søren") == "sren"  # ø has no ASCII decomposition: dropped
    assert normalize_token("Ç") == "c"


@pytest.mark.parametrize(
    ("domain", "expected"),
    [("www.acme.sg", "acme.sg"), ("acme.com.sg", "acme.com.sg"), ("jobs.acme.ae", "acme.ae"),
     ("https://www.acme.io/en", "acme.io")],
)
def test_email_domain(domain: str, expected: str) -> None:
    assert email_domain(domain) == expected


def test_address() -> None:
    assert address("Tan Wei Ming", "Wei Ming", "www.acme.com.sg") == "weiming@acme.com.sg"
    assert address("", None, "acme.sg") is None
    # a stored first name is used as-is, not re-derived from the full name
    assert address("Tan Wei Ming", None, "acme.sg", local="weiming") == "weiming@acme.sg"


async def test_mx_cache(tmp_path, monkeypatch) -> None:
    calls: list[str] = []

    async def fake_lookup(domain: str) -> bool | None:
        calls.append(domain)
        return {"acme.sg": True, "nomail.sg": False}.get(domain)

    monkeypatch.setattr(MXChecker, "_lookup", staticmethod(fake_lookup))
    mx = MXChecker(tmp_path)
    assert await mx.has_mx("acme.sg") is True
    assert await mx.has_mx("ACME.sg") is True       # cached, case-insensitive
    assert await mx.has_mx("nomail.sg") is False
    assert await mx.has_mx("timeout.sg") is None    # unknown results are not cached
    assert calls == ["acme.sg", "nomail.sg", "timeout.sg"]
    assert await MXChecker(tmp_path).has_mx("acme.sg") is True  # persisted on disk
    assert calls == ["acme.sg", "nomail.sg", "timeout.sg"]


@pytest.mark.live
async def test_mx_live(tmp_path) -> None:
    mx = MXChecker(tmp_path)
    assert await mx.has_mx("gmail.com") is True
    assert await mx.has_mx("example.invalid") is False
