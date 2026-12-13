"""Size from the balanced model (cached), founder-search skip rules, stop after enrich."""

from __future__ import annotations

import respx
from sqlmodel import Session, select

import scout.pipeline.runner as runner
from scout import pipeline
from scout.db import repo
from scout.db.models import Company, JobPosting
from scout.llm.schemas import CompanySizeGuess, PMRoleCheck
from scout.stages import company_size
from tests.fake_llm import FakeClient, FakeResponses, response
from tests.test_enrich import _mock_world, _seed_companies


def _guess(**kw) -> CompanySizeGuess:
    base = dict(known=True, size_band="500+", part_of_large_group=True,
                parent_or_group="Dune Group", is_recruitment_firm=False, confidence="high",
                reason="Dune Labs is part of Dune Group, which employs thousands.")
    base.update(kw)
    return CompanySizeGuess(**base)


def _answer(guess: CompanySizeGuess):
    def fn(kw):
        if kw["text_format"] is PMRoleCheck:  # discover's check on unclear job titles
            return response(parsed=PMRoleCheck(is_product_management_role=False,
                                               reason="not a PM role"))
        return response(parsed=guess)
    return fn


def test_enrich_asks_model_only_when_site_is_silent(settings, engine, monkeypatch) -> None:
    fake = FakeResponses(parse_fn=_answer(_guess()))
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    _seed_companies(engine)
    params = pipeline.RunParams(markets=["SG", "AE"], signals=["hiring"])
    with respx.mock(assert_all_called=False) as router:
        _mock_world(router)
        pipeline.start_run(params, settings=settings, engine=engine, background=False,
                           stages=["enrich"])
    size_calls = [c for c in fake.parse_calls if c["text_format"] is CompanySizeGuess]
    assert len(size_calls) == 1                       # Dune only: Acme states its headcount
    assert "Dune Labs" in size_calls[0]["input"][1]["content"]
    assert size_calls[0]["model"] == settings.models.balanced
    with Session(engine) as s:
        dune = s.exec(select(Company).where(Company.name == "Dune Labs")).one()
        acme = s.exec(select(Company).where(Company.name == "Acme Pay")).one()
    assert (dune.size_band, dune.size_method, dune.size_confidence) == \
        ("500+", "model estimate", "high")
    assert acme.size_method == "stated on website"

    # A new run uses the cache: no second question about Dune.
    with respx.mock(assert_all_called=False) as router:
        _mock_world(router)
        pipeline.start_run(params, settings=settings, engine=engine, background=False,
                           stages=["enrich"])
    assert len([c for c in fake.parse_calls if c["text_format"] is CompanySizeGuess]) == 1


def test_unknown_to_model_falls_back_to_stage_or_nothing(settings, engine, monkeypatch) -> None:
    fake = FakeResponses(parse_fn=_answer(_guess(
        known=False, size_band="unknown", part_of_large_group=False, parent_or_group=None,
        confidence="low", reason="I do not recognise this company.")))
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    with Session(engine) as s:
        c = Company(name="Dune Labs", market="AE", stage="seed")
        s.add(c)
        s.commit()
        assert c.id is not None
        cid = c.id
        s.add(JobPosting(company_id=cid, source="workable_search", external_id="w1",
                         title="Product Manager", job_url="https://x/w1", is_pm=True))
        s.commit()
    with respx.mock(assert_all_called=False) as router:
        _mock_world(router)
        pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                           engine=engine, background=False, stages=["enrich"])
    with Session(engine) as s:
        dune = s.get(Company, cid)
    assert dune is not None and (dune.size_band, dune.size_method) == ("11–50",
                                                                        "from funding stage")
    assert company_size.cached(settings.data_dir, cid) is not None  # "unknown" is cached too


def _company(engine, **kw) -> int:
    with Session(engine) as s:
        c = Company(name="Acme Pay", domain="acmepay.sg", market="SG", **kw)
        s.add(c)
        s.commit()
        s.add(JobPosting(company_id=c.id, source="greenhouse", external_id="1",
                         title="Product Manager", job_url="https://x/1", is_pm=True))
        s.commit()
        assert c.id is not None
        return c.id


def _founders(settings, engine):
    run_id = pipeline.start_run(pipeline.RunParams(signals=["hiring"]), settings=settings,
                                engine=engine, background=False, stages=["founders"])
    return repo.run_progress(engine, run_id)["founders"]


def test_any_large_estimate_is_skipped_even_low_confidence(settings, engine) -> None:
    _company(engine, size_band="500+", size_method="model estimate", size_confidence="low")
    prog = _founders(settings, engine)
    assert (prog.skipped, prog.failed, prog.counts) == (1, 0, {"too_large": 1})


def test_small_company_is_searched(settings, engine) -> None:
    _company(engine, size_band="51–200", size_method="model estimate", size_confidence="low")
    prog = _founders(settings, engine)   # no key: reaching the search means a failed item
    assert prog.failed == 1 and "OPENAI_API_KEY" in prog.errors[0][1]


def test_founders_at_large_companies_are_hidden(settings, engine) -> None:
    from scout.db.models import EmailAddress, Person

    cid = _company(engine, size_band="11–50", size_method="stated on website",
                   size_confidence="medium")
    with Session(engine) as s:
        p = Person(company_id=cid, full_name="Priya Raman", first_name="priya",
                   source_url="https://acmepay.sg/about", evidence_quote="Priya Raman, CEO")
        s.add(p)
        s.commit()
        s.add(EmailAddress(person_id=p.id, address="priya@acmepay.sg", rule="first_name@domain"))
        s.commit()
    assert repo.results(engine)["founder"].tolist() == ["Priya Raman"]
    with Session(engine) as s:
        c = s.get(Company, cid)
        assert c is not None
        c.size_band = "500+"
        s.add(c)
        s.commit()
    df = repo.results(engine)
    assert df["company"].tolist() == ["Acme Pay"]          # the company still shows
    assert df["founder"].isna().all() and df["founder_email"].isna().all()
    with Session(engine) as s:                              # the data is kept
        assert s.exec(select(Person)).one().full_name == "Priya Raman"
    # no new address and no draft for them either
    from scout.stages.base import StageContext
    from scout.stages.draft import DraftStage
    from scout.stages.emails import Emails

    ctx = StageContext(settings=settings, engine=engine, http=None,  # type: ignore[arg-type]
                       run_id=0, params=pipeline.RunParams())
    assert Emails().pending(ctx) == [] and DraftStage().pending(ctx) == []


def test_confident_large_estimate_is_skipped(settings, engine) -> None:
    _company(engine, size_band="500+", size_method="model estimate", size_confidence="medium")
    prog = _founders(settings, engine)
    assert (prog.skipped, prog.failed, prog.counts) == (1, 0, {"too_large": 1})


def test_recruitment_firms_are_skipped(settings, engine) -> None:
    cid = _company(engine, size_band="11–50", size_method="model estimate",
                   size_confidence="medium")
    company_size.store(settings.data_dir, cid, {
        "known": True, "band": "11–50", "confidence": "medium", "recruiter": True,
        "group": None, "reason": "A boutique recruitment firm."})
    prog = _founders(settings, engine)
    assert (prog.skipped, prog.failed, prog.counts) == (1, 0, {"recruiters": 1})
