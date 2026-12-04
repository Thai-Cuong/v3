"""Drop unused group_name column from shopee_accounts.

Revision ID: 004_drop_account_group_name
Revises: 003_free_plan_duration
Create Date: 2026-12-03 16:40:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "004_drop_account_group_name"
down_revision: str | Sequence[str] | None = "003_free_plan_duration"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE shopee_accounts
        DROP COLUMN IF EXISTS group_name;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE shopee_accounts
        ADD COLUMN IF NOT EXISTS group_name TEXT NOT NULL DEFAULT '';
        """
    )
