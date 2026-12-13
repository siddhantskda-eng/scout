"""llm_call.item_key: which stage item (company, founder, feed) a call was made for

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-07
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("llm_call", sa.Column("item_key", sa.String(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("llm_call") as batch:
        batch.drop_column("item_key")
