"""camera analysis_fps

SAC-45. The rate a camera is ANALYSED at, which is not the rate it sends. On the
CPU-only deployment VM a 15 fps phone was analysed at about 2 fps, and nothing in the
product said so: the camera read OK, frames arrived, and counts accumulated from three
looks per 1.5 s dwell window.

Nullable on purpose. "Not measured yet" and "measured and slow" must not read alike, and
a 0.0 default would make every camera look broken until its worker's first report.

Revision ID: f5a8cbbe6d74
Revises: e4f7baad5c63
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "f5a8cbbe6d74"
down_revision = "e4f7baad5c63"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cameras", sa.Column("analysis_fps", sa.REAL(), nullable=True))


def downgrade() -> None:
    op.drop_column("cameras", "analysis_fps")
