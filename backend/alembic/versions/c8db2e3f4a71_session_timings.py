"""session duration and last-count time

SAC-58. The operator asked for the session's duration, start and end to be stored on the
row along with the other details a load is judged by.

`started_at` and `ended_at` were already there. `duration_s` is added as a GENERATED
STORED column rather than something the application writes, because the finalize path is
reached from four places — manual End Loading, the automatic finalize timer, restart
recovery, and upload completion — and a duration written by hand from four callers is a
duration one of them will eventually forget. A wrong duration looks exactly like a right
one, so the only safe version is one the database derives and the application cannot
disagree with.

It is NULL while the load is open. That is deliberate: the duration of something still
running is not a fact about the row, and writing a number there would mean a completed
load and an open one could not be told apart by looking at the column. The live elapsed
time belongs on the screen, where it is visibly moving.

`last_count_at` is written in the same transaction as the count that sets it, so it
cannot be stale with respect to the counters beside it. It answers the question a count
total cannot: *is this load still counting, or has it gone quiet?*

Backfill: `duration_s` needs none — a generated column is computed for every existing row
on creation. `last_count_at` is backfilled from `count_events`, because leaving it NULL on
history would read as "this load never counted anything", which is false for every
completed load in the table.

Revision ID: c8db2e3f4a71
Revises: b7cae1d1f296
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "c8db2e3f4a71"
down_revision = "b7cae1d1f296"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column("last_count_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "sessions",
        sa.Column(
            "duration_s",
            sa.Integer(),
            sa.Computed(
                "floor(extract(epoch from (ended_at - started_at)))::int",
                persisted=True,
            ),
            nullable=True,
        ),
    )
    # History would otherwise read as "no load ever counted anything".
    op.execute(
        """
        UPDATE sessions AS s
           SET last_count_at = e.last_ts
          FROM (
                SELECT session_id, MAX(ts) AS last_ts
                  FROM count_events
                 GROUP BY session_id
               ) AS e
         WHERE e.session_id = s.id
        """
    )


def downgrade() -> None:
    op.drop_column("sessions", "duration_s")
    op.drop_column("sessions", "last_count_at")
