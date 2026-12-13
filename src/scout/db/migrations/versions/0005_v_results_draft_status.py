"""v_results: draft_status by priority (exported > approved > drafted > skipped), not latest

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-07
"""
import importlib.util
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _load(filename: str) -> ModuleType:
    path = Path(__file__).with_name(filename)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


OLD_CTE = """latest_draft AS (
    SELECT person_id, status FROM (
        SELECT person_id, status,
               ROW_NUMBER() OVER (PARTITION BY person_id ORDER BY updated_at DESC, id DESC) AS rn
        FROM draft
    ) WHERE rn = 1
)"""

NEW_CTE = """latest_draft AS (
    SELECT person_id,
           CASE WHEN SUM(status = 'exported') > 0 THEN 'exported'
                WHEN SUM(status = 'approved') > 0 THEN 'approved'
                WHEN SUM(status = 'drafted') > 0 THEN 'drafted'
                ELSE 'skipped' END AS status
    FROM draft GROUP BY person_id
)"""


def _v_results() -> str:
    prev = _load("0004_v_results_confirmed.py").V_RESULTS
    assert OLD_CTE in prev
    return prev.replace(OLD_CTE, NEW_CTE)


def upgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_results")
    op.execute(_v_results())


def downgrade() -> None:
    op.execute("DROP VIEW IF EXISTS v_results")
    op.execute(_load("0004_v_results_confirmed.py").V_RESULTS)
