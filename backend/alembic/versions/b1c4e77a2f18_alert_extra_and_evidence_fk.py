"""alerts.extra for evidence provenance

Revision ID: b1c4e77a2f18
Revises: 9da8f9030fd9
Create Date: 2026-08-14 16:55:00.000000

Adds `alerts.extra` (JSONB) so an alert can record *why* its evidence is what it
is: `clip: complete | partial | unavailable | failed`, and the measured coverage
fraction when partial.

The reason this needs a column rather than a log line: FS-603 promises a clip for
uncertainty alerts, and BR-19 forbids claiming coverage the system does not have.
A reviewer opening a 40%-covered clip and seeing no sack cross concludes the count
was wrong — when in fact the frames that show it were never recorded. That
distinction has to survive on the record the reviewer is looking at, not in a
worker's stdout.

Also adds the FK from `alerts.evidence_asset_id` to `media_assets.id`, which the
initial DDL declared as a bare BigInteger. Without it, deleting a media row leaves
an alert pointing at an id that no longer exists, and the UI shows a broken player
instead of "no evidence clip was saved".
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "b1c4e77a2f18"
down_revision = "9da8f9030fd9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "alerts",
        sa.Column("extra", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    # ON DELETE SET NULL, not CASCADE: losing the clip must never delete the alert.
    # The alert is the record that a condition happened; the clip is supporting
    # evidence, and its expiry under FS-904 cannot erase the finding.
    op.create_foreign_key(
        "fk_alerts_evidence_asset",
        "alerts",
        "media_assets",
        ["evidence_asset_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade() -> None:
    op.drop_constraint("fk_alerts_evidence_asset", "alerts", type_="foreignkey")
    op.drop_column("alerts", "extra")
