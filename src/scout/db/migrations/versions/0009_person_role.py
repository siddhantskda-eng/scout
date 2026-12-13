"""person.role (founder | ceo) and v_results.founder_role

The founder search also accepts the named CEO or managing director when no founder is
named on the company's pages. Existing people are founders.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-11
"""
import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONFIRMED = "    p.confirmed AS founder_confirmed,\n"


def _load(filename: str) -> ModuleType:
    path = Path(__file__).with_name(filename)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _previous() -> str:
    """The view as of 0007 (0005's view with 500+ companies' people hidden)."""
    m7 = _load("0007_v_results_hide_large.py")
    sql: str = m7._previous().replace(m7.OLD_JOIN, m7.NEW_JOIN)
    return sql


def upgrade() -> None:
    prev = _previous()
    assert CONFIRMED in prev
    op.execute("DROP VIEW IF EXISTS v_results")  # before touching a table the view reads
    op.add_column("person", sa.Column("role", sa.String(), nullable=False,
                                      server_default="founder"))
    op.execute(prev.replace(CONFIRMED, CONFIRMED + "    p.role AS founder_role,\n"))


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_results")
    op.drop_column("person", "role")   # SQLite 3.35+
    op.execute(_previous())
