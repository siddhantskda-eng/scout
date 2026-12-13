"""v_results: hide founders and emails at 500+ companies (the founder search skips them)

The rows stay in person and email_address; the view shows the company without them.
Mirrors the default founders.skip_size_bands (["500+"]).

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-09
"""
import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD_JOIN = "LEFT JOIN person p ON p.company_id = c.id\n"
NEW_JOIN = ("LEFT JOIN person p ON p.company_id = c.id"
            " AND COALESCE(c.size_band, '') <> '500+'\n")


def _load(filename: str) -> ModuleType:
    path = Path(__file__).with_name(filename)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _previous() -> str:
    sql: str = _load("0005_v_results_draft_status.py")._v_results()
    return sql


def upgrade() -> None:
    prev = _previous()
    assert OLD_JOIN in prev
    op.execute("DROP VIEW IF EXISTS v_results")
    op.execute(prev.replace(OLD_JOIN, NEW_JOIN))


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_results")
    op.execute(_previous())
