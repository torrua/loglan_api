"""Add nullable actor_user_id column (no cross-DB FK) to change_log.

Revision ID: 003_add_change_log_actor_user_id
Revises: 002_upgrade_change_log_for_sync
Create Date: 2026-12-25
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "003_add_change_log_actor_user_id"
down_revision: str | None = "002_upgrade_change_log_for_sync"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    id_type = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    op.add_column(
        "change_log",
        sa.Column("actor_user_id", id_type, nullable=True),
    )


def downgrade() -> None:
    op.drop_column("change_log", "actor_user_id")
