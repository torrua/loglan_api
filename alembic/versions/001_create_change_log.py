"""Create change_log audit table.

Revision ID: 001_create_change_log
Revises:
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "001_create_change_log"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    id_type = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    op.create_table(
        "change_log",
        sa.Column("id", id_type, primary_key=True, autoincrement=True),
        sa.Column("op_id", sa.Text(), nullable=True),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", sa.Integer(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("created_at", sa.Text(), nullable=False),
        sa.Column("before_json", sa.Text(), nullable=True),
        sa.Column("after_json", sa.Text(), nullable=True),
        sa.Column("reverted_by", id_type, nullable=True),
    )
    op.create_index("idx_change_log_entity", "change_log", ["entity_type", "entity_id"])
    op.create_index(
        "idx_change_log_created", "change_log", [sa.text("created_at DESC")]
    )


def downgrade() -> None:
    op.drop_index("idx_change_log_created", table_name="change_log")
    op.drop_index("idx_change_log_entity", table_name="change_log")
    op.drop_table("change_log")
