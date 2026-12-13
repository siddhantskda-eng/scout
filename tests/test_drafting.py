"""Offer versions, draft writer and checker, draft stage, review actions and export."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
from sqlmodel import Session, select

import scout.pipeline.runner as runner
from scout import pipeline
from scout.db import repo
from scout.db.models import Company, Draft, EmailAddress, JobPosting, Person, Signal
from scout.drafting import offer as offer_mod
from scout.drafting.checker import MAX_WORDS, rule_problems, word_count
from scout.drafting.writer import OPT_OUT, finalize, greeting_name
from scout.llm.schemas import EmailDraft, FactCheck
from scout.settings import SenderCfg
from scout.stages import export
from tests.fake_llm import FakeClient, FakeResponses, response

FUNDING_URL = "https://news.example/acme-seed"
JOB_URL = "https://boards.greenhouse.io/acmepay/jobs/1"


# --- offer ----------------------------------------------------------------------------


def test_offer_versions_and_restore(settings, engine) -> None:
    data = settings.data_dir
    first = offer_mod.current(engine, data)            # seeded from offer.example.md
    assert (data / "offer.md").read_text() == first.text
    assert offer_mod.current(engine, data).version_id == first.version_id  # no new version

    second = offer_mod.save(engine, data, "# My offer\n\nPM coaching.\n")
    assert second.version_id != first.version_id
    assert offer_mod.save(engine, data, "# My offer\n\nPM coaching.\n").version_id == \
        second.version_id                              # identical text: same version
    assert len(offer_mod.versions(engine)) == 2
    assert len(list((data / "offers").glob("offer-*.md"))) == 2

    restored = offer_mod.restore(engine, data, first.version_id)
    assert restored.version_id == first.version_id and restored.text == first.text
    assert offer_mod.current(engine, data).version_id == first.version_id
    assert offer_mod.versions(engine)[0].id == first.version_id

    (data / "offer.md").write_text("# Hand edited\n")  # edits outside the app are versioned
    assert offer_mod.current(engine, data).text == "# Hand edited\n"
    assert len(offer_mod.versions(engine)) == 3


# --- writer and checker -----------------------------------------------------------------


@pytest.mark.parametrize(("full", "first", "expected"), [
    ("Tan Wei Ming", "weiming", "Wei Ming"),
    ("Priya Raman", "priya", "Priya"),
    ("José Álvarez", "jose", "José"),
    ("Mohammed Al-Farsi", "x", "Mohammed"),
])
def test_greeting_name(full, first, expected) -> None:
    assert greeting_name(full, first) == expected


def _draft(body: str = "Hi Priya, congrats on the seed round.", facts=None) -> EmailDraft:
    return EmailDraft(subject="Your seed round", body=body,
                      facts=facts if facts is not None else
                      [{"claim": "raised a seed round", "source_url": FUNDING_URL}])


def test_rule_problems() -> None:
    allowed = {FUNDING_URL, JOB_URL}
    assert rule_problems(_draft(), allowed) == []
    assert any("no sourced fact" in p for p in rule_problems(_draft(facts=[]), allowed))
    bad = _draft(facts=[{"claim": "x", "source_url": "https://elsewhere.example"}])
    assert any("not in the context" in p for p in rule_problems(bad, allowed))
    long = _draft(body=" ".join(["word"] * MAX_WORDS))
    assert any("words" in p for p in rule_problems(long, allowed))
    assert rule_problems(_draft(body="Congrats!"), allowed) == ["no exclamation marks"]
    assert word_count("Hi Wei Ming, it's great.") == 5


def test_finalize_adds_signature_and_opt_out() -> None:
    body = finalize("Hi Priya,\n\nWorth a 20-minute call next week?",
                    SenderCfg(name="Siddhant", contact="sid@example.com"))
    assert body.endswith(f"Siddhant\nsid@example.com\n\n{OPT_OUT}")


# --- draft stage end to end ------------------------------------------------------------


@pytest.fixture
def founder(engine) -> int:
    with Session(engine) as s:
        c = Company(name="Acme Pay", domain="acmepay.sg", market="SG",
                    careers_url="https://boards.greenhouse.io/acmepay")
        s.add(c)
        s.commit()
        s.add(Signal(company_id=c.id, type="funding", source_url=FUNDING_URL, date="2026-11-30",
                     round="seed", amount_usd=3_000_000,
                     summary="Raised a USD 3M seed round led by Example Ventures"))
        s.add(JobPosting(company_id=c.id, source="greenhouse", external_id="1",
                         title="Senior Product Manager", job_url=JOB_URL, is_pm=True))
        p = Person(company_id=c.id, full_name="Priya Raman", first_name="priya",
                   title="Co-founder & CEO", source_url="https://acmepay.sg/about",
                   evidence_quote="Priya Raman, co-founder and CEO")
        s.add(p)
        s.commit()
        s.add(EmailAddress(person_id=p.id, address="priya@acmepay.sg", rule="first_name@domain",
                           mx_ok=True))
        s.commit()
        assert p.id is not None
        return p.id


class Writer:
    """Fake balanced writer + small fact checker. The first funding draft fails the check."""

    def __init__(self, fail_first_funding: bool = True) -> None:
        self.fail_first_funding = fail_first_funding
        self.writes: list[str] = []

    def __call__(self, kw):
        if kw["text_format"] is FactCheck:
            email = kw["input"][1]["content"]
            bad = "fifty million" in email
            return response(parsed=FactCheck(passed=not bad, unsupported_claims=(
                ["raised fifty million"] if bad else [])))
        user = kw["input"][1]["content"]
        variant = "funding" if user.rstrip().split("Angle: ")[-1].startswith("funding") else \
            "hiring"
        self.writes.append(variant)
        if variant == "funding":
            if self.fail_first_funding and self.writes.count("funding") == 1:
                return response(parsed=_draft("Hi Priya, congrats on raising fifty million."))
            return response(parsed=_draft("Hi Priya, congrats on the seed round."))
        return response(parsed=EmailDraft(
            subject="Your PM hire", body="Hi Priya, I saw the Senior Product Manager role.",
            facts=[{"claim": "hiring a Senior PM", "source_url": JOB_URL}]))


def test_draft_stage_review_and_export(settings, engine, founder, monkeypatch) -> None:
    settings.sender = SenderCfg(name="Siddhant", contact="sid@example.com")
    writer = Writer()
    fake = FakeResponses(parse_fn=writer)
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))

    run_id = pipeline.start_run(pipeline.RunParams(), settings=settings, engine=engine,
                                background=False, stages=["draft"])
    prog = repo.run_progress(engine, run_id)["draft"]
    assert (prog.ok, prog.failed) == (1, 0)
    assert prog.counts == {"drafts": 2, "check_failed": 0, "retried": 1}
    assert writer.writes == ["funding", "funding", "hiring"]
    # the retry carried the checker's feedback
    retry_input = [c["input"][1]["content"] for c in fake.parse_calls
                   if c["text_format"] is EmailDraft][1]
    assert "fifty million" in retry_input and "Fix these problems" in retry_input
    # the system prompt carries the offer and is identical across calls (prompt caching)
    systems = {c["input"][0]["content"] for c in fake.parse_calls
               if c["text_format"] is EmailDraft}
    assert len(systems) == 1 and "<offer>" in systems.pop()

    drafts = repo.person_drafts(engine, founder)
    assert set(drafts) == {"funding", "hiring"}
    fund = drafts["funding"]
    assert fund.check_passed and fund.status == "drafted"
    assert fund.body.endswith(f"Siddhant\nsid@example.com\n\n{OPT_OUT}")
    assert json.loads(fund.facts_json)[0]["source_url"] == FUNDING_URL
    assert repo.open_person_ids(engine) == [founder]
    assert repo.results(engine)["draft_status"].tolist() == ["drafted"]

    # Re-running with the same offer drafts nothing new.
    calls = len(fake.parse_calls)
    pipeline.start_run(pipeline.RunParams(), settings=settings, engine=engine,
                       background=False, stages=["draft"])
    assert len(fake.parse_calls) == calls

    # Review: edit + approve the hiring angle; approving funding later swaps the approval.
    assert drafts["hiring"].id is not None and fund.id is not None
    repo.save_edit(engine, drafts["hiring"].id, "Hi Priya, edited.\n\nSiddhant")
    repo.set_draft_status(engine, drafts["hiring"].id, "approved")
    repo.set_draft_status(engine, fund.id, "approved")
    statuses = {v: d.status for v, d in repo.person_drafts(engine, founder).items()}
    assert statuses == {"funding": "approved", "hiring": "drafted"}  # one approval per founder
    repo.set_draft_status(engine, drafts["hiring"].id, "approved")
    assert repo.results(engine)["draft_status"].tolist() == ["approved"]
    assert repo.open_person_ids(engine) == []

    # Export: approved drafts only, edited body, CSV + txt, status -> exported.
    res = export.write_csv(engine, settings.data_dir)
    assert res.count == 1 and res.warning is None
    assert res.csv_path is not None and res.txt_path is not None
    rows = list(csv.DictReader(res.csv_path.open()))
    assert rows[0]["founder_email"] == "priya@acmepay.sg"
    assert rows[0]["variant"] == "hiring" and rows[0]["body"].startswith("Hi Priya, edited.")
    assert "OPENAI" not in res.csv_path.read_text()
    assert res.txt_path.read_text().startswith("To: priya@acmepay.sg\nSubject: Your PM hire")
    assert repo.results(engine)["draft_status"].tolist() == ["exported"]
    assert export.write_csv(engine, settings.data_dir).count == 0  # nothing left to export


def test_redraft_skip_and_do_not_contact(settings, engine, founder, monkeypatch) -> None:
    fake = FakeResponses(parse_fn=Writer(fail_first_funding=False))
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    pipeline.start_run(pipeline.RunParams(), settings=settings, engine=engine,
                       background=False, stages=["draft"])
    funding = repo.person_drafts(engine, founder)["funding"]
    assert funding.id is not None

    # Skip: every draft of the founder; a normal run leaves skipped founders alone.
    repo.set_draft_status(engine, funding.id, "skipped")
    assert {d.status for d in repo.person_drafts(engine, founder).values()} == {"skipped"}
    offer_mod.save(engine, settings.data_dir, "# New offer\n")
    calls = len(fake.parse_calls)
    pipeline.start_run(pipeline.RunParams(), settings=settings, engine=engine,
                       background=False, stages=["draft"])
    assert len(fake.parse_calls) == calls

    # Redraft names the founder explicitly: new drafts with the new offer.
    pipeline.redraft([founder], settings=settings, engine=engine, background=False)
    drafts = repo.person_drafts(engine, founder)
    assert {d.status for d in drafts.values()} == {"drafted"}
    assert offer_mod.get(engine, drafts["funding"].offer_version_id).text == "# New offer\n"

    # Do not contact: shown in results, excluded from drafting and export.
    repo.add_dnc(engine, address="priya@acmepay.sg", reason="asked")
    repo.add_dnc(engine, address="priya@acmepay.sg", reason="again")  # idempotent
    assert repo.results(engine)["draft_status"].tolist() == ["do_not_contact"]
    calls = len(fake.parse_calls)
    pipeline.redraft([founder], settings=settings, engine=engine, background=False)
    assert len(fake.parse_calls) == calls
    assert drafts["funding"].id is not None
    repo.set_draft_status(engine, drafts["funding"].id, "approved")
    assert export.write_csv(engine, settings.data_dir).count == 0


def test_draft_without_key_fails_clearly(settings, engine, founder) -> None:
    run_id = pipeline.start_run(pipeline.RunParams(), settings=settings, engine=engine,
                                background=False, stages=["draft"])
    prog = repo.run_progress(engine, run_id)["draft"]
    assert prog.failed == 1 and "OPENAI_API_KEY" in prog.errors[0][1]
    with Session(engine) as s:
        assert s.exec(select(Draft)).all() == []


def test_bulk_warning() -> None:
    assert export.bulk_warning(100) is None
    assert "Spam Control Act" in (export.bulk_warning(101) or "")


def test_dnc_domain(engine) -> None:
    repo.add_dnc(engine, domain="Acme.sg")
    with Session(engine) as s:
        assert repo.is_dnc(s, "anyone@acme.sg", "acme.sg")
        assert not repo.is_dnc(s, "x@other.sg", "other.sg")


def test_export_csv_has_no_secrets_path(tmp_path: Path) -> None:
    # export columns are fixed: no key, no internal ids
    assert not any("key" in c or c.endswith("_id") for c in export.EXPORT_COLUMNS)
