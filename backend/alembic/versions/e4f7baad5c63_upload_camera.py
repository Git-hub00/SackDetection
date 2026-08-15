"""uploads.camera_id, so an uploaded file can be counted with a camera's calibration

Revision ID: e4f7baad5c63
Revises: d3e6a99c4b52
Create Date: 2026-08-15 06:20:00.000000

FS-804 requires an uploaded file to be analysed by the identical pipeline the live
cameras use. Everything was identical except the counting region: the upload worker
had no camera to read a calibration from, so it monitored the whole frame with a
default bed band and derived the counting region from a detected vehicle (FS-306).

That is fine for footage where the vehicle is visible and it fails completely on a
camera mounted looking down INTO the bed, which sees no vehicle-shaped object at
all. Such a camera counts correctly live — it has a hand-traced `fixed_bed_zone` —
and its own recording, run through the upload path, produced a confident zero. The
one workflow that exists to settle a disputed count disagreed with the live system
by construction.

Nullable, `ON DELETE SET NULL`: footage from a camera that has since been removed
keeps its analysis and its history entry, and an upload with no camera keeps the
previous whole-frame behaviour.
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "e4f7baad5c63"
down_revision = "d3e6a99c4b52"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Integer, matching `cameras.id`. BigInteger here creates a type mismatch the
    # schema-drift test catches — and a mismatched FK column is a real cost, not
    # only tidiness: PostgreSQL will not use the referenced index for a join
    # across differing integer widths.
    op.add_column("uploads", sa.Column("camera_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "uploads_camera_id_fkey",
        "uploads",
        "cameras",
        ["camera_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("uploads_camera_id_fkey", "uploads", type_="foreignkey")
    op.drop_column("uploads", "camera_id")
