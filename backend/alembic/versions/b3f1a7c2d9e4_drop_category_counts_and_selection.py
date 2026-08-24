"""drop the per-category counters and the detection-category selection

The multi-category feature (SAC-40/41/42 — counting humans / animals / road-vehicles
alongside sacks, gated by per-camera checkboxes) is removed: the product counts SACKS
only, and the mill `vehicle` class stays purely to auto-start a loading session, not as a
counted category. This drops the five columns that fed it, with no trace left in the
schema:

    sessions.human_count      (added by a6b9dcc0e185)
    sessions.vehicle_count    (added by a6b9dcc0e185)
    sessions.animal_count     (added by a6b9dcc0e185)
    sessions.detect_categories  (added by b7cae1d1f296)
    cameras.detect_categories   (added by b7cae1d1f296)

`net_count` (the stored generated column over loaded/removed) and `session_camera_counts`
(the per-camera SACK tally, SAC-65/67) are untouched — neither is a category column.

Any historical `count_events` rows of type HUMAN / VEHICLE / ANIMAL are left in place:
every read path already filters to the sack event columns, so they are inert, and this
migration deliberately changes only the schema, not row history. `count_events.type` is a
free TEXT column, so there is no DB enum to alter.

`downgrade()` re-creates the columns EMPTY — the historical counts cannot be recovered,
which is the point of the removal; the down path exists only so the revision is
structurally reversible, matching the two migrations it undoes.

Revision ID: b3f1a7c2d9e4
Revises: a2c9e15b7d34
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "b3f1a7c2d9e4"
down_revision = "a2c9e15b7d34"
branch_labels = None
depends_on = None

#: sessions.<name> Integer NOT NULL DEFAULT 0 — from a6b9dcc0e185.
_INT_COUNTERS = ("human_count", "vehicle_count", "animal_count")


def upgrade() -> None:
    for name in _INT_COUNTERS:
        op.drop_column("sessions", name)
    for table in ("cameras", "sessions"):
        op.drop_column(table, "detect_categories")


def downgrade() -> None:
    # Re-add the columns EMPTY (see module docstring); mirrors a6b9dcc0e185 / b7cae1d1f296.
    for table in ("cameras", "sessions"):
        op.add_column(
            table,
            sa.Column("detect_categories", postgresql.JSONB(), nullable=True),
        )
    for name in _INT_COUNTERS:
        op.add_column(
            "sessions",
            sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text("0")),
        )
