"""SQLModel tables. Timestamps are UTC ISO-8601 strings. Schema changes go through Alembic."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Index, UniqueConstraint, text
from sqlmodel import Field, SQLModel


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Company(SQLModel, table=True):
    __tablename__ = "company"
    __table_args__ = (Index("ix_company_market_icp", "market", "icp_score"),)

    id: int | None = Field(default=None, primary_key=True)
    name: str
    domain: str | None = Field(default=None, unique=True)
    market: str | None = None  # SG, AE
    hq_city: str | None = None
    stage: str | None = None
    last_round_date: str | None = None
    size_band: str | None = None
    size_method: str | None = None
    size_confidence: str | None = None
    careers_url: str | None = None
    icp_score: int | None = None
    freezone: str | None = None  # DIFC, ADGM, None
    acra_uen: str | None = None
    created_at: str = Field(default_factory=utcnow)
    updated_at: str = Field(default_factory=utcnow)


class Signal(SQLModel, table=True):
    __tablename__ = "signal"
    __table_args__ = (UniqueConstraint("company_id", "type", "source_url"),)

    id: int | None = Field(default=None, primary_key=True)
    company_id: int = Field(foreign_key="company.id", index=True)
    type: str  # funding, hiring
    date: str | None = None
    summary: str | None = None
    round: str | None = None
    amount_usd: float | None = None
    source_url: str


class JobPosting(SQLModel, table=True):
    __tablename__ = "job_posting"
    __table_args__ = (UniqueConstraint("source", "external_id"),)

    id: int | None = Field(default=None, primary_key=True)
    company_id: int = Field(foreign_key="company.id", index=True)
    source: str  # greenhouse, lever, ashby, workable (job_board), mycareersfuture, workable_search
    external_id: str
    title: str
    location: str | None = None
    job_url: str
    posted_at: str | None = None
    is_pm: bool = False
    last_seen_at: str = Field(default_factory=utcnow)
    link_status: str | None = None  # ok, dead, unchecked, blocked
    closed_at: str | None = None


class JobBoard(SQLModel, table=True):
    """A company's public job board (Greenhouse, Lever, Ashby or Workable account).

    Discover reads every board here. Boards come from earlier runs (`found_via =
    "earlier runs"`) or from a board link on the company's website (`"website"`).
    """

    __tablename__ = "job_board"
    __table_args__ = (UniqueConstraint("ats", "slug"),)

    id: int | None = Field(default=None, primary_key=True)
    ats: str  # greenhouse, lever, ashby, workable
    slug: str
    company_id: int | None = Field(default=None, foreign_key="company.id", index=True)
    name: str | None = None  # company name to use until the board is linked to a company
    found_via: str = "website"  # earlier runs, website
    found_url: str | None = None  # the link the board was detected from
    status: str = "unchecked"  # unchecked, ok, not_found (404: skipped from then on)
    added_at: str = Field(default_factory=utcnow)
    last_checked_at: str | None = None


class Person(SQLModel, table=True):
    __tablename__ = "person"
    __table_args__ = (
        Index("uq_person_company_name", "company_id", text("lower(full_name)"), unique=True),
    )

    id: int | None = Field(default=None, primary_key=True)
    company_id: int = Field(foreign_key="company.id", index=True)
    full_name: str
    first_name: str
    title: str | None = None
    evidence_quote: str
    source_url: str
    confirmed: bool = False
    confidence: float | None = None
    # founder: a page calls them founder or co-founder. ceo: no founder was named, and a page
    # names them CEO / managing director (shown as "founder not confirmed").
    role: str = "founder"


class EmailAddress(SQLModel, table=True):
    __tablename__ = "email_address"

    id: int | None = Field(default=None, primary_key=True)
    person_id: int = Field(foreign_key="person.id", unique=True)
    address: str = Field(unique=True)
    rule: str = "first_name@domain"
    mx_ok: bool | None = None
    collision_flag: bool = False
    generated_at: str = Field(default_factory=utcnow)


class OfferVersion(SQLModel, table=True):
    __tablename__ = "offer_version"

    id: int | None = Field(default=None, primary_key=True)
    sha256: str = Field(unique=True)
    path: str
    saved_at: str = Field(default_factory=utcnow)


class Draft(SQLModel, table=True):
    __tablename__ = "draft"
    __table_args__ = (UniqueConstraint("person_id", "offer_version_id", "variant"),)

    id: int | None = Field(default=None, primary_key=True)
    person_id: int = Field(foreign_key="person.id", index=True)
    offer_version_id: int = Field(foreign_key="offer_version.id")
    variant: str  # funding, hiring
    subject: str
    body: str
    facts_json: str = "[]"
    check_passed: bool = False
    status: str = "drafted"  # drafted, approved, skipped, exported
    edited_body: str | None = None
    prompt_version: str | None = None
    updated_at: str = Field(default_factory=utcnow)


class DoNotContact(SQLModel, table=True):
    __tablename__ = "do_not_contact"

    id: int | None = Field(default=None, primary_key=True)
    address: str | None = Field(default=None, unique=True)
    domain: str | None = Field(default=None, unique=True)
    reason: str | None = None
    added_at: str = Field(default_factory=utcnow)


class Run(SQLModel, table=True):
    __tablename__ = "run"

    id: int | None = Field(default=None, primary_key=True)
    params_json: str = "{}"
    status: str = "running"  # running, done, failed, cancelled, interrupted, stopped_budget
    cancel_requested: bool = False
    cost_usd: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0
    started_at: str = Field(default_factory=utcnow)
    finished_at: str | None = None
    error: str | None = None


class RunStage(SQLModel, table=True):
    __tablename__ = "run_stage"
    __table_args__ = (
        UniqueConstraint("run_id", "stage"),
        Index("ix_run_stage_run_stage", "run_id", "stage"),
    )

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="run.id")
    stage: str
    status: str = "pending"  # pending, running, done, failed, cancelled, skipped
    done: int = 0
    total: int = 0
    ok: int = 0
    skipped: int = 0
    failed: int = 0
    counts_json: str = "{}"
    cost_usd: float = 0.0
    started_at: str | None = None
    finished_at: str | None = None
    updated_at: str = Field(default_factory=utcnow)


class StageItem(SQLModel, table=True):
    __tablename__ = "stage_item"
    __table_args__ = (
        UniqueConstraint("run_id", "stage", "item_key"),
        Index("ix_stage_item_run_stage", "run_id", "stage"),
    )

    id: int | None = Field(default=None, primary_key=True)
    run_id: int = Field(foreign_key="run.id")
    stage: str
    item_key: str
    status: str  # ok, skipped, failed
    version: str
    error: str | None = None
    counts_json: str = "{}"
    updated_at: str = Field(default_factory=utcnow)


class PageCache(SQLModel, table=True):
    __tablename__ = "page_cache"

    id: int | None = Field(default=None, primary_key=True)
    url: str = Field(unique=True)
    fetched_at: str = Field(default_factory=utcnow)
    status: int | None = None
    etag: str | None = None
    text_path: str | None = None


class LLMCall(SQLModel, table=True):
    __tablename__ = "llm_call"

    id: int | None = Field(default=None, primary_key=True)
    run_id: int | None = Field(default=None, foreign_key="run.id", index=True)
    stage: str | None = None
    item_key: str | None = None  # the stage item the call was for (cost per company)
    model: str
    prompt_version: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    latency_ms: int = 0
    created_at: str = Field(default_factory=utcnow)
