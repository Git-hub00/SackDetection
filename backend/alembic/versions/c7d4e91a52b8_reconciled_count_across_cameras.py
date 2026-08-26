"""the reconciled count — one truck, several cameras, each sack counted once

SAC-117. `session_camera_counts` (SAC-65/67) holds one TALLY per camera and the load's
figure was resolved by taking the HIGHEST of them. That rule assumes a camera can only
miss a sack, never count one twice; the detector on this site was measured at ~0.83
precision, so the assumption does not hold and the highest-total rule crowns whichever
camera double-counted.

This adds the reconciled figure — computed by grouping the two cameras' `count_events`
into one cluster per distinct physical sack (`services/reconcile.py`) — as two nullable
columns on `sessions`:

    sessions.reconciled_count   Integer  NULL — distinct sacks, LOAD minus REMOVE
    sessions.reconciliation     JSONB    NULL — the breakdown behind that number

**Both nullable, and NULL is load-bearing.** NULL means "this load was not reconciled",
which is the truth for every load taken before this revision, every load watched by ONE
camera (there is no cross-check to perform), and every upload. `counts.resolve_load_count`
and `counts.final_count_sql` both read the column as a ranked source and fall through to
the existing highest-tally rule on NULL, so no historical figure changes. A column
defaulted to 0 instead would have re-stated every single-camera load in the database as a
load that reconciled to nothing.

Stored rather than computed on read because `final_count_sql` — the FS-706 history filter
— must evaluate a load's final count inside a WHERE clause across every load in the
database. Pairwise event matching is not expressible there, so the alternative was a
history page whose numbers disagreed with the load pages it links to.

`sessions.net_count` is untouched and keeps its FS-1101 meaning (LOAD minus REMOVE events
on this session, the invariant recovery rebuilds from). With two cameras committing that
total is the sum of both cameras' events and is not the number of sacks on the truck —
which is why this column exists rather than overwriting that one.

`downgrade()` drops both columns. The reconciliation is derived from `count_events`, which
this revision does not touch, so a re-upgrade can recompute every figure it removes —
nothing is destroyed by going back.

Revision ID: c7d4e91a52b8
Revises: b3f1a7c2d9e4
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "c7d4e91a52b8"
down_revision = "b3f1a7c2d9e4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("reconciled_count", sa.Integer(), nullable=True))
    op.add_column("sessions", sa.Column("reconciliation", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("sessions", "reconciliation")
    op.drop_column("sessions", "reconciled_count")
