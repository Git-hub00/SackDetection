"""uploads.updated_at, so an abandoned upload is detectable

Revision ID: c2d5f88b3a41
Revises: b1c4e77a2f18
Create Date: 2026-08-14 19:05:00.000000

An upload row records `created_at` and nothing else about time, so there was no way
to tell a file that is being analysed slowly from one whose worker died fifteen
minutes ago. Both read PROCESSING.

That matters because `uploads.max_concurrent` counts PROCESSING rows: three worker
deaths wedge the queue permanently, every subsequent upload is refused with 429, and
nothing on any screen explains why. `updated_at` with a database-side `onupdate` is
what makes the abandoned ones findable — and it is what an operator wants anyway
when asking "has this actually moved?".

Existing rows are backfilled from `created_at` rather than left NULL, so the
reclaim query does not have to special-case them (a NULL would compare false and the
oldest stuck rows — exactly the ones that need reclaiming — would be skipped).
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "c2d5f88b3a41"
down_revision = "b1c4e77a2f18"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "uploads",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.execute("UPDATE uploads SET updated_at = created_at WHERE updated_at IS NULL")


def downgrade() -> None:
    op.drop_column("uploads", "updated_at")
