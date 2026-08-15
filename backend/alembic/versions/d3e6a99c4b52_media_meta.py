"""media_assets.meta — why this file is the one that was kept

Revision ID: d3e6a99c4b52
Revises: c2d5f88b3a41
Create Date: 2026-08-14 19:35:00.000000

FS-901 picks one frame out of a whole session and calls it "the vehicle on arrival".
The picture then becomes evidence in an argument about a count, and the first fair
question is "why that frame and not a better one?".

Without somewhere to record the answer, the selection rule lives only in the code
that ran at the time — so a still captured under one scoring rule is indistinguishable
from one captured under another after the rule changes. This column stores the score
and its components (confidence, area fraction, sharpness, and whether the frame was
scored at all or kept as the end-of-session fallback), which makes the choice
auditable from the row rather than from a git history.

Nullable with no default: every asset kind other than the FS-901 stills has nothing
to say here, and an empty object would imply it did.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "d3e6a99c4b52"
down_revision = "c2d5f88b3a41"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "media_assets",
        sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("media_assets", "meta")
