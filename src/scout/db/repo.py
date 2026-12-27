"""Upserts and queries shared by stages, the pipeline runner and the UI."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlmodel import Session, col, select

from scout.db.models import (
    Company,
    DoNotContact,
    Draft,
    JobBoard,
    JobPosting,
    Person,
    Run,
    RunStage,
    Signal,
    utcnow,
)
from scout.entities import normalize_company_name, same_company

RESULTS_LIMIT = 2000


# --- Companies ------------------------------------------------------------


def find_company(session: Session, name: str, domain: str | None = None) -> Company | None:
    """Domain is the merge key; fall back to fuzzy name only among companies without one."""
    if domain:
        found = session.exec(select(Company).where(Company.domain == domain)).first()
        if found:
            return found
    norm = normalize_company_name(name)
    candidates = session.exec(select(Company)).all()
    for c in candidates:
        if normalize_company_name(c.name) == norm:
            return c
    for c in candidates:
        if (domain is None or c.domain is None) and same_company(c.name, name):
            return c
    return None


def get_or_create_company(session: Session, name: str, **fields: Any) -> Company:
    company = find_company(session, name, fields.get("domain"))
    if company is None:
        company = Company(name=name, **fields)
        session.add(company)
        session.flush()
    return company


def merge_companies(session: Session, keep: Company, drop: Company) -> Company:
    """Move everything from `drop` onto `keep` (same domain = same company), then delete it."""
    assert keep.id is not None and drop.id is not None
    for job in session.exec(select(JobPosting).where(JobPosting.company_id == drop.id)).all():
        job.company_id = keep.id
        session.add(job)
    keep_sigs = {
        (s.type, s.source_url)
        for s in session.exec(select(Signal).where(Signal.company_id == keep.id)).all()
    }
    for sig in session.exec(select(Signal).where(Signal.company_id == drop.id)).all():
        if (sig.type, sig.source_url) in keep_sigs:
            session.delete(sig)
        else:
            sig.company_id = keep.id
            session.add(sig)
    for person in session.exec(select(Person).where(Person.company_id == drop.id)).all():
        person.company_id = keep.id
        session.add(person)
    for board in session.exec(select(JobBoard).where(JobBoard.company_id == drop.id)).all():
        board.company_id = keep.id
        session.add(board)
    for attr in ("market", "hq_city", "stage", "last_round_date", "careers_url", "acra_uen",
                 "freezone"):
        if getattr(keep, attr) is None and getattr(drop, attr) is not None:
            setattr(keep, attr, getattr(drop, attr))
    session.flush()
    session.delete(drop)
    session.add(keep)
    session.flush()
    return keep


def add_board(session: Session, ats: str, slug: str, company_id: int | None,
              found_url: str | None = None) -> bool:
    """Record a company's job board (no-op if known). True when it is new."""
    known = session.exec(select(JobBoard).where(JobBoard.ats == ats,
                                                JobBoard.slug == slug)).first()
    if known is not None:
        if known.company_id is None and company_id is not None:
            known.company_id = company_id
            session.add(known)
        return False
    session.add(JobBoard(ats=ats, slug=slug, company_id=company_id, found_via="website",
                         found_url=found_url))
    return True


def latest_signal_date(session: Session, company: Company) -> str | None:
    """Newest of the last funding round and the most recent open PM posting."""
    assert company.id is not None
    dates = [company.last_round_date] if company.last_round_date else []
    for job in open_jobs(session, company.id):
        if job.is_pm and job.posted_at:
            dates.append(job.posted_at[:10])
    funding = session.exec(
        select(Signal).where(Signal.company_id == company.id, Signal.type == "funding")
    ).all()
    dates += [s.date[:10] for s in funding if s.date]
    return max(dates) if dates else None


# --- Job postings ---------------------------------------------------------


def open_jobs(session: Session, company_id: int, source: str | None = None) -> list[JobPosting]:
    q = select(JobPosting).where(
        JobPosting.company_id == company_id, col(JobPosting.closed_at).is_(None)
    )
    if source:
        q = q.where(JobPosting.source == source)
    return list(session.exec(q).all())


def upsert_hiring_signal(session: Session, company: Company) -> None:
    """One hiring signal per company summarising its open PM roles; removed when none remain."""
    assert company.id is not None
    pm = [j for j in open_jobs(session, company.id) if j.is_pm]
    existing = session.exec(
        select(Signal).where(Signal.company_id == company.id, Signal.type == "hiring")
    ).all()
    if not pm:
        for s in existing:
            session.delete(s)
        return
    # The careers page when known, else the newest PM job post (search-found companies).
    source_url = company.careers_url or max(pm, key=lambda j: j.posted_at or "").job_url
    summary = f"{len(pm)} open PM role{'s' if len(pm) != 1 else ''}: " + "; ".join(
        sorted({j.title for j in pm})
    )
    sig = next((s for s in existing if s.source_url == source_url), None)
    for s in existing:
        if s is not sig:
            session.delete(s)
    if sig is None:
        sig = Signal(company_id=company.id, type="hiring", source_url=source_url)
    sig.summary = summary
    sig.date = utcnow()[:10]
    session.add(sig)


# --- Runs -----------------------------------------------------------------


@dataclass
class StageProgress:
    stage: str
    status: str
    done: int
    total: int
    ok: int
    skipped: int
    failed: int
    counts: dict[str, Any]
    cost_usd: float
    errors: list[tuple[str, str]]


def latest_run(engine: Engine) -> Run | None:
    with Session(engine) as s:
        return s.exec(select(Run).order_by(col(Run.id).desc())).first()


def get_run(engine: Engine, run_id: int) -> Run | None:
    with Session(engine) as s:
        return s.get(Run, run_id)


def run_progress(engine: Engine, run_id: int) -> dict[str, StageProgress]:
    with Session(engine) as s:
        rows = s.exec(select(RunStage).where(RunStage.run_id == run_id)).all()
        errors = s.connection().execute(
            text(
                "SELECT stage, item_key, error FROM stage_item "
                "WHERE run_id = :r AND status = 'failed' ORDER BY id"
            ),
            {"r": run_id},
        ).all()
    by_stage: dict[str, list[tuple[str, str]]] = {}
    for stage, key, err in errors:
        by_stage.setdefault(stage, []).append((key, err or ""))
    return {
        r.stage: StageProgress(
            stage=r.stage, status=r.status, done=r.done, total=r.total, ok=r.ok,
            skipped=r.skipped, failed=r.failed, counts=json.loads(r.counts_json or "{}"),
            cost_usd=r.cost_usd, errors=by_stage.get(r.stage, []),
        )
        for r in rows
    }


# --- Results view ---------------------------------------------------------


@dataclass
class ResultFilters:
    market: str | None = None  # "SG" | "AE" | None for all
    signal: str | None = None  # "funding" | "hiring" | None for all
    search: str = ""
    # Only companies with a funding round: set when job search is off (signals.hiring:
    # false), so companies found only through job listings stay hidden, not deleted.
    funding_only: bool = False


def results(engine: Engine, filters: ResultFilters | None = None) -> pd.DataFrame:
    f = filters or ResultFilters()
    where, params = [], {}
    if f.market:
        where.append("market = :market")
        params["market"] = f.market
    if f.signal == "funding" or f.funding_only:
        where.append("has_funding = 1")
    elif f.signal == "hiring":
        where.append("has_hiring = 1")
    if f.search.strip():
        where.append(
            "(LOWER(company) LIKE :q OR LOWER(COALESCE(domain,'')) LIKE :q "
            "OR LOWER(COALESCE(founder,'')) LIKE :q OR LOWER(COALESCE(pm_titles,'')) LIKE :q "
            "OR LOWER(COALESCE(founder_email,'')) LIKE :q)"
        )
        params["q"] = f"%{f.search.strip().lower()}%"
    sql = "SELECT * FROM v_results"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY icp_score DESC NULLS LAST, pm_role_count DESC NULLS LAST, company"
    sql += f" LIMIT {RESULTS_LIMIT}"
    with engine.connect() as conn:
        return pd.read_sql_query(text(sql), conn, params=params)


def results_summary(engine: Engine, funding_only: bool = False) -> tuple[int, int]:
    """(founders, companies) currently in v_results (only funded ones if funding_only)."""
    where = " WHERE has_funding = 1" if funding_only else ""
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT COUNT(person_id), COUNT(DISTINCT company_id) FROM v_results" + where)
        ).one()
    return int(row[0]), int(row[1])


# --- Drafts, review and do-not-contact ------------------------------------

DRAFT_STATUSES = ("drafted", "approved", "skipped", "exported")


def is_dnc(session: Session, address: str | None, domain: str | None) -> bool:
    if address and session.exec(
        select(DoNotContact).where(DoNotContact.address == address.lower())
    ).first():
        return True
    return bool(domain and session.exec(
        select(DoNotContact).where(DoNotContact.domain == domain.lower())
    ).first())


def add_dnc(engine: Engine, *, address: str | None = None, domain: str | None = None,
            reason: str = "") -> None:
    if not address and not domain:
        raise ValueError("address or domain required")
    with Session(engine) as s:
        if is_dnc(s, address, domain if not address else None):
            return
        s.add(DoNotContact(address=address.lower() if address else None,
                           domain=domain.lower() if domain and not address else None,
                           reason=reason or None))
        s.commit()


def person_drafts(engine: Engine, person_id: int) -> dict[str, Draft]:
    """The newest draft per variant for a person."""
    with Session(engine) as s:
        rows = s.exec(
            select(Draft).where(Draft.person_id == person_id)
            .order_by(col(Draft.updated_at).desc(), col(Draft.id).desc())
        ).all()
    out: dict[str, Draft] = {}
    for d in rows:
        out.setdefault(d.variant, d)
    return out


def set_draft_status(engine: Engine, draft_id: int, status: str) -> None:
    """approve: this draft approved (the founder's other open drafts are left as drafted);
    skipped: every non-exported draft of the founder is skipped."""
    if status not in DRAFT_STATUSES:
        raise ValueError(status)
    with Session(engine) as s:
        d = s.get(Draft, draft_id)
        if d is None:
            raise ValueError(f"no draft {draft_id}")
        targets = [d]
        if status == "skipped":
            targets = list(s.exec(select(Draft).where(Draft.person_id == d.person_id,
                                                      Draft.status != "exported")).all())
        if status == "approved":  # one approved email per founder
            for other in s.exec(select(Draft).where(Draft.person_id == d.person_id,
                                                    Draft.status == "approved")).all():
                if other.id != d.id:
                    other.status = "drafted"
                    s.add(other)
        for t in targets:
            t.status, t.updated_at = status, utcnow()
            s.add(t)
        s.commit()


def save_edit(engine: Engine, draft_id: int, body: str) -> None:
    with Session(engine) as s:
        d = s.get(Draft, draft_id)
        if d is None:
            raise ValueError(f"no draft {draft_id}")
        d.edited_body = body if body.strip() != d.body.strip() else None
        d.updated_at = utcnow()
        s.add(d)
        s.commit()


def person_review_status(engine: Engine) -> dict[int, str]:
    """person_id -> drafted / approved / exported / skipped (priority order as in v_results)."""
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT person_id, CASE WHEN SUM(status='exported') > 0 THEN 'exported' "
            "WHEN SUM(status='approved') > 0 THEN 'approved' "
            "WHEN SUM(status='drafted') > 0 THEN 'drafted' ELSE 'skipped' END "
            "FROM draft GROUP BY person_id")).all()
    return {int(r[0]): str(r[1]) for r in rows}


def open_person_ids(engine: Engine, funding_only: bool = False) -> list[int]:
    """Founders shown in Results whose drafts are waiting for review (not approved,
    exported, skipped or do-not-contact; founders at 500+ companies are not shown)."""
    extra = " AND has_funding = 1" if funding_only else ""
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT DISTINCT person_id FROM v_results "
            "WHERE person_id IS NOT NULL AND draft_status = 'drafted'" + extra)).all()
    return sorted(int(r[0]) for r in rows)


# --- Run page: stage overview and cost --------------------------------------


def stage_overview(engine: Engine) -> dict[str, tuple[int, StageProgress]]:
    """stage -> (run_id, progress). The latest run's stages; when it is finished, stages it
    did not run (e.g. a Redraft run) show their most recent result from an earlier run."""
    run = latest_run(engine)
    if run is None or run.id is None:
        return {}
    out = {name: (run.id, p) for name, p in run_progress(engine, run.id).items()}
    if run.status == "running":
        return out
    with Session(engine) as s:
        rows = s.exec(select(RunStage).where(RunStage.run_id < run.id)
                      .order_by(col(RunStage.run_id).desc())).all()
    older: dict[str, int] = {}
    for r in rows:
        if r.stage not in out and r.stage not in older:
            older[r.stage] = r.run_id
    for run_id in set(older.values()):
        for name, p in run_progress(engine, run_id).items():
            if older.get(name) == run_id:
                out[name] = (run_id, p)
    return out


def cost_by_company(engine: Engine, run_id: int) -> pd.DataFrame:
    """OpenAI cost of one run per company (news feeds and untagged calls get their own rows)."""
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT stage, item_key, COUNT(*), SUM(input_tokens + output_tokens), SUM(cost_usd) "
            "FROM llm_call WHERE run_id = :r GROUP BY stage, item_key"), {"r": run_id}).all()
    agg: dict[str, list[float]] = {}
    with Session(engine) as s:
        for stage, key, calls, tokens, cost in rows:
            label = _cost_label(s, stage, key)
            a = agg.setdefault(label, [0, 0, 0.0])
            a[0] += calls
            a[1] += tokens or 0
            a[2] += cost or 0.0
    df = pd.DataFrame([{"Company": k, "Calls": int(v[0]), "Tokens": int(v[1]),
                        "Cost USD": round(v[2], 4)} for k, v in agg.items()],
                      columns=["Company", "Calls", "Tokens", "Cost USD"])
    return df.sort_values("Cost USD", ascending=False, ignore_index=True)


def _cost_label(s: Session, stage: str | None, key: str | None) -> str:
    if not key:
        return "(not tagged: calls before per-company tracking)"
    if key.startswith("search:"):
        return "Job search (" + key.split(":", 1)[1] + ")"
    if key.startswith(("news:", "gnews:")):
        return "Funding news (" + key.split(":", 1)[1].split("//")[-1].split("/")[0] + ")"
    if stage in ("enrich", "founders") and key.isdigit():
        c = s.get(Company, int(key))
        return c.name if c else key
    if stage == "discover" and ":" in key:  # a company's job board, `<ats>:<slug>`
        ats, _, slug = key.partition(":")
        b = s.exec(select(JobBoard).where(JobBoard.ats == ats, JobBoard.slug == slug)).first()
        c = s.get(Company, b.company_id) if b and b.company_id else None
        return c.name if c else (b.name if b and b.name else key)
    if stage == "draft" and ":" in key:
        p = s.get(Person, int(key.split(":")[0]))
        c = s.get(Company, p.company_id) if p else None
        return c.name if c else key
    return key
