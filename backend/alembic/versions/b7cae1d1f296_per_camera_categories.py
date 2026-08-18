"""per-camera and per-session detection categories

SAC-42. The selection was system-wide; the operator asked for it per camera, and to be
asked again when a load starts. Two columns, and the pair is the point: a camera's
selection is its standing default, and a session's is what was actually chosen for that
load.

Storing only the camera's would lose the record. A completed load's counts have to be
readable a month later, and "why does this load show no people?" is answerable only if
what was being counted AT THE TIME is on the row — a camera's current setting is not
evidence about a load that finished before it was changed.

NULLABLE, and NULL is meaningful: it is "not chosen", which resolves to the layer below
(session → camera → all four). A default of every category written into the column would
make "the operator wants everything" indistinguishable from "nobody has said", and the
first cannot be changed by changing the default while the second must be.

JSONB rather than a text array or four booleans: it is the shape `system_state` already
stores this in, so `parse_selection` reads both without a second format to keep in step.

Revision ID: b7cae1d1f296
Revises: a6b9dcc0e185
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "b7cae1d1f296"
down_revision = "a6b9dcc0e185"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("cameras", "sessions"):
        op.add_column(
            table,
            sa.Column("detect_categories", postgresql.JSONB(), nullable=True),
        )


def downgrade() -> None:
    for table in ("cameras", "sessions"):
        op.drop_column(table, "detect_categories")
