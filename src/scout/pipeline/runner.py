"""Runs stages in a background thread, records progress in the DB, resumes from stage_item.

The UI and CLI both start work here. Progress lives only in the DB, so a reopened browser
tab sees the live run. One run at a time per process.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import random
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from scout.connectors.base import Http
from scout.db.models import Run, RunStage, StageItem, utcnow
from scout.db.session import get_engine
from scout.llm.client import LLM, BudgetExceeded, current_item
from scout.log import get_logger
from scout.pipeline.registry import build_stages, ordered_names
from scout.settings import Settings, get_settings
from scout.stages.base import RunParams, Stage, StageContext, StageResult

ITEM_RETRIES = 2  # a failed item is retried twice, then marked failed
PROGRESS_EVERY_S = 1.0

_lock = threading.Lock()
_llm_client: Any = None  # tests inject a fake OpenAI client here
_threads: dict[int, threading.Thread] = {}


class RunInProgress(RuntimeError):
    pass


# --- Public API -----------------------------------------------------------


def start_run(
    params: RunParams,
    *,
    settings: Settings | None = None,
    engine: Engine | None = None,
    stages: list[str] | None = None,
    background: bool = True,
) -> int:
    settings = settings or get_settings()
    engine = engine or get_engine()
    with _lock:
        if active_run_id() is not None:
            raise RunInProgress("A run is already in progress")
        with Session(engine) as s:
            run = Run(params_json=json.dumps(params.to_dict()), status="running")
            s.add(run)
            s.commit()
            s.refresh(run)
            assert run.id is not None
            run_id = run.id
        names = stages or stages_for(params)
        _launch(run_id, names, settings, engine, background)
    return run_id


def stages_for(params: RunParams) -> list[str]:
    """The stages a run covers: up to `stop_after` when set, only draft for a Redraft."""
    if params.person_ids:
        return ["draft"]
    names = ordered_names()
    if params.stop_after in names:
        return names[: names.index(params.stop_after) + 1]
    return names


def remaining_stages(params: RunParams) -> list[str]:
    """Stages after `stop_after`: what Continue runs."""
    names = ordered_names()
    if params.stop_after not in names:
        return []
    return names[names.index(params.stop_after) + 1:]


_KEEP = object()


def continue_run(
    run_id: int,
    *,
    stop_after: str | None = None,
    settings: Settings | None = None,
    engine: Engine | None = None,
    background: bool = True,
) -> None:
    """Run the stages a 'stop after' run left out, on the same run, up to `stop_after`
    (None: to the end)."""
    settings = settings or get_settings()
    engine = engine or get_engine()
    with _lock:
        if active_run_id() is not None:
            raise RunInProgress("A run is already in progress")
        with Session(engine) as s:
            run = s.get(Run, run_id)
            if run is None:
                raise ValueError(f"No run {run_id}")
            params = RunParams.from_dict(json.loads(run.params_json))
            names = remaining_stages(params)
            if not names:
                raise ValueError(f"Run {run_id} has nothing left to continue")
            if stop_after in names:
                names = names[: names.index(stop_after) + 1]
            # Still short of the last stage: remember where we stopped, for the next Continue.
            params.stop_after = names[-1] if names[-1] != ordered_names()[-1] else None
            run.params_json = json.dumps(params.to_dict())
            run.status, run.cancel_requested, run.finished_at = "running", False, None
            s.add(run)
            s.commit()
        _launch(run_id, names, settings, engine, background)


def rerun_stage(
    run_id: int,
    stage: str,
    *,
    settings: Settings | None = None,
    engine: Engine | None = None,
    background: bool = True,
) -> None:
    settings = settings or get_settings()
    engine = engine or get_engine()
    with _lock:
        if active_run_id() is not None:
            raise RunInProgress("A run is already in progress")
        with Session(engine) as s:
            run = s.get(Run, run_id)
            if run is None:
                raise ValueError(f"No run {run_id}")
            run.status, run.cancel_requested, run.finished_at = "running", False, None
            s.add(run)
            s.commit()
        _launch(run_id, [stage], settings, engine, background)


RESUMABLE = ("interrupted", "cancelled", "failed")


def resume_run(
    run_id: int,
    *,
    stop_after: object = _KEEP,
    settings: Settings | None = None,
    engine: Engine | None = None,
    background: bool = True,
) -> None:
    """Continue an interrupted, cancelled or failed run: finished items are not redone.
    `stop_after` replaces the run's stop point (None: run to the end)."""
    settings = settings or get_settings()
    engine = engine or get_engine()
    with _lock:
        if active_run_id() is not None:
            raise RunInProgress("A run is already in progress")
        with Session(engine) as s:
            run = s.get(Run, run_id)
            if run is None:
                raise ValueError(f"No run {run_id}")
            if run.status not in RESUMABLE:
                raise ValueError(f"Run {run_id} is {run.status}; only {RESUMABLE} can resume")
            params = RunParams.from_dict(json.loads(run.params_json))
            if stop_after is not _KEEP:
                params.stop_after = stop_after if isinstance(stop_after, str) else None
                run.params_json = json.dumps(params.to_dict())
            run.status, run.cancel_requested, run.finished_at = "running", False, None
            run.error = None
            s.add(run)
            s.commit()
        _launch(run_id, stages_for(params), settings, engine, background)


def redraft(
    person_ids: list[int],
    *,
    settings: Settings | None = None,
    engine: Engine | None = None,
    background: bool = True,
) -> int:
    """A draft-only run for these founders, with the current offer."""
    return start_run(RunParams(person_ids=sorted(set(person_ids))), settings=settings,
                     engine=engine, stages=["draft"], background=background)


def cancel_run(run_id: int, engine: Engine | None = None) -> None:
    with Session(engine or get_engine()) as s:
        run = s.get(Run, run_id)
        if run and run.status == "running":
            run.cancel_requested = True
            s.add(run)
            s.commit()


def active_run_id() -> int | None:
    for run_id, t in list(_threads.items()):
        if t.is_alive():
            return run_id
        _threads.pop(run_id, None)
    return None


def mark_interrupted(engine: Engine | None = None) -> int:
    """Runs left 'running' with no live thread (crash, app closed) become 'interrupted'."""
    live = active_run_id()
    n = 0
    with Session(engine or get_engine()) as s:
        for run in s.exec(select(Run).where(Run.status == "running")).all():
            if run.id != live:
                run.status, run.finished_at = "interrupted", utcnow()
                s.add(run)
                for rs in s.exec(
                    select(RunStage).where(RunStage.run_id == run.id, RunStage.status == "running")
                ).all():
                    rs.status = "interrupted"
                    s.add(rs)
                n += 1
        s.commit()
    return n


# --- Internals ------------------------------------------------------------


def _launch(
    run_id: int, names: list[str], settings: Settings, engine: Engine, background: bool
) -> None:
    def target() -> None:
        asyncio.run(_run(run_id, names, settings, engine))

    if background:
        t = threading.Thread(target=target, name=f"scout-run-{run_id}", daemon=True)
        _threads[run_id] = t
        t.start()
    else:
        _threads[run_id] = threading.current_thread()
        try:
            target()
        finally:
            _threads.pop(run_id, None)


async def _run(run_id: int, names: list[str], settings: Settings, engine: Engine) -> None:
    log = get_logger(run_id=run_id)
    stages = build_stages()
    with Session(engine) as s:
        run = s.get(Run, run_id)
        assert run is not None
        params = RunParams.from_dict(json.loads(run.params_json))

    http = Http(rps=settings.limits.per_host_rps)
    final = "done"
    try:
        ctx = StageContext(
            settings=settings, engine=engine, http=http, run_id=run_id, params=params,
            is_cancelled=lambda: _cancel_requested(engine, run_id),
        )
        budget_hit = False
        for name in names:
            stage = stages.get(name)
            if stage is None:
                continue
            if budget_hit and stage.uses_llm:
                _write_stage(engine, run_id, name, "stopped_budget", _Tally(), finished=True)
                continue
            stage_ctx = dataclasses.replace(
                ctx, llm=LLM(settings, engine, run_id=run_id, stage=name, client=_llm_client)
            )
            status = await _run_stage(stage, stage_ctx)
            if status == "cancelled":
                final = "cancelled"
                break
            if status == "stopped_budget":
                budget_hit = True
                final = "stopped_budget"
    except Exception as exc:  # unexpected runner failure
        log.exception("run_failed")
        final = "failed"
        _finish(engine, run_id, final, error=repr(exc))
        return
    finally:
        await http.aclose()
    _finish(engine, run_id, final)


@dataclass
class _Tally:
    done: int = 0
    total: int = 0
    ok: int = 0
    skipped: int = 0
    failed: int = 0
    counts: dict[str, int] = field(default_factory=dict)

    def add(self, res: StageResult) -> None:
        self.done += 1
        setattr(self, res.status, getattr(self, res.status) + 1)
        for k, v in res.counts.items():
            self.counts[k] = self.counts.get(k, 0) + v


async def _run_stage(stage: Stage, ctx: StageContext) -> str:
    engine = ctx.engine
    log = get_logger(run_id=ctx.run_id, stage=stage.name)
    candidates = list(dict.fromkeys(stage.pending(ctx)))

    with Session(engine) as s:
        done_rows = s.exec(
            select(StageItem).where(
                StageItem.run_id == ctx.run_id,
                StageItem.stage == stage.name,
                StageItem.version == stage.version,
                col(StageItem.status).in_(["ok", "skipped"]),
            )
        ).all()
    tally = _Tally(total=len(candidates))
    done_keys = set()
    for row in done_rows:
        if row.item_key in candidates:
            done_keys.add(row.item_key)
            tally.add(StageResult(row.status, json.loads(row.counts_json or "{}")))  # type: ignore[arg-type]
    todo = [k for k in candidates if k not in done_keys]

    _write_stage(engine, ctx.run_id, stage.name, "running", tally, started=True)
    log.info("stage_start", total=tally.total, todo=len(todo))

    sem = asyncio.Semaphore(ctx.settings.limits.concurrency)
    cancelled = False
    budget = False
    last_flush = 0.0

    async def one(key: str) -> None:
        nonlocal cancelled, budget, last_flush
        async with sem:
            if cancelled or ctx.is_cancelled():
                cancelled = True
                return
            if budget:
                return
            current_item.set(key)  # task-local: tags this item's LLM calls for cost reports
            try:
                res = await _process_with_retries(stage, key, ctx)
            except BudgetExceeded as exc:
                budget = True
                log.warning("budget_reached", error=str(exc))
                res = StageResult("failed", error=f"budget reached: {exc}")
            _write_item(engine, ctx.run_id, stage, key, res)
            tally.add(res)
            if time.monotonic() - last_flush >= PROGRESS_EVERY_S:
                last_flush = time.monotonic()
                _write_stage(engine, ctx.run_id, stage.name, "running", tally)

    await asyncio.gather(*(one(k) for k in todo))

    if cancelled:
        status = "cancelled"
    elif budget:
        status = "stopped_budget"
    elif tally.total and tally.failed == tally.total:
        status = "failed"
    else:
        status = "done"
    _write_stage(engine, ctx.run_id, stage.name, status, tally, finished=True)
    log.info("stage_end", status=status, **tally.counts)
    return status


async def _process_with_retries(stage: Stage, key: str, ctx: StageContext) -> StageResult:
    for attempt in range(ITEM_RETRIES + 1):
        try:
            return await stage.process(key, ctx)
        except BudgetExceeded:
            raise
        except Exception as exc:
            get_logger(run_id=ctx.run_id, stage=stage.name, item_key=key).warning(
                "item_error", attempt=attempt, error=repr(exc)
            )
            if attempt >= ITEM_RETRIES:
                return StageResult("failed", error=f"{type(exc).__name__}: {exc}"[:500])
            await asyncio.sleep(2**attempt + random.uniform(0, 0.5))
    raise AssertionError("unreachable")


def _write_item(engine: Engine, run_id: int, stage: Stage, key: str, res: StageResult) -> None:
    with Session(engine) as s:
        row = s.exec(
            select(StageItem).where(
                StageItem.run_id == run_id, StageItem.stage == stage.name,
                StageItem.item_key == key,
            )
        ).first() or StageItem(run_id=run_id, stage=stage.name, item_key=key,
                               status=res.status, version=stage.version)
        row.status, row.version, row.error = res.status, stage.version, res.error
        row.counts_json, row.updated_at = json.dumps(res.counts), utcnow()
        s.add(row)
        s.commit()


def _write_stage(
    engine: Engine, run_id: int, name: str, status: str, t: _Tally,
    *, started: bool = False, finished: bool = False,
) -> None:
    with Session(engine) as s:
        row = s.exec(
            select(RunStage).where(RunStage.run_id == run_id, RunStage.stage == name)
        ).first() or RunStage(run_id=run_id, stage=name)
        row.status, row.done, row.total = status, t.done, t.total
        row.ok, row.skipped, row.failed = t.ok, t.skipped, t.failed
        row.counts_json, row.updated_at = json.dumps(t.counts), utcnow()
        if started:
            row.started_at, row.finished_at = utcnow(), None
        if finished:
            row.finished_at = utcnow()
        s.add(row)
        s.commit()


def _cancel_requested(engine: Engine, run_id: int) -> bool:
    with Session(engine) as s:
        run = s.get(Run, run_id)
        return bool(run and run.cancel_requested)


def _finish(engine: Engine, run_id: int, status: str, error: str | None = None) -> None:
    with Session(engine) as s:
        run = s.get(Run, run_id)
        if run is None:
            return
        run.status, run.finished_at, run.error = status, utcnow(), error
        s.add(run)
        s.commit()


def run_params(run: Run) -> dict[str, Any]:
    return dict(json.loads(run.params_json or "{}"))
