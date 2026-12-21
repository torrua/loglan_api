"""Upgrade change_log for two-way sync: JSONB snapshots, NOT NULL unique op_id, client_created_at.

Revision ID: 002_upgrade_change_log_for_sync
Revises: 001_create_change_log
Create Date: 2026-12-21
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "002_upgrade_change_log_for_sync"
down_revision: str | None = "001_create_change_log"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    json_type: sa.types.TypeEngine[object] = (
        postgresql.JSONB() if dialect == "postgresql" else sa.JSON()
    )

    op.add_column(
        "change_log", sa.Column("client_created_at", sa.Text(), nullable=True)
    )

    if dialect == "postgresql":
        op.execute(
            "UPDATE change_log SET op_id = md5(random()::text || clock_timestamp()::text || id::text) "
            "WHERE op_id IS NULL"
        )
        op.alter_column("change_log", "op_id", existing_type=sa.Text(), nullable=False)
        op.create_unique_constraint("uq_change_log_op_id", "change_log", ["op_id"])

        op.add_column("change_log", sa.Column("before", json_type, nullable=True))
        op.add_column("change_log", sa.Column("after", json_type, nullable=True))
        op.execute(
            "UPDATE change_log SET before = before_json::jsonb WHERE before_json IS NOT NULL"
        )
        op.execute(
            "UPDATE change_log SET after = after_json::jsonb WHERE after_json IS NOT NULL"
        )
        op.drop_column("change_log", "before_json")
        op.drop_column("change_log", "after_json")
    else:
        with op.batch_alter_table("change_log") as batch_op:
            batch_op.add_column(sa.Column("before", json_type, nullable=True))
            batch_op.add_column(sa.Column("after", json_type, nullable=True))
            batch_op.drop_column("before_json")
            batch_op.drop_column("after_json")
            batch_op.create_unique_constraint("uq_change_log_op_id", ["op_id"])


def downgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name

    if dialect == "postgresql":
        op.add_column("change_log", sa.Column("before_json", sa.Text(), nullable=True))
        op.add_column("change_log", sa.Column("after_json", sa.Text(), nullable=True))
        op.execute(
            "UPDATE change_log SET before_json = before::text WHERE before IS NOT NULL"
        )
        op.execute(
            "UPDATE change_log SET after_json = after::text WHERE after IS NOT NULL"
        )
        op.drop_column("change_log", "before")
        op.drop_column("change_log", "after")
        op.drop_constraint("uq_change_log_op_id", "change_log", type_="unique")
        op.alter_column("change_log", "op_id", existing_type=sa.Text(), nullable=True)
    else:
        with op.batch_alter_table("change_log") as batch_op:
            batch_op.drop_constraint("uq_change_log_op_id", type_="unique")
            batch_op.add_column(sa.Column("before_json", sa.Text(), nullable=True))
            batch_op.add_column(sa.Column("after_json", sa.Text(), nullable=True))
            batch_op.drop_column("before")
            batch_op.drop_column("after")

    op.drop_column("change_log", "client_created_at")
