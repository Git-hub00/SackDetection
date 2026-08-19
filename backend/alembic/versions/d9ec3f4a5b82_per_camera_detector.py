"""per-camera sack detector

SAC-61. A detector fine-tuned on one camera is sharper there and close to blind
elsewhere, which makes "which model" a per-camera fact rather than an installation-wide
one. Until now `model.active` in config.yaml chose one detector for every camera.

Measured by `tools/compare_detectors.py` on this site's own 148-second clip, 50 frames
sampled one every three seconds, confidence >= 0.35:

                                     boxes   on the wall   repeating in place   ms/frame
    cuval-v1 (the ACTIVE default)      112    92 (82.1%)          83 (75.5%)        ~296
    north-out-v1 (site-tuned)           20      0 (0.0%)            0 (0.0%)         ~54

"On the wall" is the stack of stored sacks behind the bed: a box there is not wrong about
there being a sack, it is wrong about the question. "Repeating in place" is a box at the
same coordinates three seconds later — a carried sack moves, so those are furniture.

Neither figure is precision or recall, and neither is offered as one; what they establish
is that the running detector spends four fifths of its output on a wall.

The general model is still the right DEFAULT — it transfers to a camera nobody has
labelled yet, which is what a fresh clone has. It is the wrong choice for a camera whose
own model exists.

NULL means "use the global default", and that is deliberate rather than lazy: a NULL
follows `model.active` when somebody changes it, whereas a copied-in path would freeze
this camera against a decision that has since moved on. The same reasoning as
`cameras.detect_categories`.

Revision ID: d9ec3f4a5b82
Revises: c8db2e3f4a71
"""

from __future__ import annotations

import sqlalchemy as sa

from alembic import op

revision = "d9ec3f4a5b82"
down_revision = "c8db2e3f4a71"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("cameras", sa.Column("detect_model", sa.Text(), nullable=True))


def downgrade() -> None:
    op.drop_column("cameras", "detect_model")
