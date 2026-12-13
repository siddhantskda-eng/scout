"""Runner: cancel, crash + resume, idempotency, stage overview across runs, cost tagging."""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

import scout.pipeline.runner as runner
from scout import pipeline
from scout.db import repo
from scout.db.models import Company, LLMCall, Run
from scout.llm.client import Tier
from scout.llm.prompts import Prompt
from scout.llm.schemas import FactCheck
from scout.stages.base import StageContext, StageResult
from tests.fake_llm import FakeClient, FakeResponses, response


class Crash(BaseException):
    """Escapes the runner's item error handling, like the process being killed."""


class Counter:
    """A stage over items 0..9 that records every item it processes."""

    version = "1"
    depends_on: list[str] = []

    def __init__(self, name: str, *, uses_llm: bool = False, cancel_after: int | None = None,
                 crash_at: int | None = None) -> None:
        self.name = name
        self.uses_llm = uses_llm
        self.cancel_after, self.crash_at = cancel_after, crash_at
        self.seen: list[str] = []

    def pending(self, ctx: StageContext) -> list[str]:
        return [str(i) for i in range(10)]

    async def process(self, item: str, ctx: StageContext) -> StageResult:
        if self.crash_at is not None and int(item) == self.crash_at:
            raise Crash
        self.seen.append(item)
        if self.uses_llm and ctx.llm is not None:
            await ctx.llm.parse(tier=Tier.SMALL, prompt=Prompt("p", "p-1", "sys"), input=item,
                                schema=FactCheck, max_output_tokens=50)
        if self.cancel_after is not None and len(self.seen) == self.cancel_after:
            pipeline.cancel_run(ctx.run_id, ctx.engine)
        return StageResult("ok", {"things": 1})


@pytest.fixture
def stages(monkeypatch, settings):
    settings.limits.concurrency = 1  # deterministic order
    registry: dict[str, Counter] = {}
    monkeypatch.setattr(runner, "build_stages", lambda: registry)
    monkeypatch.setattr(runner, "ordered_names", lambda: list(registry))
    return registry


def _run(settings, engine, **kw) -> int:
    return pipeline.start_run(pipeline.RunParams(), settings=settings, engine=engine,
                              background=False, **kw)


def test_cancel_then_resume(settings, engine, stages) -> None:
    a = stages["a"] = Counter("a", cancel_after=3)
    b = stages["b"] = Counter("b")
    run_id = _run(settings, engine)
    with Session(engine) as s:
        assert s.get(Run, run_id).status == "cancelled"  # type: ignore[union-attr]
    prog = repo.run_progress(engine, run_id)
    assert prog["a"].status == "cancelled" and prog["a"].done == 3
    assert "b" not in prog and b.seen == []

    a.cancel_after = None
    pipeline.resume_run(run_id, settings=settings, engine=engine, background=False)
    assert a.seen == [str(i) for i in range(10)]          # 0-2 were not redone
    assert b.seen == [str(i) for i in range(10)]
    prog = repo.run_progress(engine, run_id)
    assert (prog["a"].status, prog["a"].done, prog["a"].counts) == ("done", 10, {"things": 10})
    with Session(engine) as s:
        assert s.get(Run, run_id).status == "done"  # type: ignore[union-attr]
    with pytest.raises(ValueError, match="only"):
        pipeline.resume_run(run_id, settings=settings, engine=engine, background=False)


def test_crash_mid_stage_then_resume(settings, engine, stages) -> None:
    a = stages["a"] = Counter("a", crash_at=4)
    with pytest.raises(Crash):
        _run(settings, engine)
    run = repo.latest_run(engine)
    assert run is not None and run.id is not None and run.status == "running"
    assert pipeline.mark_interrupted(engine) == 1            # what the next app start does
    assert repo.latest_run(engine).status == "interrupted"  # type: ignore[union-attr]

    a.crash_at = None
    pipeline.resume_run(run.id, settings=settings, engine=engine, background=False)
    assert sorted(a.seen, key=int) == [str(i) for i in range(10)]  # each item exactly once
    assert repo.run_progress(engine, run.id)["a"].ok == 10

    # Re-running a finished stage does nothing new (idempotent).
    pipeline.rerun_stage(run.id, "a", settings=settings, engine=engine, background=False)
    assert len(a.seen) == 10


def test_stage_overview_falls_back_to_earlier_runs(settings, engine, stages) -> None:
    stages["a"] = Counter("a")
    stages["b"] = Counter("b")
    first = _run(settings, engine)
    second = _run(settings, engine, stages=["b"])            # like a Redraft-only run
    overview = repo.stage_overview(engine)
    assert overview["a"][0] == first and overview["b"][0] == second


def test_llm_cost_is_tagged_per_item(settings, engine, stages, monkeypatch) -> None:
    fake = FakeResponses(parse_fn=lambda kw: response(
        parsed=FactCheck(passed=True, unsupported_claims=[]), inp=1000, out=100))
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    with Session(engine) as s:
        s.add(Company(id=3, name="Acme Pay"))
        s.commit()
    stages["enrich"] = Counter("enrich", uses_llm=True)
    run_id = _run(settings, engine)
    with Session(engine) as s:
        keys = sorted(c.item_key or "" for c in s.exec(select(LLMCall)).all())
    assert keys == [str(i) for i in range(10)]
    df = repo.cost_by_company(engine, run_id)
    assert len(df) == 10 and df["Calls"].sum() == 10
    assert "Acme Pay" in df["Company"].tolist()              # item "3" is company 3
    assert df["Cost USD"].sum() == pytest.approx(repo.get_run(engine, run_id).cost_usd,  # type: ignore[union-attr]
                                                 abs=1e-3)


def test_budget_stop_skips_later_llm_stages(settings, engine, stages, monkeypatch) -> None:
    fake = FakeResponses(parse_fn=lambda kw: response(
        parsed=FactCheck(passed=True, unsupported_claims=[]), inp=10_000_000, out=0))
    monkeypatch.setattr(runner, "_llm_client", FakeClient(fake))
    settings.limits.max_usd_per_run = 0.5
    a = stages["a"] = Counter("a", uses_llm=True)
    stages["plain"] = Counter("plain")
    c = stages["c"] = Counter("c", uses_llm=True)
    run_id = _run(settings, engine)
    prog = repo.run_progress(engine, run_id)
    assert repo.get_run(engine, run_id).status == "stopped_budget"  # type: ignore[union-attr]
    assert prog["a"].status == "stopped_budget" and len(a.seen) < 10
    assert prog["plain"].status == "done"                     # non-LLM stages still run
    assert prog["c"].status == "stopped_budget" and c.seen == []


def test_stop_after_then_continue(settings, engine, stages) -> None:
    for name in ("discover", "enrich", "founders", "emails"):
        stages[name] = Counter(name)
    run_id = pipeline.start_run(pipeline.RunParams(stop_after="enrich"), settings=settings,
                                engine=engine, background=False)
    assert set(repo.run_progress(engine, run_id)) == {"discover", "enrich"}
    assert stages["founders"].seen == []
    pipeline.continue_run(run_id, settings=settings, engine=engine, background=False)
    prog = repo.run_progress(engine, run_id)
    assert set(prog) == {"discover", "enrich", "founders", "emails"}
    assert len(stages["discover"].seen) == 10            # not run again
    with pytest.raises(ValueError, match="nothing left"):
        pipeline.continue_run(run_id, settings=settings, engine=engine, background=False)


def test_continue_and_resume_to_a_chosen_stop(settings, engine, stages) -> None:
    for name in ("discover", "enrich", "founders", "emails", "draft"):
        stages[name] = Counter(name)
    run_id = pipeline.start_run(pipeline.RunParams(stop_after="enrich"), settings=settings,
                                engine=engine, background=False)
    pipeline.continue_run(run_id, stop_after="emails", settings=settings, engine=engine,
                          background=False)
    assert set(repo.run_progress(engine, run_id)) == {"discover", "enrich", "founders",
                                                      "emails"}
    assert stages["draft"].seen == []
    pipeline.continue_run(run_id, settings=settings, engine=engine, background=False)
    assert len(stages["draft"].seen) == 10

    # A cancelled run resumes up to a new stop point.
    stages["founders"] = Counter("founders", cancel_after=2)
    run2 = pipeline.start_run(pipeline.RunParams(), settings=settings, engine=engine,
                              background=False)
    assert repo.get_run(engine, run2).status == "cancelled"  # type: ignore[union-attr]
    stages["founders"].cancel_after = None
    pipeline.resume_run(run2, stop_after="emails", settings=settings, engine=engine,
                        background=False)
    prog = repo.run_progress(engine, run2)
    assert prog["emails"].status == "done" and "draft" not in prog
