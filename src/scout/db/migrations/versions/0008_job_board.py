"""job_board: the per-company job boards discover reads (replaces seeds/companies.csv)

Backfills the boards earlier runs read (discover items `<ats>:<slug>`), linked to their
company where a job post or careers page URL names the slug. Boards with no company yet
get a name from the slug.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-09
"""
import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SUPPORTED = ("greenhouse", "lever", "ashby", "workable")


def _name(slug: str) -> str:
    """'the-luxury-closet' -> 'The Luxury Closet', 'shopback-2' -> 'Shopback'."""
    words = [w for w in re.split(r"[-_.]+", slug) if w and not w.isdigit()]
    return " ".join(w[:1].upper() + w[1:] for w in words) or slug


def upgrade() -> None:
    op.create_table(
        "job_board",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ats", sa.String(), nullable=False),
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("company.id"), nullable=True),
        sa.Column("name", sa.String(), nullable=True),
        sa.Column("found_via", sa.String(), nullable=False),
        sa.Column("found_url", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("added_at", sa.String(), nullable=False),
        sa.Column("last_checked_at", sa.String(), nullable=True),
        sa.UniqueConstraint("ats", "slug"),
    )
    op.create_index("ix_job_board_company_id", "job_board", ["company_id"])

    conn = op.get_bind()
    keys = conn.execute(sa.text(
        "SELECT DISTINCT item_key FROM stage_item WHERE stage = 'discover'")).scalars().all()
    boards = sorted({tuple(k.split(":", 1)) for k in keys
                     if ":" in k and k.split(":", 1)[0] in SUPPORTED})
    for ats, slug in boards:
        like = f"%{slug.lower()}%"
        company_id = conn.execute(sa.text(
            "SELECT company_id FROM job_posting WHERE source = :ats AND lower(job_url) LIKE :l "
            "UNION SELECT id FROM company WHERE lower(careers_url) LIKE :l LIMIT 1"),
            {"ats": ats, "l": like}).scalar()
        conn.execute(sa.text(
            "INSERT INTO job_board (ats, slug, company_id, name, found_via, status, added_at) "
            "VALUES (:ats, :slug, :cid, :name, 'earlier runs', 'unchecked', "
            "strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now'))"),
            {"ats": ats, "slug": slug, "cid": company_id,
             "name": None if company_id else _name(slug)})


def downgrade() -> None:
    op.drop_index("ix_job_board_company_id", table_name="job_board")
    op.drop_table("job_board")
