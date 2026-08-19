"""loading-point notes, camera kinds, per-camera counts, site settings

SAC-65. Four additions, all of them additive: nothing existing changes type, meaning or
nullability, and `sessions.loaded_count`/`removed_count`/`net_count` keep the meanings
already printed on completed loads.

**`loading_areas.note`** — free text the yard writes for itself ("Front weighbridge
side"). Nullable, because "nobody has written one" is a real state and not an empty
string; the screen leaves the line out rather than drawing a blank one.

**`cameras.kind`** — RTSP | IPWEBCAM. RTSP is CCTV: one URL that works or does not.
IPWEBCAM is an Android phone running the IP Webcam app, which serves several endpoints on
one port and has moved them between versions, so the working URL is discovered by trying
candidates. The kind is stored rather than inferred from the URL scheme because that app
also serves RTSP when the option is switched on — a phone inferred to be CCTV would be
re-probed as a single fixed URL, and a phone handed a new DHCP lease would then read as a
dead camera rather than one at a new address. Default 'RTSP': every camera in the table
today is CCTV, so the backfill has a right answer and no reader has to handle a NULL kind.

**`cameras.counts_sacks`** — whether this camera's own tally counts towards the load.
Several cameras in one area may have it set; that is the cross-check, not a mistake.
`is_primary` is untouched and keeps its meaning (whose picture is the area's main view),
because overloading it would tie "which camera counts" to "which picture is shown" and a
site could not change one without changing the other.

**`session_camera_counts`** — one tally row per camera per load, so a load can still show
one figure while the disagreement behind it stays readable. `net_count` is GENERATED
STORED exactly as `sessions.net_count` is: it is the figure the consolidation compares
across cameras, and a subtraction the application performs is one some writer eventually
gets wrong while every screen keeps displaying it confidently. UNIQUE (session_id,
camera_id) is what makes the arithmetic meaningful — a duplicate row would let MAX return
a stale tally and would list one camera twice in a breakdown. ON DELETE CASCADE on
`session_id`, unlike every other session reference in this schema, because these rows are
a projection and not evidence: the durable record is `count_events`, and tallies belonging
to a load that no longer exists would keep appearing in per-camera aggregates. `camera_id`
restricts instead — "which camera counted these 47?" is the question the table exists to
answer, so a camera cannot be deleted out from under a load's count sheet.

**`site_settings`** — the installation's own settings in exactly one row, enforced by
`CHECK (id = 1)` rather than by the code that writes it. A settings table that CAN hold
two rows eventually does, and the second row is invisible: every reader takes the first it
finds, they are not all ordered alike, and the site name then depends on which screen you
are on. Not `system_state`: those keys are recovery bookkeeping written on the startup
path by a subsystem that treats them as scratch, and what a person typed on the Settings
screen must not be reachable by a key collision from it — nor be a JSONB value of whatever
type the last writer happened to use.

Backfill: none needed for the new columns. Postgres attaches a default to existing rows
when the column is added with one, so no `UPDATE` follows, and the two NOT NULL columns
land on every existing camera with the value the specification names. The `site_settings`
row IS inserted, naming only `id`, so the values come from the column defaults declared
one line above them rather than from a second copy written here — and readers can rely on
the row existing instead of each inventing what an empty settings table means.

Reversible: `downgrade` drops the two tables and the three columns, in the reverse order.
Verified up → down → up on PostgreSQL 16.

Revision ID: f1b3d76c8e59
Revises: d9ec3f4a5b82
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "f1b3d76c8e59"
down_revision = "d9ec3f4a5b82"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("loading_areas", sa.Column("note", sa.Text(), nullable=True))
    op.add_column(
        "cameras",
        sa.Column("kind", sa.Text(), server_default=sa.text("'RTSP'"), nullable=False),
    )
    op.add_column(
        "cameras",
        sa.Column("counts_sacks", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_table(
        "session_camera_counts",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("session_id", sa.BigInteger(), nullable=False),
        sa.Column("camera_id", sa.Integer(), nullable=False),
        sa.Column("loaded_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("removed_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "net_count",
            sa.Integer(),
            sa.Computed("loaded_count - removed_count", persisted=True),
            nullable=False,
        ),
        sa.Column("last_count_at", sa.DateTime(timezone=True), nullable=True),
        # RESTRICT: a camera cannot be deleted while a load's count sheet attributes part
        # of its total to it.
        sa.ForeignKeyConstraint(
            ["camera_id"],
            ["cameras.id"],
        ),
        # CASCADE: these rows are a projection of counts whose durable record is
        # `count_events`, and a tally owned by no load would keep appearing in aggregates.
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["sessions.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "session_id", "camera_id", name="uq_session_camera_counts_session_camera"
        ),
    )
    op.create_index(
        "ix_session_camera_counts_session_id", "session_camera_counts", ["session_id"], unique=False
    )
    op.create_table(
        "site_settings",
        # Not a serial: a sequence on a table that can hold one row only ever hands out
        # values the CHECK refuses.
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("site_name", sa.Text(), server_default=sa.text("'Sack Count'"), nullable=False),
        sa.Column("auto_start_loads", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "clip_retention_days", sa.Integer(), server_default=sa.text("90"), nullable=False
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name="ck_site_settings_single_row"),
        sa.PrimaryKeyConstraint("id"),
    )
    # Names only `id`, so every value comes from the defaults declared above rather than
    # from a second copy of them written here.
    op.execute("INSERT INTO site_settings (id) VALUES (1)")


def downgrade() -> None:
    op.drop_table("site_settings")
    op.drop_index("ix_session_camera_counts_session_id", table_name="session_camera_counts")
    op.drop_table("session_camera_counts")
    op.drop_column("cameras", "counts_sacks")
    op.drop_column("cameras", "kind")
    op.drop_column("loading_areas", "note")
