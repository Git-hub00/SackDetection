"""per-category session counters

SAC-41. The operator selects which of sack / human / vehicle / animal to count, and each
gets its own total. Three new columns rather than one "objects" total, because a person
is not a unit of cargo and a combined figure is a number nobody can act on.

NOT NULL DEFAULT 0, unlike SAC-45's nullable analysis_fps, and the difference is
deliberate: "not measured yet" is a real state for a frame rate, while a session that has
counted no people has counted zero people. A nullable counter would make every session
predating this migration display blank where it should display 0 — and blank invites the
reading "we lost the number" rather than "there were none".

`net_count` is untouched. It is a stored generated column over loaded/removed and stays a
statement about sacks; folding presence counts into it would change the meaning of a
figure already printed on completed loads.

Revision ID: a6b9dcc0e185
Revises: f5a8cbbe6d74
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "a6b9dcc0e185"
down_revision = "f5a8cbbe6d74"
branch_labels = None
depends_on = None

_COLUMNS = ("human_count", "vehicle_count", "animal_count")


def upgrade() -> None:
    for name in _COLUMNS:
        op.add_column(
            "sessions",
            sa.Column(name, sa.Integer(), nullable=False, server_default=sa.text("0")),
        )


def downgrade() -> None:
    for name in _COLUMNS:
        op.drop_column("sessions", name)
