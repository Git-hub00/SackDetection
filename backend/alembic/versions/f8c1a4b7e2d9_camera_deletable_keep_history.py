"""Any camera can be removed, and its count history stays (SAC-124)

Revision ID: f8c1a4b7e2d9
Revises: c7d4e91a52b8
Create Date: 2026-08-28 12:40:00.000000

A camera used to be un-removable the moment it had counted, raised an alert, or recorded a
blind window: the foreign keys from `count_events`, `session_camera_counts`, `alerts` and
`gaps` to `cameras` were RESTRICT, so `DELETE /api/cameras/{id}` answered 409. That held a
watching camera that had counted NOTHING un-removable too, because a single quality alert
against it was enough.

The owner's decision (SAC-124): a camera is always removable, and removing it never deletes a
count record. So the four restricting foreign keys are DROPPED. The columns and their values
stay — a `count_events`/`session_camera_counts`/`alerts`/`gaps` row keeps its `camera_id` and
outlives the camera it names. `services.counts.load_tallies` already reads a tally through an
OUTER JOIN and renders an absent camera as "Camera <id>", so a finished load still says which
camera counted its sacks — by number once the name is gone.

The id is KEPT, not nulled, on purpose: `count_events` has the FS-304 dedup UNIQUE
`(session_id, camera_id, track_id, type) NULLS NOT DISTINCT`, so nulling would both risk a
collision and lose which camera saw a crossing. Dropping the FK while keeping the value avoids
both.

Name-independent: the constraints were created inline in `create_table` with no explicit name,
so PostgreSQL auto-named them. This looks each up by (table -> cameras) in `pg_constraint`
rather than trusting a name, and is a no-op if it is already gone.
"""

from __future__ import annotations

from alembic import op

revision = "f8c1a4b7e2d9"
down_revision = "c7d4e91a52b8"
branch_labels = None
depends_on = None

# Each of these tables has exactly one foreign key to `cameras` (on `camera_id`), so
# `confrelid = 'cameras'::regclass` identifies it without depending on the auto-generated name.
_TABLES = ("count_events", "session_camera_counts", "alerts", "gaps")


def _drop_camera_fk(table: str) -> None:
    op.execute(
        f"""
        DO $$
        DECLARE cname text;
        BEGIN
            SELECT conname INTO cname
            FROM pg_constraint
            WHERE conrelid = '{table}'::regclass
              AND contype = 'f'
              AND confrelid = 'cameras'::regclass;
            IF cname IS NOT NULL THEN
                EXECUTE format('ALTER TABLE {table} DROP CONSTRAINT %I', cname);
            END IF;
        END $$;
        """
    )


def upgrade() -> None:
    for table in _TABLES:
        _drop_camera_fk(table)


def downgrade() -> None:
    # Re-add the restricting foreign keys under the PostgreSQL default name, matching the
    # inline constraints the initial migrations created.
    for table in _TABLES:
        op.create_foreign_key(
            f"{table}_camera_id_fkey",
            table,
            "cameras",
            ["camera_id"],
            ["id"],
        )
